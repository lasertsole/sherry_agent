"""Durable pending-injection queue: subagent-completion injection records persisted to SQLite.

The crash-safe store behind both delivery paths (busy steering / idle auto-turn).
Records are idempotent on ``run_id`` — duplicate enqueues are no-ops returning the
existing row — and transition PENDING → CONSUMED exactly once (race-safe
``mark_consumed`` for concurrent delivery paths). Consumed rows are kept as
durable tombstones so a duplicate announcement cannot revive a drained run;
``prune_consumed`` bounds them to the newest 500 (PENDING rows are never touched).
TaskFlow/plan deletion paths purge rows by ``flow_id`` (stored in ``data``) or
requester session, so deleted plans/flows leave no tombstones behind.

Pure store: no delivery decisions, no busy/idle logic, no auto-turn triggers.

Table: ``pending_injections(run_id TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL)``
where ``data`` is ``PendingInjection.model_dump_json()``. The table lives in the
shared registry database (``src/data/registry.db``) and is created
via the same aiosqlite infrastructure as ``store_sqlite.py`` — additive only; the
``subagent_runs`` / ``settle_wake_state`` tables are never touched.

Connection lifecycle: EVERY aiosqlite connection (including the one-time schema
init) executes ``PRAGMA busy_timeout`` as its FIRST statement, so contended
writes wait for the lock instead of failing. The WAL check/switch and the
``CREATE TABLE IF NOT EXISTS`` run ONCE per store instance (lazy, lock-protected
on first use) — never per operation — so concurrent same-loop enqueues cannot
race on the journal-mode switch or trip "database is locked".
"""

import asyncio
import threading
import time
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, Field

from config.features import SUBAGENT_INFRA
from agent.tools.pub_base.sqlite_store import BaseSQLiteRepository, retry_on_locked
from config.path import resolve_registry_db_path

_DB_PATH = resolve_registry_db_path()
_DB_DIR = _DB_PATH.parent

# Wait (up to) this long for a contended SQLite lock on EVERY connection. The
# journal-mode switch is the one operation that does not reliably honor this
# timeout — handled separately in _switch_to_wal_if_needed.
_BUSY_TIMEOUT_MS = SUBAGENT_INFRA["pending_injections_busy_timeout_ms"]

# How long a non-owning event loop waits for the owning loop's one-time schema
# init before initializing the schema itself (see _ensure_db).
_INIT_WAIT_TIMEOUT_S = SUBAGENT_INFRA["registry_init_wait_timeout_s"]

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS pending_injections (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    data TEXT NOT NULL
);
"""

_CREATE_STATUS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_pending_injections_status
ON pending_injections(status)
WHERE status = 'pending';
"""

# Consumed rows are durable tombstones: they stop a duplicate announcement from
# reviving an already-drained run_id. To keep the table bounded, drain prunes
# the oldest consumed rows once their count exceeds this cap.
_MAX_CONSUMED_ROWS = 500

# Atomic single-statement transition used by mark_consumed: the status guard in
# WHERE makes concurrent callers race-safe (exactly one row changes per run_id).
_MARK_CONSUMED_SQL = """
UPDATE pending_injections
SET status = 'consumed', data = json_set(data, '$.status', 'consumed')
WHERE run_id = ? AND status = 'pending';
"""


class PendingInjectionStatus(StrEnum):
    """Lifecycle of an injection record: queued → delivered/consumed by a delivery path."""

    PENDING = "pending"
    CONSUMED = "consumed"


class PendingInjection(BaseModel):
    """One queued subagent-completion message awaiting injection into a parent turn.

    ``run_id`` doubles as the idempotency key: at most one injection record exists
    per subagent run. ``provenance`` is fixed so downstream consumers can classify
    the injected message without heuristics.
    """

    run_id: str
    requester_session_key: str
    child_session_key: str | None = None
    child_agent_id: str | None = None
    child_name: str | None = None
    flow_id: str | None = None
    content: str
    status: PendingInjectionStatus = PendingInjectionStatus.PENDING
    provenance: Literal["subagent_completion"] = "subagent_completion"
    created_at: float = Field(default_factory=time.time)


