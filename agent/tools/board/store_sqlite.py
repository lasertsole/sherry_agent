"""SQLite store for the cross-session board task queue (registry.db)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


from agent.tools.pub_base.sqlite_store import BaseSQLiteRepository, connect_sync
from config.features import BOARD, SUBAGENT_INFRA
from config.path import resolve_registry_db_path

from .scope import validate_board_id, validate_task_id
from .workflow import BoardColumn, BoardError, validate_transition

_DB_PATH = resolve_registry_db_path()
_DB_DIR = _DB_PATH.parent
_BUSY_TIMEOUT_MS = int(SUBAGENT_INFRA["registry_store_busy_timeout_ms"])
_BUSY_TIMEOUT_S = _BUSY_TIMEOUT_MS / 1000.0
_INIT_WAIT_TIMEOUT_S = float(SUBAGENT_INFRA["registry_init_wait_timeout_s"])

_initialized = False
_init_loop: asyncio.AbstractEventLoop | None = None
_init_lock = asyncio.Lock()
_sync_tables_ready = False
_sync_init_lock = threading.Lock()

_CREATE_TASKS_SQL = """
CREATE TABLE IF NOT EXISTS kanban_tasks (
    board_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    column TEXT NOT NULL DEFAULT 'queued',
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    functional_role TEXT NOT NULL DEFAULT 'executor',
    expert_id TEXT,
    run_id TEXT,
    flow_id TEXT,
    session_id TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    claim_owner TEXT,
    claim_expires_at REAL,
    terminal_reason TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (board_id, task_id)
)
"""
_CREATE_EVENTS_SQL = """
CREATE TABLE IF NOT EXISTS kanban_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    board_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
)
"""
_CREATE_DEPS_SQL = """
CREATE TABLE IF NOT EXISTS kanban_dependencies (
    board_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    PRIMARY KEY (board_id, task_id, depends_on)
)
"""
_CREATE_ATTACHMENTS_SQL = """
CREATE TABLE IF NOT EXISTS task_attachments (
    board_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (board_id, task_id, name)
)
"""
_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_board_column ON kanban_tasks(board_id, column)",
    "CREATE INDEX IF NOT EXISTS idx_board_run ON kanban_tasks(board_id, run_id)",
    "CREATE INDEX IF NOT EXISTS idx_board_claim ON kanban_tasks(board_id, claim_owner)",
    "CREATE INDEX IF NOT EXISTS idx_kanban_events_task "
    "ON kanban_events(board_id, task_id, event_id)",
)


class _BoardRepository(BaseSQLiteRepository):
    wal_label = "board registry db"

    def _table_ddls(self) -> tuple[str, ...]:
        return (
            _CREATE_TASKS_SQL,
            _CREATE_EVENTS_SQL,
            _CREATE_DEPS_SQL,
            _CREATE_ATTACHMENTS_SQL,
        )

    def _index_ddls(self) -> tuple[str, ...]:
        return _INDEX_DDL


_repository = _BoardRepository(globals())


class BoardConflictError(BoardError):
    """Optimistic-lock conflict or concurrent claim conflict."""


class BoardNotFoundError(BoardError):
    """Task does not exist in the given board."""


def _ensure_tables() -> None:
    _repository.ensure_tables_sync()


@contextmanager
def _read_conn() -> Iterator[sqlite3.Connection]:
    _ensure_tables()
    conn = connect_sync(
        _DB_PATH,
        timeout_s=_BUSY_TIMEOUT_S,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        mkdir=True,
    )
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def _write_conn() -> Iterator[sqlite3.Connection]:
    _ensure_tables()
    conn = connect_sync(
        _DB_PATH,
        timeout_s=_BUSY_TIMEOUT_S,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        mkdir=True,
    )
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _parse_metadata(raw: object) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["metadata"] = _parse_metadata(data.get("metadata"))
    return data


def _task_select(conn: sqlite3.Connection, board_id: str, task_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM kanban_tasks WHERE board_id = ? AND task_id = ?",
        (board_id, task_id),
    ).fetchone()
    return _row_to_task(row) if row is not None else None


def _task_depends(conn: sqlite3.Connection, board_id: str, task_id: str) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT depends_on FROM kanban_dependencies "
            "WHERE board_id = ? AND task_id = ? ORDER BY depends_on",
            (board_id, task_id),
        )
    ]


def _all_task_columns(conn: sqlite3.Connection, board_id: str) -> dict[str, str]:
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "SELECT task_id, column FROM kanban_tasks WHERE board_id = ?", (board_id,)
        )
    }


def _validate_dependency_graph(
    conn: sqlite3.Connection, board_id: str, task_id: str, depends_on: list[str]
) -> None:
    if task_id in depends_on:
        raise BoardError(f"task {task_id} cannot depend on itself")
    known = _all_task_columns(conn, board_id)
    missing = [dep for dep in depends_on if dep not in known]
    if missing:
        raise BoardError(f"unknown dependency task(s): {missing}")

    def reaches(start: str, target: str, seen: set[str]) -> bool:
        if start == target:
            return True
        if start in seen:
            return False
        seen.add(start)
        deps = _task_depends(conn, board_id, start)
        return any(reaches(dep, target, seen) for dep in deps)

    for dep in depends_on:
        if reaches(dep, task_id, set()):
            raise BoardError(f"dependency cycle: {task_id} -> {dep}")


def _append_event(
    conn: sqlite3.Connection,
    board_id: str,
    task_id: str,
    kind: str,
    *,
    actor: str = "",
    payload: dict[str, Any] | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO kanban_events(board_id, task_id, kind, actor, payload, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            board_id,
            task_id,
            str(kind),
            str(actor or ""),
            json.dumps(payload or {}, ensure_ascii=False, default=str),
            time.time(),
        ),
    )
    return int(cur.lastrowid or 0)


def create_task(
    board_id: str,
    title: str,
    body: str,
    *,
    task_id: str | None = None,
    functional_role: str = "executor",
    expert_id: str | None = None,
    priority: int = 0,
    depends_on: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    actor: str = "",
) -> dict[str, Any]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id) if task_id else f"task-{uuid.uuid4().hex[:8]}"
    role = str(functional_role or "executor").strip()
    if role not in {"executor", "explore"}:
        raise BoardError(f"unsupported functional_role: {role!r}")
    deps = sorted({str(dep).strip() for dep in (depends_on or []) if str(dep).strip()})
    now = time.time()
    with _write_conn() as conn:
        if _task_select(conn, board, tid) is not None:
            raise BoardConflictError(f"board task already exists: {board}/{tid}")
        _validate_dependency_graph(conn, board, tid, deps)
        conn.execute(
            "INSERT INTO kanban_tasks(board_id, task_id, column, title, body, "
            "functional_role, expert_id, priority, created_at, updated_at, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                board,
                tid,
                BoardColumn.QUEUED.value,
                str(title or ""),
                str(body or ""),
                role,
                str(expert_id or "") or None,
                int(priority),
                now,
                now,
                json.dumps(metadata or {}, ensure_ascii=False, default=str),
            ),
        )
        for dep in deps:
            conn.execute(
                "INSERT INTO kanban_dependencies(board_id, task_id, depends_on) VALUES (?, ?, ?)",
                (board, tid, dep),
            )
        _append_event(conn, board, tid, "created", actor=actor)
        return _task_select(conn, board, tid) or {}


def get_task(board_id: str, task_id: str) -> dict[str, Any] | None:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    with _read_conn() as conn:
        task = _task_select(conn, board, tid)
        if task is None:
            return None
        task["depends_on"] = _task_depends(conn, board, tid)
        return task


def list_tasks(
    board_id: str, *, column: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    board = validate_board_id(board_id)
    capped = max(1, min(int(limit), 500))
    with _read_conn() as conn:
        if column:
            rows = conn.execute(
                "SELECT * FROM kanban_tasks WHERE board_id = ? AND column = ? "
                "ORDER BY priority DESC, created_at ASC, task_id LIMIT ?",
                (board, str(column), capped),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM kanban_tasks WHERE board_id = ? "
                "ORDER BY priority DESC, created_at ASC, task_id LIMIT ?",
                (board, capped),
            ).fetchall()
        out = []
        for row in rows:
            task = _row_to_task(row)
            task["depends_on"] = _task_depends(conn, board, task["task_id"])
            out.append(task)
        return out


def board_tables_exist() -> bool:
    """True when the board tables already exist (read-only check, creates nothing)."""
    path = Path(_DB_PATH)
    if not path.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kanban_tasks'"
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def list_boards() -> list[str]:
    with _read_conn() as conn:
        return [
            str(row[0])
            for row in conn.execute("SELECT DISTINCT board_id FROM kanban_tasks ORDER BY board_id")
        ]


def list_dependencies(board_id: str, task_id: str) -> list[str]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    with _read_conn() as conn:
        return _task_depends(conn, board, tid)


def list_direct_parent_tasks(board_id: str, task_id: str) -> list[dict[str, Any]]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    with _read_conn() as conn:
        rows = conn.execute(
            "SELECT t.* FROM kanban_dependencies d "
            "JOIN kanban_tasks t ON t.board_id = d.board_id AND t.task_id = d.depends_on "
            "WHERE d.board_id = ? AND d.task_id = ? AND t.column = ? "
            "ORDER BY t.created_at, t.task_id",
            (board, tid, BoardColumn.DONE.value),
        ).fetchall()
        return [_row_to_task(row) for row in rows]


def claim_task(
    board_id: str, task_id: str, claim_owner: str, ttl_seconds: float | None = None
) -> bool:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    ttl = float(BOARD["claim_ttl_seconds"] if ttl_seconds is None else ttl_seconds)
    if ttl <= 0:
        ttl = float(BOARD["claim_ttl_seconds"])
    now = time.time()
    with _write_conn() as conn:
        cur = conn.execute(
            "UPDATE kanban_tasks SET claim_owner = ?, claim_expires_at = ?, updated_at = ? "
            "WHERE board_id = ? AND task_id = ? AND column = ? "
            "AND claim_owner IS NULL AND (run_id IS NULL OR run_id = '') "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM kanban_dependencies d "
            "  LEFT JOIN kanban_tasks p ON p.board_id = d.board_id AND p.task_id = d.depends_on "
            "  WHERE d.board_id = kanban_tasks.board_id AND d.task_id = kanban_tasks.task_id "
            "  AND (p.column IS NULL OR p.column != ?)"
            ")",
            (
                str(claim_owner),
                now + ttl,
                now,
                board,
                tid,
                BoardColumn.QUEUED.value,
                BoardColumn.DONE.value,
            ),
        )
        if cur.rowcount != 1:
            return False
        _append_event(conn, board, tid, "claimed", actor=str(claim_owner))
        return True


def release_claim(board_id: str, task_id: str, *, actor: str = "") -> bool:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    now = time.time()
    with _write_conn() as conn:
        cur = conn.execute(
            "UPDATE kanban_tasks SET claim_owner = NULL, claim_expires_at = NULL, updated_at = ? "
            "WHERE board_id = ? AND task_id = ? AND claim_owner IS NOT NULL",
            (now, board, tid),
        )
        return cur.rowcount == 1


def mark_task_running(
    board_id: str,
    task_id: str,
    run_id: str,
    *,
    flow_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    now = time.time()
    with _write_conn() as conn:
        task = _task_select(conn, board, tid)
        if task is None:
            raise BoardNotFoundError(f"board task not found: {board}/{tid}")
        validate_transition(task["column"], BoardColumn.RUNNING, kernel=True)
        conn.execute(
            "UPDATE kanban_tasks SET column = ?, run_id = ?, flow_id = ?, session_id = ?, "
            "claim_owner = NULL, claim_expires_at = NULL, updated_at = ? "
            "WHERE board_id = ? AND task_id = ?",
            (
                BoardColumn.RUNNING.value,
                str(run_id),
                str(flow_id or "") or None,
                str(session_id or "") or None,
                now,
                board,
                tid,
            ),
        )
        _append_event(conn, board, tid, "running", payload={"run_id": str(run_id)})
        updated = _task_select(conn, board, tid) or {}
        updated["depends_on"] = _task_depends(conn, board, tid)
        return updated


def mark_task_blocked(
    board_id: str, task_id: str, reason: str, *, kernel: bool = True, actor: str = ""
) -> dict[str, Any]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    now = time.time()
    with _write_conn() as conn:
        task = _task_select(conn, board, tid)
        if task is None:
            raise BoardNotFoundError(f"board task not found: {board}/{tid}")
        validate_transition(task["column"], BoardColumn.BLOCKED, kernel=kernel)
        conn.execute(
            "UPDATE kanban_tasks SET column = ?, terminal_reason = ?, claim_owner = NULL, "
            "claim_expires_at = NULL, updated_at = ? WHERE board_id = ? AND task_id = ?",
            (BoardColumn.BLOCKED.value, str(reason or ""), now, board, tid),
        )
        _append_event(
            conn, board, tid, "blocked", actor=actor, payload={"reason": str(reason or "")}
        )
        updated = _task_select(conn, board, tid) or {}
        updated["depends_on"] = _task_depends(conn, board, tid)
        return updated


def mark_task_done(
    board_id: str,
    task_id: str,
    *,
    result: str | None = None,
    handoff: dict[str, Any] | None = None,
    flow_id: str | None = None,
) -> dict[str, Any]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    now = time.time()
    with _write_conn() as conn:
        task = _task_select(conn, board, tid)
        if task is None:
            raise BoardNotFoundError(f"board task not found: {board}/{tid}")
        validate_transition(task["column"], BoardColumn.DONE, kernel=True)
        metadata = dict(task.get("metadata") or {})
        if result is not None:
            metadata["result"] = str(result)[:24000]
        if handoff is not None:
            metadata["handoff"] = handoff
        conn.execute(
            "UPDATE kanban_tasks SET column = ?, terminal_reason = NULL, metadata = ?, "
            "claim_owner = NULL, claim_expires_at = NULL, updated_at = ? "
            "WHERE board_id = ? AND task_id = ?",
            (BoardColumn.DONE.value, json.dumps(metadata, ensure_ascii=False), now, board, tid),
        )
        _append_event(conn, board, tid, "done", payload={"flow_id": str(flow_id or "")})
        updated = _task_select(conn, board, tid) or {}
        updated["depends_on"] = _task_depends(conn, board, tid)
        return updated


def move_task(
    board_id: str,
    task_id: str,
    target: str,
    *,
    expected_updated_at: float | None = None,
    actor: str = "user",
    reason: str = "",
) -> dict[str, Any]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    try:
        dest = BoardColumn(str(target))
    except ValueError as exc:
        raise BoardError(f"unknown board column: {target!r}") from exc
    now = time.time()
    with _write_conn() as conn:
        task = _task_select(conn, board, tid)
        if task is None:
            raise BoardNotFoundError(f"board task not found: {board}/{tid}")
        if expected_updated_at is not None and float(task["updated_at"]) != float(
            expected_updated_at
        ):
            raise BoardConflictError(f"board task {board}/{tid} was modified concurrently")
        validate_transition(task["column"], dest, kernel=False)
        sets = ["column = ?", "updated_at = ?"]
        params: list[Any] = [dest.value, now]
        if dest == BoardColumn.QUEUED:
            sets.extend(
                [
                    "run_id = NULL",
                    "flow_id = NULL",
                    "session_id = NULL",
                    "terminal_reason = NULL",
                    "claim_owner = NULL",
                    "claim_expires_at = NULL",
                ]
            )
        elif dest == BoardColumn.CANCELLED:
            sets.append("terminal_reason = ?")
            params.append(str(reason or "cancelled"))
        where = "WHERE board_id = ? AND task_id = ?"
        if expected_updated_at is not None:
            where += " AND updated_at = ?"
            params.append(float(expected_updated_at))
        cur = conn.execute(
            f"UPDATE kanban_tasks SET {', '.join(sets)} {where}",
            (*params, board, tid),
        )
        if cur.rowcount != 1:
            raise BoardConflictError(f"board task {board}/{tid} was modified concurrently")
        _append_event(
            conn, board, tid, "moved", actor=actor, payload={"target": dest.value, "reason": reason}
        )
        updated = _task_select(conn, board, tid) or {}
        updated["depends_on"] = _task_depends(conn, board, tid)
        return updated


def add_task_event(
    board_id: str,
    task_id: str,
    kind: str,
    *,
    actor: str = "",
    payload: dict[str, Any] | None = None,
) -> int:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    with _write_conn() as conn:
        return _append_event(conn, board, tid, kind, actor=actor, payload=payload)


def add_task_comment(board_id: str, task_id: str, author: str, body: str) -> int:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    with _write_conn() as conn:
        if _task_select(conn, board, tid) is None:
            raise BoardNotFoundError(f"board task not found: {board}/{tid}")
        return _append_event(
            conn, board, tid, "comment", actor=str(author or ""), payload={"body": str(body)}
        )


def list_task_comments(board_id: str, task_id: str, limit: int = 20) -> list[dict[str, Any]]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    capped = max(1, min(int(limit), 100))
    with _read_conn() as conn:
        rows = conn.execute(
            "SELECT event_id, actor, payload, created_at FROM kanban_events "
            "WHERE board_id = ? AND task_id = ? AND kind = 'comment' "
            "ORDER BY event_id DESC LIMIT ?",
            (board, tid, capped),
        ).fetchall()
        rows = list(reversed(rows))
        out = []
        for row in rows:
            payload = _parse_metadata(row["payload"])
            out.append(
                {
                    "event_id": int(row["event_id"]),
                    "author": str(row["actor"] or ""),
                    "body": str(payload.get("body") or ""),
                    "created_at": float(row["created_at"] or 0.0),
                }
            )
        return out


def list_task_attachments(board_id: str, task_id: str) -> list[dict[str, Any]]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    with _read_conn() as conn:
        rows = conn.execute(
            "SELECT board_id, task_id, name, path, bytes, sha256, created_at "
            "FROM task_attachments WHERE board_id = ? AND task_id = ? ORDER BY name",
            (board, tid),
        ).fetchall()
        return [dict(row) for row in rows]


def upsert_task_attachment(
    board_id: str, task_id: str, name: str, path: str, size: int, sha256: str
) -> dict[str, Any]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    now = time.time()
    with _write_conn() as conn:
        if _task_select(conn, board, tid) is None:
            raise BoardNotFoundError(f"board task not found: {board}/{tid}")
        conn.execute(
            "INSERT INTO task_attachments(board_id, task_id, name, path, bytes, sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(board_id, task_id, name) DO UPDATE SET "
            "path = excluded.path, bytes = excluded.bytes, sha256 = excluded.sha256, "
            "created_at = excluded.created_at",
            (board, tid, name, path, int(size), sha256, now),
        )
        return {
            "board_id": board,
            "task_id": tid,
            "name": name,
            "path": path,
            "bytes": int(size),
            "sha256": sha256,
            "created_at": now,
        }


def merge_task_metadata(board_id: str, task_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    board = validate_board_id(board_id)
    tid = validate_task_id(task_id)
    for _ in range(3):
        now = time.time()
        with _write_conn() as conn:
            task = _task_select(conn, board, tid)
            if task is None:
                raise BoardNotFoundError(f"board task not found: {board}/{tid}")
            metadata = dict(task.get("metadata") or {})
            metadata.update(patch)
            cur = conn.execute(
                "UPDATE kanban_tasks SET metadata = ?, updated_at = ? "
                "WHERE board_id = ? AND task_id = ? AND updated_at = ?",
                (
                    json.dumps(metadata, ensure_ascii=False, default=str),
                    now,
                    board,
                    tid,
                    task["updated_at"],
                ),
            )
            if cur.rowcount == 1:
                updated = _task_select(conn, board, tid) or {}
                updated["depends_on"] = _task_depends(conn, board, tid)
                return updated
    raise BoardConflictError(f"board task {board}/{tid} metadata update conflicted")


def list_running_tasks(board_id: str) -> list[dict[str, Any]]:
    board = validate_board_id(board_id)
    with _read_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM kanban_tasks WHERE board_id = ? AND column = ?",
            (board, BoardColumn.RUNNING.value),
        ).fetchall()
        out = []
        for row in rows:
            task = _row_to_task(row)
            task["depends_on"] = _task_depends(conn, board, task["task_id"])
            out.append(task)
        return out


def list_expired_unspawned_claims(board_id: str, now: float | None = None) -> list[dict[str, Any]]:
    board = validate_board_id(board_id)
    cutoff = time.time() if now is None else float(now)
    with _read_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM kanban_tasks WHERE board_id = ? AND column = ? "
            "AND claim_owner IS NOT NULL AND claim_expires_at IS NOT NULL "
            "AND claim_expires_at < ? AND (run_id IS NULL OR run_id = '')",
            (board, BoardColumn.QUEUED.value, cutoff),
        ).fetchall()
        return [_row_to_task(row) for row in rows]
