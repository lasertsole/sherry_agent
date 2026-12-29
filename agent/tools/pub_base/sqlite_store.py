"""Shared SQLite connection + lazy schema-init skeleton for tool registries.

The todolist, taskflow and subagent registries historically owned separate
SQLite databases (they now share ``src/data/registry.db`` as distinct tables),
but all three still use the same connection lifecycle:

* every connection sets ``PRAGMA busy_timeout`` as its FIRST statement, so a
  contended write waits for the lock instead of raising
  ``sqlite3.OperationalError: database is locked``;
* the journal-mode switch and the ``CREATE TABLE IF NOT EXISTS`` DDL run ONCE
  per process, lazily, loop-gated under an ``asyncio.Lock`` on the async path
  and a ``threading.Lock`` on the stdlib ``sqlite3`` path;
* a non-owning event loop polls the owner's one-time init instead of queueing
  on a lock that belongs to another loop.

This base class owns that skeleton. Each store keeps its own schema by
overriding the ``_*_ddls`` hooks — no table, column or index definition moves
here, so every DDL string stays byte-identical to what it was. A store's schema
is the CURRENT one: there is no additive-migration hook, so an old database is
not converged in place. Two stores are deliberate exceptions that converge
additive columns once per process, because existing rows must survive an
upgrade: the todolist store (``metadata`` / ``notes``) and the side-chat link
store (``client_request_id`` / ``fork_turn_num``).

Per-store process state and configuration (the database path/dir, the busy
timeout and the once-per-process init flags) deliberately stay in the owning
store module. The base reads and writes them through the module namespace
handed in at construction (the store module's ``globals()``), preserving the
module-level contract that tests and other modules use to isolate each store.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import aiosqlite
from loguru import logger


class BaseSQLiteRepository(ABC):
    """Connection + lazy once-per-process schema init for one SQLite store.

    Subclasses supply the DDL through the ``_*_ddls`` hooks and set
    ``wal_label`` for the WAL-contention warning. The process-level keys the
    base reads from the namespace are ``_DB_DIR``, ``_DB_PATH``,
    ``_BUSY_TIMEOUT_MS``, ``_BUSY_TIMEOUT_S``, ``_INIT_WAIT_TIMEOUT_S``,
    ``_initialized``, ``_init_loop``, ``_init_lock``, ``_sync_tables_ready``
    and ``_sync_init_lock``.
    """

    #: Human-readable store name used in the WAL-contention warning.
    wal_label: str = "sqlite store"

    #: Typed declarations of the process-level namespace keys. These give the
    #: formerly untyped ``globals()`` mapping a checked contract (a typo like
    #: ``_BUSY_TIMEOUT_S`` now fails typing instead of raising KeyError at
    #: runtime). Reads go through :meth:`_get`, which ALWAYS prefers the live
    #: ``self._ns`` entry so tests that monkeypatch module attributes after
    #: construction keep working; these class attributes are typed fallbacks
    #: only, never a cached snapshot.
    _DB_DIR: Path = Path(".")
    _DB_PATH: str = ""
    _BUSY_TIMEOUT_MS: int = 30_000
    _BUSY_TIMEOUT_S: float = 30.0
    _INIT_WAIT_TIMEOUT_S: float = 30.0
    _initialized: bool = False
    _init_loop: asyncio.AbstractEventLoop | None = None
    _init_lock: asyncio.Lock | None = None
    _sync_tables_ready: bool = False
    _sync_init_lock: threading.Lock | None = None

    def __init__(self, namespace: MutableMapping[str, Any]) -> None:
        self._ns = namespace

    def _get(self, key: str) -> Any:
        """Read a namespace key, falling back to this class's typed declaration.

        ``self._ns`` wins whenever present so late monkeypatches on the owning
        module's ``globals()`` are observed on every read.
        """
        ns = self._ns
        return ns[key] if key in ns else getattr(type(self), key)

    # -- typed namespace accessors (reads only; writes stay on self._ns) ----

    @property
    def _ns_db_path(self) -> str:
        return cast(str, self._get("_DB_PATH"))

    @property
    def _ns_db_dir(self) -> Path:
        return cast(Path, self._get("_DB_DIR"))

    @property
    def _busy_timeout_ms(self) -> int:
        return cast(int, self._get("_BUSY_TIMEOUT_MS"))

    @property
    def _busy_timeout_s(self) -> float:
        return cast(float, self._get("_BUSY_TIMEOUT_S"))

    @property
    def _init_wait_timeout_s(self) -> float:
        return cast(float, self._get("_INIT_WAIT_TIMEOUT_S"))

    @property
    def _initialized_flag(self) -> bool:
        return cast(bool, self._get("_initialized"))

    @property
    def _init_loop_ref(self) -> asyncio.AbstractEventLoop | None:
        return cast(asyncio.AbstractEventLoop | None, self._get("_init_loop"))

    @property
    def _init_lock_ref(self) -> asyncio.Lock | None:
        return cast(asyncio.Lock | None, self._get("_init_lock"))

    @property
    def _sync_tables_ready_flag(self) -> bool:
        return cast(bool, self._get("_sync_tables_ready"))

    @property
    def _sync_init_lock_ref(self) -> threading.Lock | None:
        return cast(threading.Lock | None, self._get("_sync_init_lock"))

    # -- schema hooks ------------------------------------------------------

    @abstractmethod
    def _table_ddls(self) -> tuple[str, ...]:
        """Return the DDL statements the async one-time init runs (one per table)."""

    def _sync_table_ddls(self) -> tuple[str, ...]:
        """DDL statements the sync one-time init runs; defaults to the async set."""
        return self._table_ddls()

    def _index_ddls(self) -> tuple[str, ...]:
        """Idempotent ``CREATE INDEX IF NOT EXISTS`` statements."""
        return ()

    # -- connection lifecycle ----------------------------------------------

    @asynccontextmanager
    async def connect(self) -> AsyncGenerator[aiosqlite.Connection]:
        """Open a short-lived connection; busy_timeout is always the FIRST statement."""
        db = await aiosqlite.connect(self._ns_db_path)
        try:
            await db.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            yield db
        finally:
            await db.close()

    async def switch_to_wal_if_needed(self, db: aiosqlite.Connection) -> None:
        """Switch the database to WAL mode, unless it is already WAL.

        The journal-mode switch does NOT reliably honor busy_timeout: with an
        active writer it can raise OperationalError("database is locked")
        immediately. Once the file is WAL (the steady state after the first
        init) the pragma is skipped entirely. If a concurrent initializer is
        mid-switch, re-check and tolerate the outcome; init must never fail
        over the journal mode.
        """
        async with db.execute("PRAGMA journal_mode") as cursor:
            row = await cursor.fetchone()
        mode = str(row[0]) if row and row[0] else ""
        if mode.lower() == "wal":
            return
        try:
            await db.execute("PRAGMA journal_mode=WAL")
        except aiosqlite.OperationalError:
            # Another connection may hold the exclusive lock for its own switch.
            async with db.execute("PRAGMA journal_mode") as cursor:
                row = await cursor.fetchone()
            mode = str(row[0]) if row and row[0] else ""
            if mode.lower() != "wal":
                logger.warning(
                    "{} stays in {!r} journal mode (WAL switch contended); proceeding without WAL",
                    self.wal_label,
                    mode,
                )

    def _on_owner_loop_died(self) -> None:
        """Hook: replace any OTHER loop-bound primitive a subclass owns.

        Called by :meth:`ensure_db` after it re-owns an init whose previous
        owner loop died (the base's own ``_init_lock`` is replaced before this
        runs). The default is a no-op; a store with extra asyncio primitives
        (e.g. a writer lock) overrides it.
        """

    # -- one-time schema init (async) --------------------------------------

    async def _init_db(self) -> None:
        """One-time schema setup; safe to run concurrently (busy_timeout + IF NOT EXISTS)."""
        db_dir: Path = self._ns_db_dir
        db_dir.mkdir(parents=True, exist_ok=True)
        async with self.connect() as db:
            await self.switch_to_wal_if_needed(db)
            for ddl in self._table_ddls():
                await db.execute(ddl)
            for ddl in self._index_ddls():
                await db.execute(ddl)
            await db.commit()

    async def ensure_db(self) -> None:
        """Ensure the database directory and required tables exist (once per process).

        Fast-returns once initialized. On first use the calling loop takes
        ownership and runs the schema init under its ``asyncio.Lock``. Callers
        from other event loops never touch that lock (a foreign-thread release
        would wake a queued waiter via a non-threadsafe call_soon that can
        leave their loop asleep forever); they poll for the owner's one-time
        init and only self-init as a last resort, avoiding a rollback-journal
        stampede of concurrent DDL.
        """
        ns = self._ns
        if self._initialized_flag:
            return
        loop = asyncio.get_running_loop()
        init_loop = self._init_loop_ref
        if init_loop is not None and init_loop is not loop and init_loop.is_closed():
            # The owning loop died before its one-time init finished (event-loop
            # teardown can cancel a first-use init mid-statement). It can never
            # complete now: re-own the init on THIS loop instead of pointlessly
            # polling the full ``_INIT_WAIT_TIMEOUT_S``. asyncio primitives are
            # loop-bound once used, so the locks minted on the dead loop are
            # replaced along with it.
            ns["_init_loop"] = None
            ns["_init_lock"] = asyncio.Lock()
            self._on_owner_loop_died()
        init_loop = self._init_loop_ref
        if init_loop is None:
            ns["_init_loop"] = loop
            init_loop = loop
        if init_loop is loop:
            async with ns["_init_lock"]:
                if self._initialized_flag:
                    return
                await self._init_db()
                ns["_initialized"] = True
            return
        # Non-owning loop: wait for the owning loop to finish its one-time init.
        deadline = time.monotonic() + self._init_wait_timeout_s
        while not self._initialized_flag and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        if not self._initialized_flag:
            # Owning loop never finished (died mid-init): initialize ourselves.
            await self._init_db()
            ns["_initialized"] = True

    # -- one-time schema init (sync) ---------------------------------------

    def ensure_tables_sync(self) -> None:
        """One-time table creation for the sync (stdlib sqlite3) paths.

        Thread-locked so concurrent sync callers cannot race on DDL; keeps the
        logged-and-swallowed contract of the sync read path.
        """
        ns = self._ns
        if self._sync_tables_ready_flag:
            return
        with ns["_sync_init_lock"]:
            if self._sync_tables_ready_flag:
                return
            db_dir: Path = self._ns_db_dir
            db_dir.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._ns_db_path), timeout=self._busy_timeout_s)
            try:
                for ddl in self._sync_table_ddls():
                    conn.execute(ddl)
                for ddl in self._index_ddls():
                    conn.execute(ddl)
                conn.commit()
            finally:
                conn.close()
            ns["_sync_tables_ready"] = True


# ── sync connection factory ─────────────────────────────────────────────────
#
# Stores whose call chain is synchronous stdlib ``sqlite3`` (e.g. code_intel)
# cannot use :meth:`BaseSQLiteRepository.connect` (async aiosqlite). They share
# this factory instead of repeating the same connect + PRAGMA sequence.

DEFAULT_SQLITE_TIMEOUT_S = 30.0
DEFAULT_SQLITE_BUSY_TIMEOUT_MS = 30_000


def connect_sync(
    db_path: str | Path,
    *,
    timeout_s: float = DEFAULT_SQLITE_TIMEOUT_S,
    busy_timeout_ms: int = DEFAULT_SQLITE_BUSY_TIMEOUT_MS,
    wal: bool = False,
    mkdir: bool = False,
) -> sqlite3.Connection:
    """Open a sync sqlite3 connection with ``busy_timeout`` as its FIRST statement.

    ``wal=True`` adds ``PRAGMA journal_mode=WAL``; ``mkdir=True`` creates the
    parent directory first. Row factory is ``sqlite3.Row`` in all cases.
    """
    path = Path(db_path)
    if mkdir:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=timeout_s)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
    except Exception:
        conn.close()
        raise
    return conn


# ── transient-lock retry ────────────────────────────────────────────────────
#
# SQLite's busy handler is UNFAIR: it sleeps up to 100 ms between attempts, so
# under a burst of same-loop writers one statement can still return
# SQLITE_BUSY after the 5 s busy_timeout already elapsed. In the GIC run
# (2026-12-06) that dropped three best-effort writes — a run record, a steering
# ``mark_consumed``, an evidence-row insert. A short bounded retry turns those
# bursts into a few extra milliseconds instead of a lost row. Only the
# transient lock is retried; every other error propagates unchanged.

#: Delays between attempts; the length sets the retry count (3 retries here).
LOCK_RETRY_DELAYS_S: tuple[float, ...] = (0.05, 0.15, 0.35)


def is_locked_error(exc: BaseException) -> bool:
    """True for SQLite's transient ``database is locked`` refusal."""
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()


