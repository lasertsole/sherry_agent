"""Per-session file read licenses — the precondition ``write_file`` needs.

``write_file`` is a blind overwrite: it never reads the target, so it has no
revision to carry into ``atomic_write_text_no_follow``'s CAS and could silently
destroy content this session never saw (two agents, one write each, both
reporting success). ZCode's answer is to refuse a write to a file the session
has not read; the refusal needs a memory of what the session has read, per
file, per revision. This module is that memory:

* :func:`note_read` — a COMPLETE ``read_file``: the session holds the whole
  content, so overwriting that exact revision is licensed;
* :func:`note_overwrite` — this session wrote the whole file (``write_file``
  without ``append``), so it knows the revision it produced: the license is
  created, or moved forward;
* :func:`note_edit` — this session patched or appended in place: its knowledge
  moved by its own delta, so an EXISTING license advances and no license is
  invented for a file the session never read.

:func:`licensed` returns the :class:`FileLicense` whose ``.revision``
``write_file`` cites as ``expected_revision`` (``None`` = no license: the write
must be refused). A license that went stale is refused by the same check that
catches a concurrent writer.

The live registry is an LRU-capped ``OrderedDict`` (4096 entries). Licenses are
also persisted in the shared ``registry.db`` ``read_licenses`` table and
hydrated lazily on the first ``licensed()`` call for a session, so a process
restart no longer forgets CAS protection. Every database operation is
fail-open: an unreadable table degrades to the old in-memory behaviour (a
re-read is required), never to a blocked tool call. Eviction drops protection,
never grants it.

Each license also records the SHA-256 of the bytes that were read and the read
timestamp. ``read_file`` uses the hash to answer a re-read of an unchanged file
with a pointer (a ``touch`` must not hide behind ``mtime:size``), and the
summarization layer uses ``read_at`` to choose which files to restore after a
compaction (ZCode's ``ReadFileState`` fields).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from config.path import resolve_registry_db_path

__all__ = [
    "FileLicense",
    "forget_all",
    "forget_license",
    "forget_session",
    "licensed",
    "note_edit",
    "note_overwrite",
    "note_read",
    "purge_read_licenses",
    "purge_stale_read_licenses",
    "recent_read_licenses",
]


@dataclass(frozen=True)
class FileLicense:
    """What a session knows about one file: the revision it saw and its codec.

    The encoding is carried along so a write lands in the file's OWN codec —
    a UTF-16 config keeps its BOM and byte order instead of silently turning
    into UTF-8 — and a write with no license (a new file) is UTF-8.

    ``source`` records HOW the knowledge arrived: ``"read"`` (a complete
    ``read_file``) or ``"overwrite"`` (this session wrote the whole file). Both
    license a later write, but only a READ means the file's content is sitting
    in the conversation — which is what ``read_file``'s re-read stub keys on
    (a file the session merely wrote is still returned on request).

    ``content_sha256`` hashes the bytes of the complete read (empty when the
    license came from a write or from an in-place edit, whose content the
    session does not hold in full). ``read_at`` orders the recent-file restore
    after a compaction. Both survive the SQLite mirror.
    """

    revision: str
    encoding: str = "utf-8"
    source: str = "read"
    content_sha256: str = ""
    read_at: float = 0.0


#: Upper bound on remembered licenses (one per session and resolved path). A
#: forgotten license only costs a re-read, so the cap can stay small; the LRU
#: order is what decides which one goes.
_MAX_LICENSES = 4096

#: ``{(session_id, resolved path): FileLicense}`` in LRU order (oldest first).
_LICENSES: OrderedDict[tuple[str, str], FileLicense] = OrderedDict()
_LOCK = threading.Lock()

#: Persisted licenses older than this are swept at boot. A 30-day-old
#: ``mtime:size`` token is expired by definition, so deleting it only forces a
#: safe re-read; it cannot revoke a still-meaningful CAS check.
_LICENSE_TTL_DAYS = 30

#: Shared registry DB (same file as EvidenceLedger, different table). Tests
#: monkeypatch this module-level value to redirect into ``tmp_path``.
_LICENSE_DB_PATH: str = str(resolve_registry_db_path())

_LICENSE_SCHEMA = """CREATE TABLE IF NOT EXISTS read_licenses (
    session_id     TEXT NOT NULL,
    path           TEXT NOT NULL,
    revision       TEXT NOT NULL,
    encoding       TEXT NOT NULL DEFAULT 'utf-8',
    source         TEXT NOT NULL DEFAULT 'read',
    content_sha256 TEXT NOT NULL DEFAULT '',
    read_at        REAL NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now') * 1000),
    PRIMARY KEY (session_id, path)
) WITHOUT ROWID;"""

#: Columns added after the table was first shipped. Existing registry.db files
#: keep their licenses (and their CAS protection): ALTER them in place instead
#: of dropping/recreating the table.
_LICENSE_ADDED_COLUMNS = (
    ("content_sha256", "TEXT NOT NULL DEFAULT ''"),
    ("read_at", "REAL NOT NULL DEFAULT 0"),
)


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """Add post-1.0 license columns to an older ``read_licenses`` table."""
    present = {str(row["name"]) for row in conn.execute("PRAGMA table_info(read_licenses)")}
    for name, ddl in _LICENSE_ADDED_COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE read_licenses ADD COLUMN {name} {ddl}")
    conn.commit()


_init_lock = threading.Lock()
_initialized_paths: set[str] = set()

#: Sessions already hydrated from SQLite in this process. A forget/purge drops
#: the marker so a re-created session starts from the DB's current state.
_HYDRATED_SESSIONS: set[str] = set()
_HYDRATION_LOCK = threading.Lock()


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    """Short-lived connection to the shared registry DB (fail-open at callers).

    WAL + busy_timeout + once-per-path schema init mirror EvidenceLedger. The
    path is read from ``_LICENSE_DB_PATH`` on every call so tests can redirect
    it, and a deleted DB file re-arms schema init for the new file.
    """
    db = Path(_LICENSE_DB_PATH)
    db.parent.mkdir(parents=True, exist_ok=True)
    key = str(db.resolve())
    if not db.exists():
        _initialized_paths.discard(key)

    conn = sqlite3.connect(str(db), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if key not in _initialized_paths:
            with _init_lock:
                if key not in _initialized_paths:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_LICENSE_SCHEMA)
                    _ensure_columns(conn)
                    _initialized_paths.add(key)
        yield conn
    finally:
        conn.close()


def _persist_upsert(
    session_id: str,
    path_str: str,
    revision: str,
    encoding: str,
    source: str,
    content_sha256: str = "",
    read_at: float = 0.0,
) -> None:
    """Upsert one license into the shared SQLite table (fail-open)."""
    try:
        with _db() as conn:
            conn.execute(
                "INSERT INTO read_licenses "
                "(session_id, path, revision, encoding, source, content_sha256, read_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (session_id, path) DO UPDATE SET "
                "revision=excluded.revision, encoding=excluded.encoding, "
                "source=excluded.source, content_sha256=excluded.content_sha256, "
                "read_at=excluded.read_at, updated_at=excluded.updated_at",
                (
                    session_id,
                    path_str,
                    revision,
                    encoding,
                    source,
                    content_sha256,
                    read_at,
                    int(time.time() * 1000),
                ),
            )
            conn.commit()
    except Exception:  # noqa: BLE001 - persistence must never block a tool call
        logger.debug("read_state: license persist failed for {} {}", session_id, path_str)


def _persist_delete(session_id: str, path_str: str) -> None:
    """Delete one persisted license (fail-open)."""
    try:
        with _db() as conn:
            conn.execute(
                "DELETE FROM read_licenses WHERE session_id=? AND path=?",
                (session_id, path_str),
            )
            conn.commit()
    except Exception:  # noqa: BLE001
        logger.debug("read_state: license delete failed for {} {}", session_id, path_str)


def _persist_delete_session(session_id: str) -> None:
    """Delete every persisted license for a session (fail-open)."""
    try:
        with _db() as conn:
            conn.execute("DELETE FROM read_licenses WHERE session_id=?", (session_id,))
            conn.commit()
    except Exception:  # noqa: BLE001
        logger.debug("read_state: session license delete failed for {}", session_id)


def _key(session_id: str, path: Path) -> tuple[str, str]:
    return (session_id, str(path))


def _store(
    session_id: str,
    path: Path,
    revision: str,
    encoding: str,
    source: str,
    content_sha256: str = "",
    read_at: float = 0.0,
) -> None:
    key = _key(session_id, path)
    evicted: list[tuple[str, str]] = []
    with _LOCK:
        _LICENSES[key] = FileLicense(
            revision=revision,
            encoding=encoding,
            source=source,
            content_sha256=content_sha256,
            read_at=read_at,
        )
        _LICENSES.move_to_end(key)
        while len(_LICENSES) > _MAX_LICENSES:
            evicted.append(_LICENSES.popitem(last=False)[0])
    # SQLite owns its own concurrency control; never hold _LOCK during I/O.
    _persist_upsert(session_id, str(path), revision, encoding, source, content_sha256, read_at)
    # An evicted license must stay evicted. Without deleting its row, the next
    # licensed() call would hydrate it straight back and quietly defeat the
    # LRU cap (and keep protecting a file whose read context was dropped).
    for evicted_session, evicted_path in evicted:
        _persist_delete(evicted_session, evicted_path)


def note_read(
    session_id: str,
    path: Path,
    revision: str,
    encoding: str = "utf-8",
    *,
    content_sha256: str = "",
    read_at: float = 0.0,
) -> None:
    """Record that *session_id* has read the whole of *path* at *revision*.

    ``content_sha256`` is the hash of the bytes actually read; it lets
    ``read_file`` recognise a touched-but-unchanged file. ``read_at`` orders
    the post-compaction recent-file restore (Layer 3).
    """
    _store(session_id, path, revision, encoding, "read", content_sha256, read_at)


def note_overwrite(session_id: str, path: Path, revision: str, encoding: str = "utf-8") -> None:
    """Record a whole-file write by *session_id*: it knows the new *revision*."""
    _store(session_id, path, revision, encoding, "overwrite")


def note_edit(session_id: str, path: Path, revision: str) -> None:
    """Advance an existing license after an in-place edit (append / patch).

    A session that never read the file keeps no license — its own delta must
    not invent one, or the next overwrite would be licensed off content the
    session never saw. The recorded encoding is kept: an edit does not change
    a file's codec.
    """
    key = _key(session_id, path)
    encoding: str | None = None
    source: str | None = None
    read_at = 0.0
    with _LOCK:
        existing = _LICENSES.get(key)
        if existing is not None:
            # The session patched the file itself: its old hash describes
            # content that no longer exists, so drop it and require a fresh
            # full read before any unchanged-stub answer is possible.
            _LICENSES[key] = FileLicense(
                revision=revision,
                encoding=existing.encoding,
                source=existing.source,
                content_sha256="",
                read_at=existing.read_at,
            )
            _LICENSES.move_to_end(key)
            encoding, source, read_at = existing.encoding, existing.source, existing.read_at
    if encoding is not None and source is not None:
        _persist_upsert(session_id, str(path), revision, encoding, source, "", read_at)


def _ensure_hydrated(session_id: str) -> None:
    """Lazy-load a session's persisted licenses into ``_LICENSES`` (once)."""
    with _HYDRATION_LOCK:
        if session_id in _HYDRATED_SESSIONS:
            return
        _HYDRATED_SESSIONS.add(session_id)
        try:
            with _db() as conn:
                rows = conn.execute(
                    "SELECT path, revision, encoding, source, content_sha256, read_at "
                    "FROM read_licenses WHERE session_id=?",
                    (session_id,),
                ).fetchall()
            with _LOCK:
                for row in rows:
                    key = (session_id, row["path"])
                    # Do not overwrite a fresher in-memory entry written by
                    # note_read between SELECT and this fill.
                    if key not in _LICENSES:
                        _LICENSES[key] = FileLicense(
                            revision=row["revision"],
                            encoding=row["encoding"],
                            source=row["source"],
                            content_sha256=row["content_sha256"] or "",
                            read_at=float(row["read_at"] or 0),
                        )
        except Exception:  # noqa: BLE001 - fail open to the in-memory registry
            logger.debug("read_state: license hydrate failed for {}", session_id)


