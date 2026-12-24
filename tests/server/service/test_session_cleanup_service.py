"""Clear-session tests for the planning stores.

``server.service.session.cleanup.purge_session`` purges "every trace of a
session": the
message store, the checkpointer, the session folder, the session's todo /
task-flow rows (since session isolation) and the session's private
plan-knowledge directories (since plan identity). Other sessions' rows and
shared plan knowledge must survive untouched.
"""

import asyncio
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated_evidence_ledger(tmp_path, monkeypatch):
    """Never let a purge test open the real repo evidence ledger."""
    from agent.tools.pub_base import read_state
    from agent.tools.pub_base.evidence_ledger import EvidenceLedger
    from server.DAO import side_chat_store

    monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(tmp_path / "evidence.db"))
    monkeypatch.setattr(read_state, "_LICENSE_DB_PATH", str(tmp_path / "read-licenses.db"))
    read_state.forget_all()
    # purge_session_data also drops a purged session's own side-chat link.
    monkeypatch.setattr(side_chat_store, "_DB_DIR", tmp_path)
    monkeypatch.setattr(side_chat_store, "_DB_PATH", tmp_path / "side_chats.db")
    # The schema init is once per process now: re-arm it for the fresh file.
    monkeypatch.setattr(side_chat_store, "_sync_tables_ready", False)
    monkeypatch.setattr(side_chat_store, "_schema_ready", False)


def _isolate_store(monkeypatch: pytest.MonkeyPatch, module, db_name: str, tmp_path: Path) -> None:
    """Point a store module at a per-test tmp SQLite file, resetting init state."""
    monkeypatch.setattr(module, "_DB_DIR", tmp_path)
    monkeypatch.setattr(module, "_DB_PATH", tmp_path / db_name)
    monkeypatch.setattr(module, "_initialized", False)
    monkeypatch.setattr(module, "_init_loop", None)
    monkeypatch.setattr(module, "_init_lock", asyncio.Lock())
    monkeypatch.setattr(module, "_sync_tables_ready", False)


