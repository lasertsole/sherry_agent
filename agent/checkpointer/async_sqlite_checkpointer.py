import sqlite3
import time
from pathlib import Path

import aiosqlite
from loguru import logger
from config import SRC_DIR
from pub.func import rand_str_to_int
from agent.checkpointer.pragmas import connect_with_busy_timeout
from agent.checkpointer.thread_safe_checkpointer import (
    ThreadSafeAsyncSqliteSaver,
)


def _quarantine_corrupt_checkpoint(path: Path) -> Path:
    """Move a corrupt checkpoint DB (and WAL sidecars) aside; keep the bytes."""
    target = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
    for suffix in ("", "-wal", "-shm"):
        source = Path(f"{path}{suffix}")
        if source.exists():
            source.replace(Path(f"{target}{suffix}"))
    return target


async def _open_checkpointer(path: Path) -> aiosqlite.Connection:
    conn = await connect_with_busy_timeout(path)
    try:
        # busy_timeout first: WAL is inherited from the database header, but the
        # timeout is per connection, and every other module opens its own.
        await conn.execute("PRAGMA journal_mode = WAL")
        await conn.execute("PRAGMA foreign_keys = ON")
        await conn.execute("PRAGMA cache_size=-64000")
    except BaseException:
        await conn.close()
        raise
    return conn


# Create async sqlite checkpointer
async def build_async_sqlite_checkpointer() -> ThreadSafeAsyncSqliteSaver:
    checkpoints_dir: Path = (SRC_DIR / "checkpoints").resolve()
    checkpoints_dir.mkdir(parents=True, exist_ok=True)
    sqlite_file_path: Path = checkpoints_dir / "sqlite.db"

    try:
        conn = await _open_checkpointer(sqlite_file_path)
    except sqlite3.DatabaseError as exc:
        # A truncated/corrupt checkpoint DB must not take the backend down: keep
        # the bytes aside (never delete them) and start a fresh store. The loss
        # is logged; the next boot sees a valid database.
        quarantined = _quarantine_corrupt_checkpoint(sqlite_file_path)
        logger.error(
            "checkpointer: corrupt database at {} ({}) quarantined to {}; recreating",
            sqlite_file_path,
            exc,
            quarantined,
        )
        conn = await _open_checkpointer(sqlite_file_path)
    return ThreadSafeAsyncSqliteSaver(conn)


# Delete all chat records for a given session_id
async def delete_thread_history(session_id: str) -> None:
    """Delete all chat records (checkpoints + writes) for the given thread_id."""
    thread_id: int = rand_str_to_int(session_id)

    checkpoints_dir: Path = (SRC_DIR / "checkpoints").resolve()
    sqlite_file_path: Path = checkpoints_dir / "sqlite.db"

    # async with guarantees the connection (and its file handle) is closed on
    # both success and failure paths — without it, every clear_session call
    # leaked one connection. Uncommitted work is rolled back on close.
    conn = await connect_with_busy_timeout(sqlite_file_path)
    try:
        await conn.execute("DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,))
        await conn.execute("DELETE FROM writes WHERE thread_id = ?", (thread_id,))
        await conn.commit()
    finally:
        await conn.close()


async def prune_session_checkpoints(session_id: str) -> dict[str, int]:
    """Keep only the latest top-level checkpoint for one session's thread.

    Thin module-level seam for the turn-end cleanup: callers (server turn_runner)
    do not own a graph/checkpointer instance and must not import the saver's
    internals. Opens a short-lived connection; a missing DB is a no-op.
    """
    checkpoints_dir: Path = (SRC_DIR / "checkpoints").resolve()
    sqlite_file_path: Path = checkpoints_dir / "sqlite.db"
    if not sqlite_file_path.exists():
        return dict(kept=0, deleted_checkpoints=0, deleted_writes=0)

    conn = await connect_with_busy_timeout(sqlite_file_path)
    try:
        saver = ThreadSafeAsyncSqliteSaver(conn)
        return await saver.aclean_thread_checkpoints(str(rand_str_to_int(session_id)))
    finally:
        await conn.close()