def licensed(session_id: str, path: Path) -> FileLicense | None:
    """The license *session_id* holds for *path*, or ``None``."""
    _ensure_hydrated(session_id)
    key = _key(session_id, path)
    with _LOCK:
        entry = _LICENSES.get(key)
        if entry is not None:
            _LICENSES.move_to_end(key)
    return entry


def recent_read_licenses(
    session_ids: Collection[str],
    *,
    sources: Collection[str] | None = None,
) -> list[tuple[str, FileLicense]]:
    """Licenses for *session_ids* ordered by ``read_at`` descending (Layer 3).

    Used by the post-compaction file restore to pick the files the session most
    recently read/wrote. Every id is hydrated from SQLite first so a license
    written by an earlier process is not invisible here, and the snapshot is
    taken under ``_LOCK`` so a concurrent ``note_read`` cannot corrupt it.

    ``sources`` filters by :attr:`FileLicense.source` (``read`` / ``overwrite``);
    ``None`` keeps every source. Fail-open by construction: an unreadable DB
    degrades to the in-memory registry.
    """
    for sid in session_ids:
        _ensure_hydrated(sid)
    with _LOCK:
        entries = [
            (path, license_entry)
            for (sid, path), license_entry in _LICENSES.items()
            if sid in session_ids and (sources is None or license_entry.source in sources)
        ]
    entries.sort(key=lambda item: item[1].read_at, reverse=True)
    return entries