def _isolate_dao(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Neutralize every non-planning store the purge touches."""

    async def _noop(session_id: str) -> None:
        return None

    from server.service.session import cleanup as dao
    from agent.middlewares.summarization import background_reviews as review_mod

    async def _noop_salvage(session_id: str) -> bool:
        return False

    monkeypatch.setattr("context_engine.session_continuity.auto_save_on_session_end", _noop)
    monkeypatch.setattr("context_engine.delete_messages_by_session", lambda session_id: 0)
    monkeypatch.setattr(review_mod, "salvage_session_memory", _noop_salvage)
    monkeypatch.setattr(dao, "delete_thread_history", _noop)
    monkeypatch.setattr(dao, "clear_all_register_sessions", lambda *a, **k: None)
    monkeypatch.setattr(dao, "SESSIONS_DIR", tmp_path / "sessions")
    from agent.tools.subagent.registry import pending_injections as pending_store

    monkeypatch.setattr(pending_store, "_DB_DIR", tmp_path)
    monkeypatch.setattr(pending_store, "_DB_PATH", tmp_path / "pending_injections.db")


@pytest.mark.asyncio
async def test_clear_session_purges_only_that_sessions_planning_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.taskflow.registry import store_sqlite as flow_store
    from agent.tools.todolist.registry import store_sqlite as todo_store
    from server.service.session import cleanup as dao

    _isolate_store(monkeypatch, todo_store, "todos.db", tmp_path)
    _isolate_store(monkeypatch, flow_store, "taskflow_registry.db", tmp_path)
    _isolate_dao(monkeypatch, tmp_path)

    await todo_store.replace_all("sess-1", [{"content": "a", "status": "pending"}])
    await todo_store.replace_all("sess-2", [{"content": "b", "status": "pending"}])
    state = {"description": "x", "steps": [], "results": []}
    await flow_store.create_flow("flow-1", state, session_id="sess-1")
    await flow_store.create_flow("flow-2", state, session_id="sess-2")

    await dao.purge_session("sess-1")

    assert await todo_store.get_todos("sess-1") == []
    assert [todo["content"] for todo in await todo_store.get_todos("sess-2")] == ["b"]
    assert await flow_store.get_flow("flow-1", "sess-1") is None
    assert await flow_store.get_flow("flow-2", "sess-2") is not None


@pytest.mark.asyncio
async def test_clear_session_purges_session_private_plan_knowledge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.todolist.knowledge import knowledge_store as store_mod
    from agent.tools.todolist.knowledge import ownership as knowledge_ownership
    from agent.tools.todolist.knowledge.identity import resolve_plan_identity
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)

    class _FakeStateDB:
        def __init__(self) -> None:
            self._states: dict[str, dict[str, object]] = {}

        def get_state(self, session_id: str, key: str, default: object = None) -> object:
            return self._states.get(session_id, {}).get(key, default)

        def set_state(self, session_id: str, key: str, value: object) -> bool:
            self._states.setdefault(session_id, {})[key] = value
            return True

    state_db = _FakeStateDB()
    state_db.set_state("sess-1", "plan_ref", "workspace/sessions/sess-1/plans/x.md")
    state_db.set_state("sess-2", "plan_ref", "workspace/sessions/sess-2/plans/x.md")
    knowledge_root = tmp_path / "knowledge"
    monkeypatch.setattr(store_mod, "_KNOWLEDGE_ROOT", knowledge_root)
    monkeypatch.setattr(knowledge_ownership, "state_register_db", state_db)
    monkeypatch.setattr(knowledge_ownership, "get_todos_sync", lambda session_id: [])
    monkeypatch.setattr(
        knowledge_ownership, "resolve_boulder_path", lambda: tmp_path / "no-boulder.json"
    )

    identity_1 = resolve_plan_identity("sess-1", "x")
    identity_2 = resolve_plan_identity("sess-2", "x")
    assert identity_1 is not None and identity_2 is not None
    await store_mod.KnowledgeStore.write(identity_1, layer="plan", data={"method": "one"})
    await store_mod.KnowledgeStore.write(identity_2, layer="plan", data={"method": "two"})

    await dao.purge_session("sess-1")

    assert (knowledge_root / identity_1.key).exists() is False
    assert (knowledge_root / identity_2.key / "plan-summary.json").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evil_sid", ["../../workspace", "../workspace", "a/b", "a\\b", "..", ".", ""]
)
async def test_clear_session_rejects_unsafe_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, evil_sid: str
):
    """A traversal session_id must never reach ``shutil.rmtree``."""
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)

    # A decoy the traversal would have destroyed if the guard were missing.
    victim = tmp_path / "workspace"
    victim.mkdir()

    with pytest.raises(ValueError, match="invalid session_id"):
        await dao.purge_session(evil_sid)

    assert victim.is_dir()
    assert list((tmp_path / "sessions").glob("*")) == []


@pytest.mark.asyncio
async def test_clear_session_offloads_the_store_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The bulk message-store DELETE is blocking SQLite: it must run off-loop."""
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)

    observed: dict = {}

    def probe(session_id: str) -> int:
        try:
            asyncio.get_running_loop()
            observed["off_loop"] = False
        except RuntimeError:
            observed["off_loop"] = True
        observed["session_id"] = session_id
        return 0

    monkeypatch.setattr("context_engine.delete_messages_by_session", probe)

    await dao.purge_session("sess-1")

    assert observed == {"off_loop": True, "session_id": "sess-1"}


@pytest.mark.asyncio
async def test_clear_session_purges_only_that_sessions_evidence_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.pub_base.evidence_ledger import EvidenceLedger
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)
    monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(tmp_path / "evidence.db"))
    EvidenceLedger.for_session("sess-1").append(kind="test", command="pytest -q", status="passed")
    EvidenceLedger.for_session("sess-2").append(kind="test", command="pytest -q", status="passed")

    await dao.purge_session("sess-1")

    assert EvidenceLedger.read_for_session("sess-1") == []
    assert len(EvidenceLedger.read_for_session("sess-2")) == 1


@pytest.mark.asyncio
async def test_clear_session_purges_read_licenses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from agent.tools.pub_base import read_state
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)
    first, shared = tmp_path / "sess-1.py", tmp_path / "shared.py"
    read_state.note_read("sess-1", first, "mtime:1:size:1")
    read_state.note_read("sess-1", shared, "mtime:2:size:2")
    read_state.note_read("sess-2", shared, "mtime:3:size:3")
    assert read_state.licensed("sess-1", first) is not None

    await dao.purge_session("sess-1")

    assert read_state.licensed("sess-1", first) is None
    assert read_state.licensed("sess-1", shared) is None
    assert read_state.licensed("sess-2", shared) is not None
    with read_state._db() as conn:
        rows_sess1 = conn.execute(
            "SELECT * FROM read_licenses WHERE session_id='sess-1'"
        ).fetchall()
        rows_sess2 = conn.execute(
            "SELECT * FROM read_licenses WHERE session_id='sess-2'"
        ).fetchall()
    assert rows_sess1 == []
    assert len(rows_sess2) == 1


