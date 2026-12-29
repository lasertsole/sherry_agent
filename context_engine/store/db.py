"""The MesMemory SQLite handle: one process-wide, serialized connection.

This module deliberately does NOT use the short-lived-connection skeleton of
``agent.tools.pub_base.sqlite_store.BaseSQLiteRepository`` (design audit M14):
the registry stores there open a fresh connection per operation, but MesMemory's
contract is a single shared handle, and moving it would change transaction and
concurrency semantics rather than merely removing boilerplate. Concretely:

* ``isolation_level=None`` (autocommit) and ``check_same_thread=False``: the
  store is reached from the event loop and from ``asyncio.to_thread`` workers,
  so two callers can execute on the SAME handle at once. SQLite's statement
  handle is not thread-safe (the loser raises ``InterfaceError: You can only
  execute one statement at a time`` and the caller — tool-result persistence —
  fails open, silently losing a row), so every statement runs under
  :class:`_SerializedConnection`'s re-entrant ``_stmt_lock``. Per-call
  connections would avoid that hazard at the cost of losing the shared lock
  that call sites depend on.
* Call sites rely on the handle's OWN context-manager commit semantics:
  ``with _shared_db():`` blocks in ``core.py`` execute statements and rely on
  the exit commit. A per-operation connection would mean the ``with`` block
  commits a different handle than the one the statements ran on.
* Logical, multi-statement units are serialized by module-level locks rather
  than SQL transactions — ``_turn_assign_lock`` guards the read-MAX-then-INSERT
  turn assignment, and turn stamps share the same critical section — precisely
  because the connection is in autocommit mode. Splitting work across
  connections would either need explicit ``BEGIN IMMEDIATE`` transactions (new
  lock ordering and retry behavior) or would weaken those invariants.
* The schema is built with ``executescript`` (base tables, named and partial
  indexes, two FTS5 virtual tables with six sync triggers, plus the
  long-term-memory tables) and is created once on the shared handle; the base's
  per-table DDL hooks cannot express it, and this is the hottest write path in
  the process (every persisted message), where opening a connection per
  operation is pure overhead.

Cross-process contention is already handled the way the audit asks: WAL is
enabled in the database header, ``busy_timeout`` (``MES_MEMORY["busy_timeout_s"]``,
10s) is set on the connection, and connect itself retries a locked boot up to
``connect_attempts`` times. Any future consolidation should keep this handle
model rather than force the store into the short-lived base.

The 2026-11-13 audit's single-connection serialization item (M16) was reviewed
against this contract and kept: a pool of connections would change the
``with _shared_db():`` commit semantics call sites depend on and reintroduce
the silent-lost-row failure the statement lock closed. The serialized
throughput ceiling is an accepted trade-off, not an unresolved defect.
"""

import threading
import time
import sqlite3
from typing import Any
from pathlib import Path
from loguru import logger
from config import SRC_DIR
from config.features import MES_MEMORY

_db_path: Path = SRC_DIR / "store/mes_memory/mes_memory.db"
# Guards singleton creation (unlocked double-check leaked connections).
_db_lock = threading.Lock()

# Serializes STATEMENTS on the shared connection. The store deliberately shares
# one connection across threads (``check_same_thread=False``) and offloads work
# with ``asyncio.to_thread``, so two callers can reach ``execute`` at the same
# instant. SQLite's statement handle is not thread-safe: the loser raises
# ``InterfaceError: You can only execute one statement at a time``, and the
# caller — tool-result persistence — logs it and fails open, silently losing the
# row (measured on CI: 3 concurrent tool results landed 2 rows). The lock is
# re-entrant and innermost: no caller takes it and then another store lock, so it
# cannot deadlock against ``_turn_assign_lock``/``_turn_stamp_lock``.
_stmt_lock = threading.RLock()


