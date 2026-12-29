"""Store-level recovery: corrupt DBs are quarantined, ENOSPC keeps old bytes."""

from __future__ import annotations

import errno
import sqlite3
from pathlib import Path

import pytest

pytestmark = [pytest.mark.recovery, pytest.mark.module, pytest.mark.timeout(120)]


@pytest.mark.asyncio
@pytest.mark.combination(
    "db_state.corrupt",
    kind="db_state",
    layer="backend",
    expected="a corrupt checkpoint DB is quarantined and recreated",
)
async def test_a_corrupt_checkpoint_db_is_quarantined_and_recreated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery_recorder
) -> None:
    import agent.checkpointer.async_sqlite_checkpointer as checkpoint_mod

    monkeypatch.setattr(checkpoint_mod, "SRC_DIR", tmp_path)
    checkpoints = tmp_path / "checkpoints"
    checkpoints.mkdir()
    (checkpoints / "sqlite.db").write_bytes(b"this is not a sqlite database")

    saver = await checkpoint_mod.build_async_sqlite_checkpointer()
    try:
        names = [path.name for path in checkpoints.iterdir()]
        assert any(name.startswith("sqlite.db.corrupt-") for name in names), names
        assert (checkpoints / "sqlite.db").is_file()
        probe = sqlite3.connect(checkpoints / "sqlite.db")
        try:
            assert probe.execute("SELECT 1").fetchone()[0] == 1
        finally:
            probe.close()
    finally:
        await saver.aclose()

    recovery_recorder.cover(
        "backend.db.corrupt_checkpoint_quarantine",
        layer="backend",
        fault="truncated/corrupt checkpoints/sqlite.db",
        expected="quarantine the bytes and recreate a working checkpointer",
    )


def test_a_corrupt_mes_memory_db_is_quarantined_and_recreated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery_recorder
) -> None:
    import context_engine.store.db as store_db

    db_path = tmp_path / "mes_memory.db"
    db_path.write_bytes(b"this is not a sqlite database")
    monkeypatch.setattr(store_db, "_db_path", db_path)
    monkeypatch.setattr(store_db, "_db", None)

    connection = store_db.get_db()
    try:
        assert connection.execute("SELECT 1").fetchone()[0] == 1
        assert any(path.name.startswith("mes_memory.db.corrupt-") for path in tmp_path.iterdir())
    finally:
        connection.close()

    recovery_recorder.cover(
        "backend.db.corrupt_mes_memory_quarantine",
        layer="backend",
        fault="truncated/corrupt mes_memory.db",
        expected="quarantine the bytes and rebuild the schema",
    )


def test_enospc_atomic_write_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery_recorder
) -> None:
    import pub.atomic_write as atomic_write

    target = tmp_path / "state.json"
    target.write_text("old", encoding="utf-8")

    def _enospc(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(atomic_write.os, "fsync", _enospc)

    with pytest.raises(OSError):
        atomic_write.atomic_write_text(target, "new")

    assert target.read_text(encoding="utf-8") == "old"
    assert not list(tmp_path.glob(".*.tmp")), "the temp file must be removed"
    recovery_recorder.cover(
        "backend.disk.enospc_atomic_write",
        layer="backend",
        fault="ENOSPC while fsyncing the atomic temp file",
        expected="raise and keep the target bytes + no temp file",
    )


@pytest.mark.asyncio
async def test_a_corrupt_ldw_journal_degrades_to_the_memory_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery_recorder
) -> None:
    import agent.tools.ldw.replay as replay
    from config.features import LDW

    class _BrokenStore:
        @staticmethod
        async def open(_path: Path) -> object:
            raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setitem(LDW, "auto_degrade_enabled", False)
    monkeypatch.setattr(replay, "resolve_journal_path", lambda _configured: tmp_path / "junk.db")
    monkeypatch.setattr(replay, "SqliteWorkflowStore", _BrokenStore)
    monkeypatch.setattr(replay, "build_orchestrate", lambda _meta, _variant: object())
    monkeypatch.setattr(replay, "register_roster", lambda *_args, **_kwargs: object())

    async def _run_workflow(_orchestrate, *, roster=None, journal=None):
        del roster, journal
        return {}

    monkeypatch.setattr(replay, "run_workflow", _run_workflow)

    outcome = await replay._run_ldw(
        "plan", {"steps": [{"step_id": "s1", "task": "t"}]}, "session", ""
    )

    assert outcome["status"] == "partial", outcome
    assert outcome["failed_steps"] == ["s1"]
    recovery_recorder.cover(
        "backend.ldw.corrupt_journal_fallback",
        layer="backend",
        fault="corrupt LDW journal DB",
        expected="fall back to the in-memory journal and degrade, never raise",
    )


def test_boot_recovery_skips_an_unreadable_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery_recorder
) -> None:
    import config.path as config_path

    monkeypatch.setattr(config_path, "SESSIONS_DIR", tmp_path)
    (tmp_path / "session-a").mkdir()
    monkeypatch.setattr(
        "server.service.session.dir_sweep._checkpoints_has_session",
        lambda _sid: (_ for _ in ()).throw(sqlite3.OperationalError("unable to open")),
    )

    from server.service.interrupt import boot_recovery

    assert boot_recovery.candidate_session_ids() == []
    recovery_recorder.cover(
        "backend.checkpoint.unreadable_boot_skip",
        layer="backend",
        fault="checkpoint probe cannot open the database",
        expected="boot recovery skips the session instead of crashing",
    )