def retry_on_locked_sync[T](
    operation: Callable[[], T],
    *,
    delays: tuple[float, ...] = LOCK_RETRY_DELAYS_S,
) -> T:
    """Run ``operation`` once, retrying ONLY a transient lock with backoff."""
    attempts = len(delays) + 1
    for attempt in range(attempts):
        try:
            return operation()
        except sqlite3.OperationalError as exc:
            if not is_locked_error(exc) or attempt == attempts - 1:
                raise
            delay = delays[attempt]
            logger.debug(
                "SQLite write locked (attempt {}/{}); retrying in {}s",
                attempt + 1,
                attempts,
                delay,
            )
            time.sleep(delay)
    raise AssertionError("unreachable: the final attempt re-raises")


async def retry_on_locked[T](
    operation: Callable[[], Awaitable[T]],
    *,
    delays: tuple[float, ...] = LOCK_RETRY_DELAYS_S,
) -> T:
    """Async twin of :func:`retry_on_locked_sync`."""
    attempts = len(delays) + 1
    for attempt in range(attempts):
        try:
            return await operation()
        except sqlite3.OperationalError as exc:
            if not is_locked_error(exc) or attempt == attempts - 1:
                raise
            delay = delays[attempt]
            logger.debug(
                "SQLite write locked (attempt {}/{}); retrying in {}s",
                attempt + 1,
                attempts,
                delay,
            )
            await asyncio.sleep(delay)
    raise AssertionError("unreachable: the final attempt re-raises")
