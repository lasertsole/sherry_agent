"""Session purge removes only the purged session's private plan notes."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent.tools.plan_notes.path import plan_notes_dir
from agent.tools.plan_notes.tool import _write

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated_evidence_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from agent.tools.pub_base import read_state
    from agent.tools.pub_base.evidence_ledger import EvidenceLedger
    from server.DAO import side_chat_store

    monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(tmp_path / "evidence.db"))
    monkeypatch.setattr(read_state, "_LICENSE_DB_PATH", str(tmp_path / "read-licenses.db"))
    read_state.forget_all()
    monkeypatch.setattr(side_chat_store, "_DB_DIR", tmp_path)
    monkeypatch.setattr(side_chat_store, "_DB_PATH", tmp_path / "side_chats.db")
    monkeypatch.setattr(side_chat_store, "_sync_tables_ready", False)
    monkeypatch.setattr(side_chat_store, "_schema_ready", False)


def _isolate_store(monkeypatch: pytest.MonkeyPatch, module, db_name: str, tmp_path: Path) -> None:
    monkeypatch.setattr(module, "_DB_DIR", tmp_path)
    monkeypatch.setattr(module, "_DB_PATH", tmp_path / db_name)
    monkeypatch.setattr(module, "_initialized", False)
    monkeypatch.setattr(module, "_init_loop", None)
    monkeypatch.setattr(module, "_init_lock", asyncio.Lock())
    monkeypatch.setattr(module, "_sync_tables_ready", False)


@pytest.mark.asyncio
async def test_purge_session_data_deletes_plan_notes_for_target_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.subagent.registry import pending_injections as pending_store
    from agent.tools.taskflow.registry import store_sqlite as flow_store
    from agent.tools.todolist.registry import store_sqlite as todo_store
    from server.service.session import cleanup as dao

    async def _noop(_session_id: str) -> None:
        return None

    monkeypatch.setattr("context_engine.delete_messages_by_session", lambda **_k: 0)
    monkeypatch.setattr(dao, "delete_thread_history", _noop)
    monkeypatch.setattr(dao, "clear_all_register_sessions", lambda *a, **k: None)
    monkeypatch.setattr(dao, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(pending_store, "_DB_DIR", tmp_path)
    monkeypatch.setattr(pending_store, "_DB_PATH", tmp_path / "pending_injections.db")
    _isolate_store(monkeypatch, todo_store, "todos.db", tmp_path)
    _isolate_store(monkeypatch, flow_store, "taskflow_registry.db", tmp_path)
    monkeypatch.setattr(
        "server.service.browser_manager.get_browser_manager",
        lambda: type(
            "BM",
            (),
            {"close_session": staticmethod(lambda _sid: {"closed": 0})},
        )(),
    )
    monkeypatch.setattr(
        "agent.tools.terminal.bg_registry.background_registry.kill_session_tasks",
        lambda _sid: 0,
    )
    monkeypatch.setattr("config.path.APP_HOME", tmp_path / "app-home", raising=False)

    _write("sess-notes", "findings.md", "private")
    _write("other-notes", "findings.md", "keep")

    await dao.purge_session_data("sess-notes")

    assert not plan_notes_dir("sess-notes").exists()
    assert (plan_notes_dir("other-notes") / "findings.md").read_text(encoding="utf-8") == "keep"