@pytest.mark.asyncio
async def test_evidence_purge_failure_does_not_block_session_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.pub_base.evidence_ledger import EvidenceLedger
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)

    def _boom(_session_id: str) -> int:
        raise OSError("ledger unavailable")

    monkeypatch.setattr(EvidenceLedger, "purge_session", _boom)

    await dao.purge_session("sess-1")  # must not raise


@pytest.mark.asyncio
async def test_purge_session_schedules_salvage_before_destroying_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from server.service.session import cleanup as dao
    from server.service import side_chat_service

    _isolate_dao(monkeypatch, tmp_path)
    order: list[str] = []

    def _recorder(name: str):
        async def _record(*_args, **_kwargs):
            order.append(name)

        return _record

    monkeypatch.setattr(
        "context_engine.session_continuity.auto_save_on_session_end", _recorder("continuity")
    )
    monkeypatch.setattr(
        "agent.middlewares.summarization.background_reviews.salvage_session_memory",
        _recorder("salvage"),
    )
    monkeypatch.setattr(dao, "purge_subagent_subtree_for_session", _recorder("subtree"))
    monkeypatch.setattr(side_chat_service, "purge_side_chat_children", _recorder("sidechat"))
    monkeypatch.setattr(dao, "purge_session_data", _recorder("data"))

    await dao.purge_session("sess-order")

    assert order == ["continuity", "salvage", "subtree", "sidechat", "data"]


@pytest.mark.asyncio
async def test_purge_clears_path_guard_denial_tally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """B-class #9A: deleting a session drops its process-local denial tally."""
    from server.service.session import cleanup as dao
    from agent.middlewares.path_guard import clear_denials, drain_denials, record_denial

    _isolate_dao(monkeypatch, tmp_path)
    clear_denials("sess-denial")
    record_denial("sess-denial", "/etc/passwd")
    record_denial("sess-denial", "/etc/shadow")

    await dao.purge_session("sess-denial")

    assert drain_denials("sess-denial") is None
    clear_denials("sess-denial")


@pytest.mark.asyncio
async def test_salvage_failure_does_not_block_the_purge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)
    called: list[str] = []

    async def _broken_salvage(_session_id: str) -> bool:
        raise RuntimeError("snapshot exploded")

    async def _record_data(_session_id: str) -> None:
        called.append("data")

    monkeypatch.setattr(
        "agent.middlewares.summarization.background_reviews.salvage_session_memory", _broken_salvage
    )
    monkeypatch.setattr(dao, "purge_session_data", _record_data)

    await dao.purge_session("sess-broken-salvage")

    assert called == ["data"]


@pytest.mark.asyncio
async def test_purge_clears_reminder_catalog_throttle_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A deleted session must not leave its reminder throttle dict behind."""
    from server.service.session import cleanup as dao
    from agent.middlewares.reminder_catalog.core import _THROTTLE_STATE

    _isolate_dao(monkeypatch, tmp_path)
    _THROTTLE_STATE["sess-throttle"] = {"todo_block": {"last_turn": 3, "content_hash": "abc"}}
    _THROTTLE_STATE["other-session"] = {"plan_block": {"last_turn": 1, "content_hash": "def"}}

    await dao.purge_session("sess-throttle")

    assert "sess-throttle" not in _THROTTLE_STATE
    assert "other-session" in _THROTTLE_STATE


@pytest.mark.asyncio
async def test_purge_closes_browser_pages_for_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A deleted session releases its Chromium pages immediately, not after idle sweep."""
    from server.service.session import cleanup as dao
    from server.service import browser_manager as bm

    _isolate_dao(monkeypatch, tmp_path)
    closed: list[str] = []

    class _FakeManager:
        async def close_session(self, session_id: str) -> dict[str, object]:
            closed.append(session_id)
            return {"session_id": session_id, "closed": 2}

    monkeypatch.setattr(bm, "get_browser_manager", lambda: _FakeManager())

    await dao.purge_session("sess-browser")

    assert closed == ["sess-browser"]


@pytest.mark.asyncio
async def test_clear_session_drops_thinking_control_and_todo_continuation_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """B30/B31: purge_session must prune both module-level session caches."""
    import agent.middlewares.thinking_control.core as thinking_control
    import agent.middlewares.todo_continuation.core as todo_continuation
    from server.service.session import cleanup as dao

    _isolate_dao(monkeypatch, tmp_path)
    thinking_control._applied_model_configs["sess-b30"] = {"model": "m"}
    thinking_control._last_applied["sess-b30"] = ("on", "fp", "fp")
    todo_continuation._reminded_plans["sess-b30"] = "fp"

    await dao.purge_session("sess-b30")

    assert "sess-b30" not in thinking_control._applied_model_configs
    assert "sess-b30" not in thinking_control._last_applied
    assert "sess-b30" not in todo_continuation._reminded_plans
