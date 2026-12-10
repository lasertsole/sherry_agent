"""Persistence contract for the read-before-write license registry.

The live registry is still an LRU-capped in-memory map, but licenses now live
in the shared ``registry.db`` ``read_licenses`` table too. A process restart
hydrates them lazily on the first ``licensed()`` call, so CAS protection
survives a restart; every DB failure degrades to the old in-memory behaviour.
"""

from __future__ import annotations
from tests.agent.tools._helpers import not_none

import sqlite3
import time
from pathlib import Path

import pytest

from agent.tools.pub_base import read_state

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

SESSION = "s-read-state-persist"
OTHER_SESSION = "s-read-state-persist-other"


@pytest.fixture(autouse=True)
def _isolated_license_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect persistence into a per-test SQLite file and clear RAM state."""
    monkeypatch.setattr(read_state, "_LICENSE_DB_PATH", str(tmp_path / "licenses.db"))
    read_state.forget_all()
    yield
    read_state.forget_all()


def _rows(session_id: str = SESSION) -> list[sqlite3.Row]:
    with read_state._db() as conn:
        return conn.execute(
            "SELECT * FROM read_licenses WHERE session_id=? ORDER BY path", (session_id,)
        ).fetchall()


def test_note_read_persists_one_license_row(tmp_path: Path):
    path = tmp_path / "a.py"

    read_state.note_read(SESSION, path, "mtime:1:size:10")

    rows = _rows()
    assert len(rows) == 1
    assert rows[0]["path"] == str(path)
    assert rows[0]["revision"] == "mtime:1:size:10"
    assert rows[0]["encoding"] == "utf-8"
    assert rows[0]["source"] == "read"
    assert rows[0]["content_sha256"] == ""
    assert rows[0]["read_at"] == 0
    assert rows[0]["updated_at"] > 0


def test_note_read_upserts_the_latest_revision(tmp_path: Path):
    path = tmp_path / "a.py"

    read_state.note_read(SESSION, path, "mtime:1:size:10")
    read_state.note_read(SESSION, path, "mtime:2:size:10")

    rows = _rows()
    assert len(rows) == 1
    assert rows[0]["revision"] == "mtime:2:size:10"


def test_hash_and_read_time_survive_an_ram_restart(tmp_path: Path):
    path = tmp_path / "a.py"

    read_state.note_read(SESSION, path, "mtime:1:size:10", content_sha256="abc123", read_at=1234.5)

    rows = _rows()
    assert rows[0]["content_sha256"] == "abc123"
    assert rows[0]["read_at"] == 1234.5
    read_state.forget_all()
    restored = not_none(read_state.licensed(SESSION, path))
    assert restored.content_sha256 == "abc123"
    assert restored.read_at == 1234.5


def test_a_legacy_license_table_is_migrated_without_losing_rows(tmp_path: Path):
    db = tmp_path / "licenses.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            "CREATE TABLE read_licenses ("
            "session_id TEXT NOT NULL, path TEXT NOT NULL, revision TEXT NOT NULL, "
            "encoding TEXT NOT NULL DEFAULT 'utf-8', source TEXT NOT NULL DEFAULT 'read', "
            "updated_at INTEGER NOT NULL, PRIMARY KEY (session_id, path)) WITHOUT ROWID"
        )
        conn.execute(
            "INSERT INTO read_licenses "
            "(session_id, path, revision, encoding, source, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (SESSION, "/legacy/a.py", "mtime:1:size:1", "utf-8", "read", 1),
        )
    read_state._initialized_paths.discard(str(db.resolve()))

    legacy = not_none(read_state.licensed(SESSION, Path("/legacy/a.py")))
    assert legacy.revision == "mtime:1:size:1"
    assert legacy.content_sha256 == ""

    with read_state._db() as conn:
        cols = {str(row["name"]) for row in conn.execute("PRAGMA table_info(read_licenses)")}
    assert {"content_sha256", "read_at"} <= cols

    read_state.note_read(
        SESSION, Path("/legacy/a.py"), "mtime:2:size:1", content_sha256="deadbeef", read_at=99.0
    )
    read_state.forget_all()
    assert not_none(read_state.licensed(SESSION, Path("/legacy/a.py"))).content_sha256 == "deadbeef"


def test_note_overwrite_records_overwrite_source(tmp_path: Path):
    path = tmp_path / "a.py"

    read_state.note_overwrite(SESSION, path, "mtime:3:size:12", encoding="utf-16")

    rows = _rows()
    assert rows[0]["source"] == "overwrite"
    assert rows[0]["encoding"] == "utf-16"


def test_note_edit_advances_only_an_existing_license(tmp_path: Path):
    licensed_path = tmp_path / "known.py"
    unlicensed_path = tmp_path / "unknown.py"
    read_state.note_read(SESSION, licensed_path, "mtime:1:size:1", encoding="utf-16")

    read_state.note_edit(SESSION, licensed_path, "mtime:2:size:2")
    read_state.note_edit(SESSION, unlicensed_path, "mtime:9:size:9")

    by_path = {row["path"]: row for row in _rows()}
    assert set(by_path) == {str(licensed_path)}
    assert by_path[str(licensed_path)]["revision"] == "mtime:2:size:2"
    assert by_path[str(licensed_path)]["encoding"] == "utf-16"
    assert by_path[str(licensed_path)]["source"] == "read"


def test_forget_license_clears_memory_and_row(tmp_path: Path):
    path = tmp_path / "a.py"
    read_state.note_read(SESSION, path, "mtime:1:size:1")
    assert read_state.licensed(SESSION, path) is not None

    read_state.forget_license(SESSION, path)

    assert read_state.licensed(SESSION, path) is None
    assert _rows() == []


def test_forget_session_clears_all_rows_and_hydration_marker(tmp_path: Path):
    first, second = tmp_path / "a.py", tmp_path / "b.py"
    read_state.note_read(SESSION, first, "mtime:1:size:1")
    read_state.note_read(SESSION, second, "mtime:2:size:2")
    read_state.note_read(OTHER_SESSION, first, "mtime:3:size:3")
    assert read_state.licensed(SESSION, first) is not None
    assert SESSION in read_state._HYDRATED_SESSIONS

    read_state.forget_session(SESSION)

    assert SESSION not in read_state._HYDRATED_SESSIONS
    assert read_state.licensed(SESSION, first) is None
    assert read_state.licensed(SESSION, second) is None
    assert len(_rows(SESSION)) == 0
    assert len(_rows(OTHER_SESSION)) == 1


def test_restart_hydrates_licenses_from_sqlite(tmp_path: Path):
    path = tmp_path / "a.py"
    read_state.note_read(SESSION, path, "mtime:7:size:42", encoding="utf-16")
    read_state.note_overwrite(OTHER_SESSION, path, "mtime:8:size:43")

    # ``forget_all`` + a fresh hydration lock state is the in-memory equivalent
    # of a process restart: registry.db is untouched.
    read_state.forget_all()

    restored = read_state.licensed(SESSION, path)
    assert restored == read_state.FileLicense(
        revision="mtime:7:size:42", encoding="utf-16", source="read"
    )
    assert not_none(read_state.licensed(OTHER_SESSION, path)).source == "overwrite"


def test_hydration_does_not_overwrite_a_fresher_memory_entry(tmp_path: Path):
    path = tmp_path / "a.py"
    read_state.note_read(SESSION, path, "mtime:new:size:2")

    # Simulate a stale SELECT landing after the newer note_read.
    with read_state._db() as conn:
        conn.execute(
            "UPDATE read_licenses SET revision=? WHERE session_id=? AND path=?",
            ("mtime:old:size:1", SESSION, str(path)),
        )
        conn.commit()
    read_state._ensure_hydrated(SESSION)

    assert not_none(read_state.licensed(SESSION, path)).revision == "mtime:new:size:2"


def test_missing_db_is_created_and_licensed_returns_none(tmp_path: Path):
    db = tmp_path / "does-not-exist.db"
    monkeypatch_db = read_state._LICENSE_DB_PATH
    assert monkeypatch_db.endswith("licenses.db")

    read_state._LICENSE_DB_PATH = str(db)
    try:
        assert read_state.licensed(SESSION, tmp_path / "a.py") is None
        with read_state._db() as conn:
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='read_licenses'"
            ).fetchall()
        assert tables == [("read_licenses",)] or [row["name"] for row in tables] == [
            "read_licenses"
        ]
    finally:
        read_state._LICENSE_DB_PATH = monkeypatch_db


def test_db_failure_is_fail_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "a.py"

    def _boom():
        raise OSError("database unavailable")

    monkeypatch.setattr(read_state, "_db", _boom)

    read_state.note_read(SESSION, path, "mtime:1:size:1")

    # The in-memory registry still works; no exception escaped the persistence
    # failure, and the next hydration attempt will simply fail-open again.
    assert not_none(read_state.licensed(SESSION, path)).revision == "mtime:1:size:1"


def test_purge_read_licenses_deletes_rows_and_returns_count(tmp_path: Path):
    first, second = tmp_path / "a.py", tmp_path / "b.py"
    read_state.note_read(SESSION, first, "mtime:1:size:1")
    read_state.note_read(SESSION, second, "mtime:2:size:2")
    read_state.note_read(OTHER_SESSION, first, "mtime:3:size:3")

    removed = read_state.purge_read_licenses(SESSION)

    assert removed == 2
    assert _rows(SESSION) == []
    assert read_state.licensed(SESSION, first) is None
    assert len(_rows(OTHER_SESSION)) == 1


def test_purge_stale_read_licenses_only_deletes_old_rows(tmp_path: Path):
    now_ms = int(time.time() * 1000)
    old_ms = now_ms - 31 * 86400 * 1000
    old_path, fresh_path = tmp_path / "old.py", tmp_path / "fresh.py"
    with read_state._db() as conn:
        conn.executemany(
            "INSERT INTO read_licenses "
            "(session_id, path, revision, encoding, source, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (SESSION, str(old_path), "mtime:1:size:1", "utf-8", "read", old_ms),
                (SESSION, str(fresh_path), "mtime:2:size:2", "utf-8", "read", now_ms),
            ],
        )
        conn.commit()

    removed = read_state.purge_stale_read_licenses(ttl_days=30)

    assert removed == 1
    remaining = {row["path"] for row in _rows()}
    assert remaining == {str(fresh_path)}


def test_lru_eviction_deletes_the_persisted_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(read_state, "_MAX_LICENSES", 1)
    first, second = tmp_path / "a.py", tmp_path / "b.py"
    read_state.note_read(SESSION, first, "mtime:1:size:1")
    read_state.note_read(SESSION, second, "mtime:2:size:2")

    assert read_state.licensed(SESSION, first) is None
    assert [row["path"] for row in _rows()] == [str(second)]


def test_forget_all_clears_memory_and_hydration_markers(tmp_path: Path):
    path = tmp_path / "a.py"
    read_state.note_read(SESSION, path, "mtime:1:size:1")
    assert read_state.licensed(SESSION, path) is not None
    assert SESSION in read_state._HYDRATED_SESSIONS

    read_state.forget_all()

    assert read_state._LICENSES == {}
    assert read_state._HYDRATED_SESSIONS == set()


def test_recent_read_licenses_orders_by_read_at_desc(tmp_path: Path):
    old, new = tmp_path / "old.py", tmp_path / "new.py"
    read_state.note_read(SESSION, old, "rev", read_at=10.0)
    read_state.note_read(SESSION, new, "rev", read_at=20.0)

    result = read_state.recent_read_licenses({SESSION})

    assert [path for path, _ in result] == [str(new), str(old)]


def test_recent_read_licenses_filters_sources(tmp_path: Path):
    read_file, written = tmp_path / "read.py", tmp_path / "written.py"
    read_state.note_read(SESSION, read_file, "rev", read_at=5.0)
    read_state.note_overwrite(SESSION, written, "rev")

    all_paths = {path for path, _ in read_state.recent_read_licenses({SESSION})}
    read_only = {path for path, _ in read_state.recent_read_licenses({SESSION}, sources={"read"})}

    assert all_paths == {str(read_file), str(written)}
    assert read_only == {str(read_file)}


def test_recent_read_licenses_hydrates_from_sqlite(tmp_path: Path):
    path = tmp_path / "persisted.py"
    with read_state._db() as conn:
        conn.execute(
            "INSERT INTO read_licenses "
            "(session_id, path, revision, encoding, source, content_sha256, read_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (SESSION, str(path), "rev", "utf-8", "read", "abc", 42.0),
        )
        conn.commit()
    read_state.forget_all()

    result = read_state.recent_read_licenses({SESSION})

    assert result == [(str(path), read_state.FileLicense("rev", "utf-8", "read", "abc", 42.0))]


def test_recent_read_licenses_scopes_multiple_sessions(tmp_path: Path):
    mine, other = tmp_path / "mine.py", tmp_path / "other.py"
    read_state.note_read(SESSION, mine, "rev", read_at=3.0)
    read_state.note_read(OTHER_SESSION, other, "rev", read_at=99.0)

    result = read_state.recent_read_licenses({SESSION})

    assert [path for path, _ in result] == [str(mine)]
