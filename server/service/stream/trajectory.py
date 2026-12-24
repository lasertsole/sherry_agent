"""Per-turn trajectory events: the structured timeline an observability pane reads.

A turn emits a handful of discrete events (``turn_start`` / ``tool_start`` /
``tool_end`` / ``compact`` / ``error`` / ``turn_end``) — 3-12 per turn, never the
streaming deltas. ``tool_start`` and ``tool_end`` share one deterministic
``event_id`` so they UPPSERT into a single row carrying args AND result plus the
measured duration.

The table is deliberately NOT the messages table: messages store the
conversation (what the model reads), trajectory stores a queryable event
timeline (what a pane renders). Rows live next to the message store's SQLite file
and are pruned per session beyond ``max_turns_per_session``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import aiosqlite
from loguru import logger

from config.features import TRAJECTORY
from config.path import SESSIONS_DIR
from runtime.session.turn_scope import (
    current_turn_id,
    drop_turn_seq,
    next_turn_seq,
    turn_scope,
)

# Private alias retained for the pre-existing sequencing test (``ts._drop_turn_seq``).
_drop_turn_seq = drop_turn_seq

__all__ = [
    "TrajectoryStore",
    "current_turn_id",
    "get_trajectory_store",
    "install_trajectory_hooks",
    "install_turn_id_hook",
    "next_turn_seq",
    "project_frame",
    "record_event",
    "run_turn",
    "turn_scope",
    "turn_start_event",
    "turn_end_event",
]

# ``current_turn_id`` / ``turn_scope`` / the per-turn counter are defined in
# ``runtime.session.turn_scope`` (imported above) and re-exported here so every
# pre-existing ``from ...trajectory import ...`` keeps working. The
# ``_drop_turn_seq`` alias below preserves the private name the sequencing test
# and ``turn_end_event`` use internally.

_DDL = """
CREATE TABLE IF NOT EXISTS trajectory_events (
    event_id     TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    turn_id      TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    ts           TEXT NOT NULL,
    kind         TEXT NOT NULL,
    is_error     INTEGER DEFAULT 0,
    summary      TEXT,
    payload_json TEXT
)
"""

_DDL_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_trajectory_session_turn "
    "ON trajectory_events(session_id, turn_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_trajectory_turn ON trajectory_events(turn_id, seq)",
    # 2026-11-24 index audit: read(session_id) without a turn_id (the
    # observability list) filters only session_id but ORDER BY seq. In
    # (session_id, turn_id, seq) the seq column is separated by turn_id, so
    # the planner could not use it for ordering and did a temp B-tree sort.
    "CREATE INDEX IF NOT EXISTS idx_trajectory_session_seq ON trajectory_events(session_id, seq)",
)

#: Frames that become an event, and the kind each maps to.
_FRAME_KINDS = {
    "tool_start": "tool_start",
    "tool_result": "tool_end",
}
_IGNORED_FRAME_TYPES = frozenset({"text", "reasoning", "meta", "tool_end"})


def _clip(text: Any, limit: int) -> str:
    value = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
    return value if len(value) <= limit else value[: limit - 1] + "…"


#: Per-session prune cadence: the retention policy is a slow background concern,
#: so a session pays for at most one prune per interval rather than per event.
_PRUNE_INTERVAL_S = 60.0

#: A reader (the trajectory tab) shares this file with the writer: wait instead
#: of failing. Matches the checkpointer's choice, at the tab's shorter horizon.
_BUSY_TIMEOUT_MS = 5_000


@contextlib.asynccontextmanager
async def _connect(db_path: Path) -> AsyncIterator[aiosqlite.Connection]:
    """Open a short-lived connection with the shared-file busy timeout set.

    WAL lives in the database header (``_ensure`` switches it once), but
    ``busy_timeout`` does NOT: it is per connection and defaults to 0. Every
    caller in this module is fail-open, so a reader that met the agent's writer
    and raised ``SQLITE_BUSY`` used to answer an empty list — a silently hollow
    timeline. Setting the pragma as the FIRST statement of every connection
    makes contention wait instead of disappear.
    """
    db = await aiosqlite.connect(db_path)
    try:
        await db.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        yield db
    finally:
        await db.close()


def _event_id(session_id: str, turn_id: str, kind: str, frame: dict[str, Any], seq: int = 0) -> str:
    """Deterministic upsert key: one row per tool call, one per discrete event."""
    if kind in ("tool_start", "tool_end"):
        call_id = frame.get("tool_id") or frame.get("content") or "unknown"
        return f"{session_id}:{turn_id}:tool:{call_id}"
    if kind == "model_retry":
        # Retry progress is a SEQUENCE of transitions (scheduled → succeeded /
        # exhausted), not one event that gets refined: the attempt + status key
        # keeps each transition readable instead of the last one overwriting it.
        return f"{session_id}:{turn_id}:model_retry:{frame.get('attempt')}:{frame.get('status')}"
    # Every other event is DISCRETE (a guardrail warn/block/halt, a gate
    # rejection, a compact): several can happen in one turn. Keying by kind
    # alone made each one overwrite its predecessor, so only the first survived
    # in the ledger — exactly the events a bug trace needs. The per-turn
    # sequence is already unique (the recorder mints it).
    return f"{session_id}:{turn_id}:{kind}:{seq}"


def _payload(kind: str, frame: dict[str, Any]) -> tuple[str, bool, dict[str, Any]]:
    """``(summary, is_error, payload)`` for one frame."""
    if kind == "tool_start":
        return (
            str(frame.get("content") or frame.get("tool_name") or "tool"),
            False,
            {"tool_name": frame.get("content"), "args": frame.get("args", {})},
        )
    if kind == "tool_end":
        is_error = bool(frame.get("error"))
        payload: dict[str, Any] = {
            "result": frame.get("content", ""),
            "duration_ms": frame.get("duration_ms"),
            "error": is_error,
        }
        # tool_start fires on the first streamed chunk, before the arguments
        # have been assembled, so its ``args`` is often {}. The tool_result
        # frame carries the complete args; record them here so the upsert's
        # json_patch replaces the empty stub instead of leaving downstream
        # fact-checkers with no command text to match against.
        if frame.get("args"):
            payload["args"] = frame["args"]
        return (str(frame.get("tool_name") or "tool"), is_error, payload)
    return (kind, False, dict(frame))


def _push_trajectory_event(session_id: str, event: dict[str, Any]) -> None:
    """Deliver one persisted event to the session's live WS subscribers.

    Resolved through ``runtime.hooks`` so this module keeps no import of the
    transport layer; fail-open — pushing is observability, never a write
    dependency (a bare unit test has no hook registered).
    """
    try:
        from runtime import hooks

        push = hooks.resolve(hooks.TRAJECTORY_EVENT_PUSH)
        if push is not None:
            push(session_id, event)
    except Exception:
        logger.debug("trajectory push failed (fail-open)", exc_info=True)


class TrajectoryStore:
    """SQLite-backed event timeline (one shared DB file, per-session pruning)."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = (
            Path(db_path) if db_path is not None else Path(SESSIONS_DIR) / "trajectory.db"
        )
        self._lock = asyncio.Lock()
        self._ensure_lock = asyncio.Lock()
        self._ready = False
        #: ``session_id -> monotonic`` of the last prune; see ``_prune_if_due``.
        self._last_prune: dict[str, float] = {}

    # -- schema -----------------------------------------------------------

    def _ddls(self) -> tuple[str, ...]:
        return (_DDL, *_DDL_INDEXES)

    async def _ensure(self) -> None:
        if self._ready:
            return
        # Serialize first-open schema creation: two concurrent connections
        # running CREATE TABLE IF NOT EXISTS can race with "database schema has
        # changed", and the fail-open append/read would silently drop the row.
        async with self._ensure_lock:
            if self._ready:
                return
            self._db_path.parent.mkdir(parents=True, exist_ok=True)

            async with _connect(self._db_path) as db:
                # WAL lives in the database header (set once); busy_timeout does NOT
                # (per connection, defaults to 0) — _connect sets it on every open.
                await db.execute("PRAGMA journal_mode = WAL")
                for ddl in self._ddls():
                    await db.execute(ddl)
                await db.commit()
            self._ready = True

    # -- writes -----------------------------------------------------------

    async def append(
        self,
        session_id: str,
        turn_id: str,
        kind: str,
        frame: dict[str, Any],
        *,
        seq: int,
    ) -> None:
        """Upsert one event (fail-open — a metrics write never breaks a turn)."""
        if not TRAJECTORY["enabled"]:
            return
        summary, is_error, payload = _payload(kind, frame)
        payload_json = _clip(
            json.dumps(payload, ensure_ascii=False, default=str),
            int(TRAJECTORY["payload_max_chars"]),
        )
        event_id = _event_id(session_id, turn_id, kind, frame, seq)
        summary_text = _clip(summary, int(TRAJECTORY["result_clip_chars"]))
        ts = datetime.now().isoformat(timespec="milliseconds")
        try:
            await self._ensure()

            async with self._lock, _connect(self._db_path) as db:
                # The upsert MERGES tool_end into its tool_start row: a tool call
                # is one row, not two — args from the start, result/duration from
                # the end.
                await db.execute(
                    """
                    INSERT INTO trajectory_events
                        (event_id, session_id, turn_id, seq, ts, kind, is_error, summary, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(event_id) DO UPDATE SET
                        is_error = excluded.is_error,
                        -- Keep the tool NAME recorded by tool_start. A batched
                        -- turn overwrites the shared CURRENT_TOOL_NAME state
                        -- before the earlier call's tool_end frame is emitted,
                        -- so the end frame's tool_name can belong to a sibling
                        -- call; the start frame is the one keyed to this id.
                        summary = COALESCE(NULLIF(trajectory_events.summary, ''), excluded.summary),
                        payload_json = json_patch(
                            COALESCE(trajectory_events.payload_json, '{}'),
                            COALESCE(excluded.payload_json, '{}')
                        )
                    """,
                    (
                        event_id,
                        session_id,
                        turn_id,
                        seq,
                        ts,
                        kind,
                        1 if is_error else 0,
                        summary_text,
                        payload_json,
                    ),
                )
                await db.commit()
        except Exception:
            logger.debug("trajectory projection failed (fail-open)", exc_info=True)
            return
        # Push the row just written to this session's live subscribers. The
        # payload is re-parsed from the CLIPPED json: an oversized result rides
        # as an empty dict flagged truncated instead of breaking the frame.
        try:
            wire_payload = json.loads(payload_json) if payload_json else {}
        except ValueError:
            wire_payload = {"truncated": True}
        _push_trajectory_event(
            session_id,
            {
                "event_id": event_id,
                "turn_id": turn_id,
                "seq": seq,
                "ts": ts,
                "kind": kind,
                "is_error": is_error,
                "summary": summary_text,
                "payload": wire_payload,
            },
        )
        await self._prune_if_due(session_id)

    async def _prune_if_due(self, session_id: str) -> None:
        """Apply the retention policy at most once per interval per session.

        ``prune_session`` used to be dead code while the docs promised
        "pruned on write" — the ledger grew without bound. Calling it per event
        would add a GROUP BY to every tool call, so it is debounced.
        """
        now = time.monotonic()
        # ``None`` = never pruned, NOT 0.0: ``monotonic()`` is the host's uptime,
        # so ``now - 0.0 < interval`` skipped only-recently-booted hosts' first
        # prune for up to an hour of uptime (a fresh CI container never pruned
        # at all). Missing means "due now".
        last = self._last_prune.get(session_id)
        if last is not None and now - last < _PRUNE_INTERVAL_S:
            return
        self._last_prune[session_id] = now
        await self.prune_session(session_id)

    async def prune_session(self, session_id: str) -> int:
        """Keep only the newest ``max_turns_per_session`` turns for a session."""
        keep_turns = int(TRAJECTORY["max_turns_per_session"])
        if keep_turns <= 0:
            return 0
        try:
            await self._ensure()

            async with self._lock, _connect(self._db_path) as db:
                # Order by ROWID, not ``MAX(seq)``: the seq column is 0 for
                # every lifecycle row and never exceeds 0 today, so ordering by
                # it kept an ARBITRARY set of turns — the retention policy must
                # follow insertion order, which is the turn order.
                cursor = await db.execute(
                    "SELECT turn_id, MAX(rowid) AS last_row FROM trajectory_events "
                    "WHERE session_id = ? GROUP BY turn_id ORDER BY last_row DESC",
                    (session_id,),
                )
                rows: list[Any] = list(await cursor.fetchall())
                stale = [row[0] for row in rows[keep_turns:]]
                if stale:
                    placeholders = ",".join("?" for _ in stale)
                    await db.execute(
                        f"DELETE FROM trajectory_events WHERE session_id = ? "
                        f"AND turn_id IN ({placeholders})",
                        (session_id, *stale),
                    )
                    await db.commit()
                return len(stale)
        except Exception:
            logger.debug("trajectory pruning failed (fail-open)", exc_info=True)
            return 0

    async def delete_session(self, session_id: str) -> int:
        """Delete every trajectory event of a purged session."""
        self._last_prune.pop(session_id, None)
        try:
            await self._ensure()

            async with self._lock, _connect(self._db_path) as db:
                cursor = await db.execute(
                    "DELETE FROM trajectory_events WHERE session_id = ?", (session_id,)
                )
                await db.commit()
                return int(cursor.rowcount)
        except Exception:
            logger.debug("trajectory purge failed (fail-open)", exc_info=True)
            return 0

    # -- reads ------------------------------------------------------------

    async def read(
        self, session_id: str, *, turn_id: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        """Events ordered by seq (optionally one turn)."""
        try:
            await self._ensure()

            async with _connect(self._db_path) as db:
                if turn_id:
                    cursor = await db.execute(
                        "SELECT event_id, turn_id, seq, ts, kind, is_error, summary, payload_json "
                        "FROM trajectory_events WHERE session_id = ? AND turn_id = ? "
                        "ORDER BY seq LIMIT ? OFFSET ?",
                        (session_id, turn_id, limit, offset),
                    )
                else:
                    cursor = await db.execute(
                        "SELECT event_id, turn_id, seq, ts, kind, is_error, summary, payload_json "
                        "FROM trajectory_events WHERE session_id = ? "
                        "ORDER BY seq LIMIT ? OFFSET ?",
                        (session_id, limit, offset),
                    )
                rows = await cursor.fetchall()
        except Exception:
            logger.debug("trajectory read failed (fail-open)", exc_info=True)
            return []
        events: list[dict[str, Any]] = []
        for event_id, tid, seq, ts, kind, is_error, summary, payload_json in rows:
            try:
                payload = json.loads(payload_json) if payload_json else {}
            except (TypeError, ValueError):
                payload = {}
            events.append(
                {
                    "event_id": event_id,
                    "turn_id": tid,
                    "seq": seq,
                    "ts": ts,
                    "kind": kind,
                    "is_error": bool(is_error),
                    "summary": summary,
                    "payload": payload,
                }
            )
        return events


_store: TrajectoryStore | None = None


def get_trajectory_store() -> TrajectoryStore:
    """The process-wide store (one DB file, one write lock)."""
    global _store
    if _store is None:
        _store = TrajectoryStore()
    return _store


def reset_trajectory_store() -> None:
    """Drop the singleton (tests / teardown)."""
    global _store
    _store = None


# The per-turn sequence counter now lives in ``runtime.session.turn_scope``
# (imported above) so the agent layer can drop a child's counter in a ``finally``
# without importing ``server``. Both producers — the frame projector and the
# agent-side hook events — resolve the same process-local counter through these
# re-exports, keeping hook events ordered after the turn's first frame.


def turn_start_event(session_id: str, *, source: str, message_ids: list[str]) -> None:
    """Record a ``turn_start`` event for the turn the current scope names."""
    record_event(session_id, "turn_start", {"source": source, "message_ids": message_ids})


@contextlib.contextmanager
def run_turn(
    session_id: str,
    *,
    turn_id: str,
    source: str,
    message_ids: list[str] | None = None,
    start_event: Callable[..., None] | None = None,
) -> Iterator[None]:
    """Open the shared per-turn log + trajectory scope and emit ``turn_start``.

    All turn entry paths (queue, auto, channel, direct WS) go through this one
    context manager instead of re-implementing ``turn_scope`` +
    ``team_log_scope`` + ``turn_start_event``. Binding the team log scope here
    also closes the channel path's former omission (audit B14): every turn now
    carries the cross-session team filter regardless of its entry route.

    ``start_event`` defaults to :func:`turn_start_event` but is injectable so a
    caller can keep its own monkeypatch seam (the WS path's tests patch
    ``ws_messages.turn_start_event``).
    """
    from runtime.session.team_scope import team_log_scope

    emit = start_event or turn_start_event
    with turn_scope(turn_id, session_id), team_log_scope(session_id):
        emit(session_id, source=source, message_ids=message_ids or [])
        yield


def turn_end_event(session_id: str, *, total_ms: float, ttfb_ms: float | None) -> None:
    """Record a ``turn_end`` event (total wall clock + time to first chunk)."""
    record_event(session_id, "turn_end", {"total_ms": round(total_ms), "ttfb_ms": ttfb_ms})
    turn_id = current_turn_id.get()
    if turn_id:
        _drop_turn_seq(turn_id)


def record_event(session_id: str, kind: str, payload: dict[str, Any]) -> None:
    """Append one discrete event keyed by the CURRENT turn (contextvar), fail-open.

    This is the hook-side entry point (``runtime.hooks.RECORD_TRAJECTORY_EVENT``):
    agent-side producers call it with just what happened, and the turn identity —
    and the sequence number — come from the scope the turn driver opened.
    """
    turn_id = current_turn_id.get()
    if not turn_id:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(
        get_trajectory_store().append(
            session_id,
            turn_id,
            kind,
            {"type": kind, **payload},
            seq=next_turn_seq(turn_id),
        )
    )


def install_trajectory_hooks() -> None:
    """Register the ledger's recorder and reader for agent-side producers (idempotent)."""
    from runtime import hooks

    hooks.register(hooks.RECORD_TRAJECTORY_EVENT, record_event)

    async def _read_trajectory(session_id: str, *, limit: int = 10000) -> list[dict[str, Any]]:
        return await get_trajectory_store().read(session_id, limit=limit)

    hooks.register(hooks.READ_TRAJECTORY, _read_trajectory)


def install_turn_id_hook() -> None:
    """Expose the active conversation-turn uuid to the message store.

    ``context_engine`` cannot import ``server``; it resolves this hook while
    persisting a batch and stamps ``messages.turn_id``. The contextvar is read
    at call time (inside ``asyncio.to_thread`` it is inherited from the turn's
    context), so a persisted row always carries the turn that produced it.
    Idempotent; an unassembled process resolves no hook and stamps ``""``.
    """
    from runtime import hooks

    def _current_turn_id() -> str:
        return current_turn_id.get()

    hooks.register(hooks.GET_CURRENT_TURN_ID, _current_turn_id)


def project_frame(
    frame: dict[str, Any], session_id: str, turn_id: str, seq: int
) -> asyncio.Task[None] | None:
    """Project one emitted WS frame onto the timeline (fail-open, off-loop write).

    Returns the write task when the frame carried an event (tests await it), else
    ``None``. The write is scheduled, never awaited, so a slow disk cannot stall
    the stream.
    """
    kind = _FRAME_KINDS.get(str(frame.get("type", "")))
    if kind is None:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None  # no loop (sync test context) — the timeline is best-effort
    return loop.create_task(
        get_trajectory_store().append(session_id, turn_id, kind, frame, seq=seq)
    )