class PendingInjectionStore(BaseSQLiteRepository):
    """Async store for pending injections, persisted via aiosqlite (WAL).

    The connection lifecycle and the once-per-instance schema init come from
    ``BaseSQLiteRepository`` (the same skeleton the todo/taskflow/registry
    stores use) — this class used to copy them. Its namespace is PER INSTANCE
    (unlike the module-level stores), because a caller may point it at its own
    ``db_path`` (tests); the isolation contract is unchanged.

    Open one instance per process (or per test) pointed at the same db file;
    state survives across instances ("restarts") because SQLite is the source
    of truth for this queue.

    Connections are short-lived and every one of them sets ``PRAGMA
    busy_timeout`` as its first statement. Schema init (WAL check/switch +
    CREATE TABLE) runs at most once per instance, on first use, serialized by
    an asyncio lock on the instance's owning loop — concurrent callers never
    re-execute the journal-mode switch or the DDL, which is what keeps
    same-loop enqueue bursts loss-free. Callers from other event loops (test
    harnesses) wait for that same init instead of racing their own.
    """

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = Path(db_path) if db_path is not None else _DB_PATH
        self._db_dir = self._db_path.parent
        # The base reads/writes its init state through this namespace; keeping
        # it per instance preserves the ``db_path=`` isolation the tests use.
        self._ns: dict[str, Any] = {
            "_DB_DIR": self._db_dir,
            "_DB_PATH": self._db_path,
            "_BUSY_TIMEOUT_MS": _BUSY_TIMEOUT_MS,
            "_BUSY_TIMEOUT_S": _BUSY_TIMEOUT_MS / 1000,
            "_INIT_WAIT_TIMEOUT_S": _INIT_WAIT_TIMEOUT_S,
            "_initialized": False,
            "_init_loop": None,
            "_init_lock": asyncio.Lock(),
            "_sync_tables_ready": False,
            "_sync_init_lock": threading.Lock(),
        }
        super().__init__(self._ns)

    # -- schema hooks (BaseSQLiteRepository) -------------------------------

    def _table_ddls(self) -> tuple[str, ...]:
        return (_CREATE_TABLE_SQL,)

    def _index_ddls(self) -> tuple[str, ...]:
        return (_CREATE_STATUS_INDEX_SQL,)

    async def enqueue(self, injection: PendingInjection) -> PendingInjection:
        """Insert a new pending injection; idempotent on run_id.

        If a record for the same run_id already exists (any status), the insert is
        a no-op and the EXISTING record is returned — duplicates never overwrite,
        and consumed records are never revived.
        """
        await self.ensure_db()
        payload = injection.model_dump_json()

        async def _write() -> tuple[bool, Any]:
            async with self.connect() as db:
                cursor = await db.execute(
                    "INSERT OR IGNORE INTO pending_injections (run_id, status, data) VALUES (?, ?, ?)",
                    (injection.run_id, injection.status.value, payload),
                )
                await db.commit()
                inserted = cursor.rowcount == 1
                async with db.execute(
                    "SELECT data FROM pending_injections WHERE run_id = ?",
                    (injection.run_id,),
                ) as select_cursor:
                    row = await select_cursor.fetchone()
            return inserted, row

        # INSERT OR IGNORE is idempotent, so retrying a transient lock is safe.
        inserted, row = await retry_on_locked(_write)
        if not inserted:
            logger.debug(
                "Pending injection for run {} already exists; enqueue is a no-op",
                injection.run_id,
            )
        if row is None:
            raise RuntimeError(
                f"pending_injections row for run {injection.run_id} vanished after enqueue"
            )
        return PendingInjection.model_validate_json(row[0])

    async def delete_consumed(self, run_id: str) -> None:
        """Delete a consumed row immediately (explicit cleanup helper)."""
        await self.ensure_db()

        async def _write() -> None:
            async with self.connect() as db:
                await db.execute(
                    "DELETE FROM pending_injections WHERE run_id = ? AND status = 'consumed'",
                    (run_id,),
                )
                await db.commit()

        await retry_on_locked(_write)

    async def delete_matching(self, *, session_id: str = "", flow_ids: Iterable[str] = ()) -> int:
        """Delete rows belonging to *session_id* (requester) or *flow_ids*.

        Matching rows include CONSUMED tombstones: deleting a plan/TaskFlow
        removes every completion persistent record it produced. Requester keys
        are compared after normalization, so prefixed and bare forms match.
        Returns the number of deleted rows.
        """
        from .session_keys import normalize_session_key

        target_session = normalize_session_key(session_id)
        target_flows = {str(flow_id).strip() for flow_id in flow_ids if str(flow_id).strip()}
        if not target_session and not target_flows:
            return 0
        await self.ensure_db()

        async def _delete() -> int:
            async with self.connect() as db:
                async with db.execute("SELECT run_id, data FROM pending_injections") as cursor:
                    rows = await cursor.fetchall()
                doomed: list[str] = []
                for run_id, data in rows:
                    try:
                        record = PendingInjection.model_validate_json(data)
                    except Exception as exc:  # noqa: BLE001 - corrupt row must not block cleanup
                        logger.warning(
                            "Skipping unparseable pending injection row {} during cleanup: {}",
                            run_id,
                            exc,
                        )
                        continue
                    if record.flow_id and record.flow_id in target_flows:
                        doomed.append(run_id)
                    elif (
                        target_session
                        and normalize_session_key(record.requester_session_key) == target_session
                    ):
                        doomed.append(run_id)
                if not doomed:
                    return 0
                placeholders = ",".join("?" for _ in doomed)
                cursor = await db.execute(
                    f"DELETE FROM pending_injections WHERE run_id IN ({placeholders})",
                    tuple(doomed),
                )
                await db.commit()
                return int(cursor.rowcount or 0)

        return await retry_on_locked(_delete)

    async def prune_consumed(self, max_rows: int | None = None) -> int:
        """Keep at most *max_rows* consumed tombstones, deleting the oldest first.

        PENDING rows are never touched. Returns the number of deleted rows.
        """
        keep = _MAX_CONSUMED_ROWS if max_rows is None else max(0, int(max_rows))
        await self.ensure_db()

        async def _prune() -> int:
            async with self.connect() as db:
                async with db.execute(
                    "SELECT COUNT(*) FROM pending_injections WHERE status = 'consumed'"
                ) as cursor:
                    row = await cursor.fetchone()
                count = int(row[0]) if row else 0
                excess = count - keep
                if excess <= 0:
                    return 0
                cursor = await db.execute(
                    "DELETE FROM pending_injections WHERE run_id IN ("
                    "  SELECT run_id FROM pending_injections WHERE status = 'consumed' "
                    "  ORDER BY rowid ASC LIMIT ?"
                    ")",
                    (excess,),
                )
                await db.commit()
                return int(cursor.rowcount or 0)

        return await retry_on_locked(_prune)

    async def mark_consumed(self, run_id: str) -> bool:
        """Transition a pending record to CONSUMED exactly once.

        Returns True if THIS call performed the transition; False when the run_id
        is unknown or already consumed. Safe to call concurrently from competing
        delivery paths — the status guard in the UPDATE ensures a single winner.
        """
        await self.ensure_db()

        async def _write() -> bool:
            async with self.connect() as db:
                cursor = await db.execute(_MARK_CONSUMED_SQL, (run_id,))
                await db.commit()
                return cursor.rowcount == 1

        # A lost mark_consumed means the completion is re-injected; retry a
        # transient lock instead of accepting that duplication.
        if await retry_on_locked(_write):
            logger.debug("Pending injection for run {} marked consumed", run_id)
            return True
        return False

    async def list_pending(self) -> list[PendingInjection]:
        """List all PENDING injections, oldest first (by created_at, then insertion order)."""
        await self.ensure_db()
        records: list[PendingInjection] = []
        async with self.connect() as db:
            async with db.execute(
                "SELECT run_id, data FROM pending_injections WHERE status = 'pending' ORDER BY rowid"
            ) as cursor:
                async for row in cursor:
                    run_id, data = row
                    try:
                        records.append(PendingInjection.model_validate_json(data))
                    except Exception as e:
                        logger.warning("Failed to deserialize pending injection {}: {}", run_id, e)
        records.sort(key=lambda r: r.created_at)
        return records

    async def get(self, run_id: str) -> PendingInjection | None:
        """Fetch a single injection record by run_id (any status); None when absent."""
        await self.ensure_db()
        async with self.connect() as db:
            async with db.execute(
                "SELECT data FROM pending_injections WHERE run_id = ?", (run_id,)
            ) as cursor:
                row = await cursor.fetchone()
        if row is None:
            return None
        try:
            return PendingInjection.model_validate_json(row[0])
        except Exception as e:
            logger.warning("Failed to deserialize pending injection {}: {}", run_id, e)
            return None


async def purge_pending_injections(*, session_id: str = "", flow_ids: Iterable[str] = ()) -> int:
    """Best-effort cleanup of pending-injection rows for a deleted plan/flow/session.

    Used by the TaskFlow/todo deletion paths; failures are logged and swallowed
    so a cleanup problem never blocks the deletion itself.
    """
    try:
        return await PendingInjectionStore().delete_matching(
            session_id=session_id, flow_ids=flow_ids
        )
    except Exception as exc:  # noqa: BLE001 - cleanup must never block deletion
        logger.warning(
            "pending injection cleanup failed (session={}, flows={}): {}",
            session_id,
            list(flow_ids),
            exc,
        )
        return 0