def forget_session(session_id: str) -> None:
    """Drop every license of one session (session teardown, tests)."""
    with _LOCK:
        for key in [k for k in _LICENSES if k[0] == session_id]:
            del _LICENSES[key]
    with _HYDRATION_LOCK:
        _HYDRATED_SESSIONS.discard(session_id)
    _persist_delete_session(session_id)


def forget_license(session_id: str, path: Path) -> None:
    """Drop ONE file's license for a session (the file left the context window).

    Called when the ``read_file`` result that granted the license is compressed
    away by the summarization middleware: the model no longer holds the file
    content, so an overwrite off a stale memory would be a silent data loss.
    The next ``write_file`` then answers ``UnreadFileError`` and a re-read
    re-establishes the license.
    """
    key = _key(session_id, path)
    with _LOCK:
        _LICENSES.pop(key, None)
    _persist_delete(session_id, str(path))


def forget_all() -> None:
    """Drop every in-memory license (tests; ``_LICENSES`` restart simulation).

    The persisted table is intentionally kept: a real process restart does not
    delete ``registry.db``, and tests redirect ``_LICENSE_DB_PATH`` to a
    per-test file. Clearing ``_HYDRATED_SESSIONS`` lets the next ``licensed()``
    call re-read the table, which is the behaviour being pinned.
    """
    with _LOCK:
        _LICENSES.clear()
    with _HYDRATION_LOCK:
        _HYDRATED_SESSIONS.clear()