class _SerializedConnection:
    """A ``sqlite3.Connection`` whose statements never run concurrently.

    Everything else (``row_factory``, ``close``, ``in_transaction``, the context
    manager protocol) delegates to the wrapped connection, so call sites keep
    treating this as the connection they always had.
    """

    __slots__ = ("_conn",)

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        with _stmt_lock:
            return self._conn.execute(*args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        with _stmt_lock:
            return self._conn.executemany(*args, **kwargs)

    def executescript(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        with _stmt_lock:
            return self._conn.executescript(*args, **kwargs)

    def commit(self) -> None:
        with _stmt_lock:
            self._conn.commit()

    def begin_transaction(self) -> None:
        """Hold the statement lock until :meth:`end_transaction` (atomic unit).

        Per-statement locking is enough for a single statement, but an explicit
        BEGIN/COMMIT spans several: without this hold another thread's statement
        could run between them on the SAME connection and observe a half-applied
        write. Re-entrant, so the statements made by the holder still pass
        through :meth:`execute`; the caller must pair this with end_transaction
        in a finally block.
        """
        _stmt_lock.acquire()

    def end_transaction(self) -> None:
        """Release the hold taken by :meth:`begin_transaction`."""
        _stmt_lock.release()

    def close(self) -> None:
        with _stmt_lock:
            self._conn.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __enter__(self) -> "_SerializedConnection":
        # Return the proxy, not the wrapped connection: statements inside a
        # ``with _shared_db():`` block must go through the lock too.
        self._conn.__enter__()
        return self

    def __exit__(self, *exc_info: Any) -> Any:
        return self._conn.__exit__(*exc_info)


# Busy-wait budget before "database is locked"; 1.0s starved under contention.
SQLITE_BUSY_TIMEOUT_S = MES_MEMORY["busy_timeout_s"]
# Retries for transient "database is locked" during connect.
_CONNECT_ATTEMPTS = MES_MEMORY["connect_attempts"]
_RETRY_DELAY_S = MES_MEMORY["retry_delay_s"]


#: The shared handle: a real connection wrapped in :class:`_SerializedConnection`,
#: so it is typed as either — call sites use it as a connection in both cases.
ConnectionLike = sqlite3.Connection | _SerializedConnection
_db: ConnectionLike | None = None


def _is_locked_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _is_corruption_error(exc: sqlite3.DatabaseError) -> bool:
    msg = str(exc).lower()
    return "not a database" in msg or "malformed" in msg or "file is encrypted" in msg


def _quarantine_corrupt_db(path: Path) -> Path:
    """Move a corrupt MesMemory DB (and WAL sidecars) aside; keep the bytes."""
    import time

    target = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
    for suffix in ("", "-wal", "-shm"):
        source = Path(f"{path}{suffix}")
        if source.exists():
            source.replace(Path(f"{target}{suffix}"))
    return target


def _connect_with_retry() -> sqlite3.Connection:
    quarantined = False
    for attempt in range(1, _CONNECT_ATTEMPTS + 1):
        db: sqlite3.Connection | None = None
        try:
            db = sqlite3.connect(
                _db_path.resolve(),
                check_same_thread=False,
                timeout=SQLITE_BUSY_TIMEOUT_S,
                isolation_level=None,
            )
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            build_schema_v1(db)
            return db
        except sqlite3.OperationalError as exc:
            if not _is_locked_error(exc):
                raise
            if db is not None:
                try:
                    db.close()
                except sqlite3.Error:  # noqa: S110
                    pass
            if attempt == _CONNECT_ATTEMPTS:
                logger.error("mes_memory: still locked after {} attempts", attempt)
                raise
            logger.warning(
                "mes_memory locked, retry {}/{} in {:.1f}s",
                attempt,
                _CONNECT_ATTEMPTS,
                _RETRY_DELAY_S * attempt,
            )
            time.sleep(_RETRY_DELAY_S * attempt)
        except sqlite3.DatabaseError as exc:
            if not _is_corruption_error(exc) or quarantined:
                raise
            quarantined = True
            if db is not None:
                try:
                    db.close()
                except sqlite3.Error:  # noqa: S110
                    pass
            target = _quarantine_corrupt_db(_db_path)
            logger.error(
                "mes_memory: corrupt database at {} ({}) quarantined to {}; recreating",
                _db_path,
                exc,
                target,
            )
            continue
    raise sqlite3.OperationalError("database is locked")


def build_schema_v1(db: sqlite3.Connection) -> None:
    """Create the complete MesMemory schema.

    One call creates every table, index, FTS5 virtual table and trigger the
    current code expects, so a new database is fully provisioned. The DDL below
    carries the messages columns (images/audios/videos, model tokens, origin,
    reasoning_tokens, idempotency_key, context_eligible, parent_message_id,
    compacted, compaction_checkpoint_id, turn_id), all named indexes, both FTS5
    tables with their six sync triggers, and the auxiliary tables
    (message_embeddings, compression_locks, events, context_epoch, session_leafs,
    compaction_checkpoints, persisted_message_ids) plus the long-term memory
    tables (memory_entries, memory_settings) created by :func:`build_memory_schema`.
    """
    db.executescript("""
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        turn_num INTEGER NOT NULL,
        session_id TEXT NOT NULL,
        -- Per-conversation-turn uuid stamped by the persist batch. NULL = a
        -- row written before the stamp existed; '' = no turn scope active.
        turn_id TEXT,
        role TEXT NOT NULL,
        content TEXT,
        tool_call_id TEXT,
        tool_calls TEXT,
        tool_status TEXT,
        tool_name TEXT,
        timestamp TEXT NOT NULL,
        ts_ms INTEGER NOT NULL,
        finish_reason TEXT,
        reasoning TEXT,
        reasoning_content TEXT,
        images TEXT,
        audios TEXT,
        videos TEXT,
        model_name TEXT,
        input_tokens INTEGER,
        output_tokens INTEGER,
        cache_read_tokens INTEGER,
        origin TEXT,
        reasoning_tokens INTEGER,
        -- Tool execution wall-clock, in whole milliseconds. Produced by a
        -- ``time.monotonic()`` difference in message_persistence (never a wall
        -- clock subtraction: an NTP step must not make a duration negative).
        tool_duration_ms INTEGER,
        idempotency_key TEXT,
        context_eligible INTEGER NOT NULL DEFAULT 1,
        parent_message_id INTEGER,
        compacted INTEGER NOT NULL DEFAULT 0,
        compaction_checkpoint_id INTEGER
    );
    
    CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages(session_id, timestamp);
    CREATE INDEX IF NOT EXISTS idx_messages_turn_num ON messages(session_id, turn_num);
    CREATE INDEX IF NOT EXISTS idx_messages_turn_id
        ON messages(session_id, turn_id) WHERE turn_id IS NOT NULL AND turn_id != '';
    CREATE INDEX IF NOT EXISTS idx_messages_session_role ON messages(session_id, role);
    CREATE INDEX IF NOT EXISTS idx_messages_parent ON messages(session_id, parent_message_id);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_idempotency
        ON messages(idempotency_key) WHERE idempotency_key IS NOT NULL;
    -- compacted / context_eligible are deliberately NOT indexed (2026-09 SQLite
    -- index audit): both are low-cardinality booleans filtered AFTER
    -- idx_messages_turn_num has narrowed the scan to a turn range, so a
    -- dedicated index would add write cost for no measurable read gain.
    
    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
        content
    );
    
    CREATE TRIGGER IF NOT EXISTS messages_fts_insert AFTER INSERT ON messages BEGIN
        INSERT INTO messages_fts(rowid, content) VALUES (
        new.id,
        COALESCE(new.content, '') || ' ' || COALESCE(new.tool_name, '') || ' ' || COALESCE(new.tool_calls, '')
        );
    END;
    
    CREATE TRIGGER IF NOT EXISTS messages_fts_delete AFTER DELETE ON messages BEGIN
        DELETE FROM messages_fts WHERE rowid = old.id;
    END;
    
    CREATE TRIGGER IF NOT EXISTS messages_fts_update AFTER UPDATE ON messages BEGIN
        DELETE FROM messages_fts WHERE rowid = old.id;
        INSERT INTO messages_fts(rowid, content) VALUES (
        new.id,
        COALESCE(new.content, '') || ' ' || COALESCE(new.tool_name, '') || ' ' || COALESCE(new.tool_calls, '')
        );
    END;
    
    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts_trigram USING fts5(
        content,
        tokenize='trigram'
    );
    
    CREATE TRIGGER IF NOT EXISTS messages_fts_trigram_insert AFTER INSERT ON messages BEGIN
        INSERT INTO messages_fts_trigram(rowid, content) VALUES (
            new.id,
            COALESCE(new.content, '') || ' ' || COALESCE(new.tool_name, '') || ' ' || COALESCE(new.tool_calls, '')
        );
    END;
    
    CREATE TRIGGER IF NOT EXISTS messages_fts_trigram_delete AFTER DELETE ON messages BEGIN
        DELETE FROM messages_fts_trigram WHERE rowid = old.id;
    END;
    
    CREATE TRIGGER IF NOT EXISTS messages_fts_trigram_update AFTER UPDATE ON messages BEGIN
        DELETE FROM messages_fts_trigram WHERE rowid = old.id;
        INSERT INTO messages_fts_trigram(rowid, content) VALUES (
            new.id,
            COALESCE(new.content, '') || ' ' || COALESCE(new.tool_name, '') || ' ' || COALESCE(new.tool_calls, '')
        );
    END;
    
    CREATE TABLE IF NOT EXISTS message_embeddings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        message_id INTEGER NOT NULL UNIQUE,
        embedding BLOB NOT NULL,
        model TEXT NOT NULL,
        dim INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (message_id) REFERENCES messages(id)
    );
    
    CREATE INDEX IF NOT EXISTS idx_embeddings_session ON message_embeddings(session_id);
    
    CREATE TABLE IF NOT EXISTS compression_locks (
        session_id TEXT PRIMARY KEY,
        holder TEXT NOT NULL,
        acquired_at REAL NOT NULL,
        ttl INTEGER NOT NULL DEFAULT 300,
        renew_count INTEGER DEFAULT 0
    );
    
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        type TEXT NOT NULL,
        data TEXT NOT NULL,
        seq INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(session_id, seq)
    );
    
    CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, seq);
    
    CREATE TABLE IF NOT EXISTS context_epoch (
        session_id TEXT PRIMARY KEY,
        baseline TEXT NOT NULL,
        snapshot TEXT NOT NULL,
        baseline_seq INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    
    CREATE TABLE IF NOT EXISTS session_leafs (
        session_id TEXT PRIMARY KEY,
        leaf_message_id INTEGER NOT NULL,
        updated_at TEXT NOT NULL
    );
    
    CREATE TABLE IF NOT EXISTS compaction_checkpoints (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        checkpoint_seq INTEGER NOT NULL,
        pre_compaction_turn INTEGER NOT NULL,
        post_compaction_turn INTEGER NOT NULL,
        summary_text TEXT,
        created_at TEXT NOT NULL
    );
    
    CREATE INDEX IF NOT EXISTS idx_compaction_session
        ON compaction_checkpoints(session_id, checkpoint_seq);
    
    CREATE TABLE IF NOT EXISTS persisted_message_ids (
        session_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (session_id, message_id)
    );
    """)
    build_memory_schema(db)
    db.commit()


def build_memory_schema(db: sqlite3.Connection) -> None:
    """Create only the long-term memory tables (repository-private test DBs).

    ``build_schema_v1`` calls this after the MesMemory schema so a production
    database is complete in one session; the memory repository's isolated test
    databases call it alone and skip the FTS/trigger work they never use.
    """
    db.executescript("""
    -- Long-term memory entries (MEMORY / USER / FACTS). One row per §-entry;
    -- the three targets keep their own char budgets. Archived rows are soft-
    -- deleted: eviction, manual removal and consolidation all keep the text
    -- recoverable from the memory panel. ``created_at``/``last_used`` are epoch
    -- milliseconds so a SQL comparison needs no date parsing.
    CREATE TABLE IF NOT EXISTS memory_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        target TEXT NOT NULL,
        content TEXT NOT NULL,
        entry_type TEXT,
        origin_session TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER,
        last_used INTEGER,
        usage_count INTEGER NOT NULL DEFAULT 0,
        char_count INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0,
        archived_at INTEGER,
        archived_reason TEXT,
        compaction_epoch INTEGER DEFAULT 0,
        embedding BLOB,
        embedding_model TEXT,
        embedding_dim INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_memory_target
        ON memory_entries(target) WHERE archived = 0;
    CREATE INDEX IF NOT EXISTS idx_memory_usage
        ON memory_entries(last_used) WHERE archived = 0;
    CREATE INDEX IF NOT EXISTS idx_memory_origin
        ON memory_entries(origin_session);

    -- 2026-11-24 index audit: prune_unused() ages rows by
    -- COALESCE(last_used, created_at), so the bare-column idx_memory_usage
    -- above cannot serve it (planner fell back to a full index scan + sort).
    -- This expression index matches the predicate AND the ORDER BY exactly.
    CREATE INDEX IF NOT EXISTS idx_memory_entries_aging
        ON memory_entries(COALESCE(last_used, created_at), id) WHERE archived = 0;
    -- active_entries_ordered() builds the system prompt on every turn and
    -- sorts by created_at / usage_count under `target = ?`; cover both so the
    -- hot path no longer needs a temp B-tree. (sort=updated / sort=last_used
    -- are covered by the COALESCE index / the aging index respectively.)
    CREATE INDEX IF NOT EXISTS idx_memory_entries_target_created
        ON memory_entries(target, created_at, id) WHERE archived = 0;
    CREATE INDEX IF NOT EXISTS idx_memory_entries_target_usage
        ON memory_entries(target, usage_count, id) WHERE archived = 0;
    -- 2026-11-24 index audit: the embedding job and semantic recall filter
    -- embedding IS NULL / IS NOT NULL on active rows. Two partial indexes keep
    -- the target prefix (list_missing/list_with filter on target) while excluding
    -- the opposite embedding state and archived rows from each side.
    CREATE INDEX IF NOT EXISTS idx_memory_entries_missing_embedding
        ON memory_entries(target, id) WHERE archived = 0 AND embedding IS NULL;
    CREATE INDEX IF NOT EXISTS idx_memory_entries_has_embedding
        ON memory_entries(target, id) WHERE archived = 0 AND embedding IS NOT NULL;

    -- UI-editable memory limits (capacity caps, aging window). Absent rows
    -- fall back to config.features.agent_side.memory_tool defaults, so an
    -- untouched install behaves exactly like the code defaults.
    CREATE TABLE IF NOT EXISTS memory_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """)
    db.commit()


def get_db_path() -> Path:
    """Public read access to the MesMemory database file path."""
    return _db_path


def get_db() -> ConnectionLike:
    global _db
    if _db is not None:
        return _db

    with _db_lock:
        if _db is not None:
            return _db

        _db_path.parent.mkdir(parents=True, exist_ok=True)
        _db = _SerializedConnection(_connect_with_retry())

    return _db