def purge_read_licenses(session_id: str) -> int:
    """Delete all persisted read licenses for one session (best-effort).

    Called from ``purge_session_data`` alongside ``EvidenceLedger.purge_session``.
    Returns the number of deleted rows, or 0 on failure. The in-memory side is
    cleared too, even when the DB DELETE fails.
    """
    removed = 0
    try:
        with _db() as conn:
            cursor = conn.execute("DELETE FROM read_licenses WHERE session_id=?", (session_id,))
            conn.commit()
            removed = cursor.rowcount
    except Exception:  # noqa: BLE001
        logger.debug("read_state: purge_read_licenses failed for {}", session_id)
    with _LOCK:
        for key in [k for k in _LICENSES if k[0] == session_id]:
            del _LICENSES[key]
    with _HYDRATION_LOCK:
        _HYDRATED_SESSIONS.discard(session_id)
    return removed


def purge_stale_read_licenses(ttl_days: int = _LICENSE_TTL_DAYS) -> int:
    """Boot sweep: delete licenses not touched in ``ttl_days`` days.

    A stale license's ``mtime:size`` token is expired anyway, so keeping the
    row serves no CAS purpose. Fail-open: a locked DB never blocks startup.
    """
    cutoff_ms = int((time.time() - max(ttl_days, 0) * 86400) * 1000)
    try:
        with _db() as conn:
            cursor = conn.execute("DELETE FROM read_licenses WHERE updated_at < ?", (cutoff_ms,))
            conn.commit()
            return cursor.rowcount
    except Exception:  # noqa: BLE001
        logger.debug("read_state: stale license purge failed")
        return 0
