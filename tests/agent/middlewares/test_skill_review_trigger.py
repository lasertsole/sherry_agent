"""Skill review: forked on plan completion, aux model, snapshot deduped.

The extraction used to ride the compaction path, which meant three things: a
short session never extracted at all, the fork was handed the whole conversation
(~124K next to a 131K window), and the once-per-cycle fired flag could not see a
completed todo whose text changed in place. This suite pins the replacement
contract:

* the trigger is plan completion (``maybe_trigger_skill_review``), it runs the
  fork on the AUXILIARY model, and the fork receives the instruction plus the
  plan context — never the conversation;
* the plan snapshot fingerprint (id + content + status + plan_ref) decides
  re-extraction, and it is stored only after a SUCCESSFUL pass;
* compaction still runs the memory review, unchanged, and no longer touches plan
  extraction.

Hermetic: the todo store is monkeypatched, the state register's durable tier is
an in-memory fake, and no agent, lane or LLM is ever built.
"""

from __future__ import annotations


import asyncio
import uuid
from typing import Any

import pytest

import agent.middlewares.summarization.background_reviews as review_mod
from agent.fork import ForkResult
from agent.tools.todolist.registry import store_sqlite as todo_store

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _passing_skill_judge(monkeypatch: pytest.MonkeyPatch):
    """These trigger/lifecycle tests are not judge-quality tests."""
    from agent.middlewares.summarization.skill_review import SkillJudgement

    async def _pass(*_args: Any, **_kwargs: Any) -> SkillJudgement:
        return SkillJudgement(
            passed=True,
            verdict="pass",
            grounded_in_run=True,
            reusable=True,
            trigger_quality=8,
            quality=8,
            no_op_justified=False,
            feedback="",
        )

    monkeypatch.setattr(review_mod, "judge_skill_update", _pass)

    async def _generalizable(_context):
        return review_mod._GeneralizabilityVerdict(True, "reusable procedure")

    monkeypatch.setattr(review_mod, "_judge_task_generalizability", _generalizable)


class _FakeStateDB:
    """In-memory stand-in for the durable register (``state_register_db``)."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], Any] = {}

    def set_state(self, session_id: str, key: str, value: Any) -> bool:
        self.values[(session_id, str(key))] = value
        return True

    def get_state(self, session_id: str, key: str, default: Any = None) -> Any:
        return self.values.get((session_id, str(key)), default)


def _todo(content: str, status: str = "completed", **extra: Any) -> dict:
    return {
        "id": extra.pop("id", uuid.uuid4().hex[:8]),
        "content": content,
        "status": status,
        **extra,
    }


@pytest.fixture
def sid() -> str:
    return "skill-review-" + uuid.uuid4().hex[:8]


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> _FakeStateDB:
    db = _FakeStateDB()
    monkeypatch.setattr(review_mod, "state_register_db", db)
    return db


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch, fake_db: _FakeStateDB):
    """Todo store + session/feature switches, all replaceable per test.

    Deliberately does NOT touch ``_run_skill_review``: the fork's own tests
    call the real one.
    """
    state: dict[str, Any] = {"todos": [], "forked": []}

    def _set_todos(todos: list[dict]) -> None:
        state["todos"] = todos
        monkeypatch.setattr(todo_store, "get_todos_sync", lambda session_id: list(state["todos"]))

    monkeypatch.setattr(review_mod, "_SKILL_REVIEW_ENABLED", True)
    state["set_todos"] = _set_todos
    return state


@pytest.fixture
def patched(base, monkeypatch: pytest.MonkeyPatch):
    """``base`` plus a recording stand-in for the fork (trigger tests only)."""

    async def _fake_run(session_id: str) -> None:
        base["forked"].append(session_id)

    monkeypatch.setattr(review_mod, "_run_skill_review", _fake_run)
    return base


async def _settle() -> None:
    await asyncio.sleep(0)
    await asyncio.sleep(0)


# ── the trigger ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_plan_completion_forks_extraction(patched, sid):
    patched["set_todos"]([_todo("a"), _todo("b")])

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == [sid]


@pytest.mark.asyncio
async def test_experience_learning_off_never_forks(patched, sid, monkeypatch):
    """Preset Roles → Advanced: the user switch gates the plan-completion extraction."""
    import agent.middlewares.summarization.skill_review_runner as runner_mod

    patched["set_todos"]([_todo("a"), _todo("b")])
    monkeypatch.setattr(
        runner_mod,
        "effective_extraction_config",
        lambda _sid: {"skill_extraction_enabled": False},
    )

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == []


@pytest.mark.asyncio
async def test_session_override_can_disable_extraction(patched, sid, monkeypatch):
    """The switch reads the session's own override when one is stored."""
    import agent.middlewares.summarization.skill_review_runner as runner_mod

    patched["set_todos"]([_todo("a")])
    monkeypatch.setattr(
        runner_mod,
        "effective_extraction_config",
        lambda session_id: {"skill_extraction_enabled": session_id != sid},
    )

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == []


@pytest.mark.asyncio
async def test_incomplete_plan_never_forks(patched, sid, fake_db):
    patched["set_todos"]([_todo("a"), _todo("b", status="in_progress")])

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == []
    assert fake_db.values.get((sid, "skill_review_fired")) is False


@pytest.mark.asyncio
async def test_same_plan_is_not_extracted_twice(patched, sid, fake_db):
    todos = [_todo("a"), _todo("b")]
    patched["set_todos"](todos)
    fake_db.set_state(sid, "skill_review_fired", True)
    fake_db.set_state(sid, "skill_review_snapshot_hash", review_mod._plan_snapshot_hash(todos))

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == []


@pytest.mark.asyncio
async def test_new_todos_trigger_a_reextraction(patched, sid, fake_db):
    first = [_todo("a"), _todo("b")]
    patched["set_todos"](first)
    fake_db.set_state(sid, "skill_review_fired", True)
    fake_db.set_state(sid, "skill_review_snapshot_hash", review_mod._plan_snapshot_hash(first))
    grown = [*first, _todo("c"), _todo("d")]
    patched["set_todos"](grown)

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == [sid]


@pytest.mark.asyncio
async def test_an_edited_completed_todo_triggers_a_reextraction(patched, sid, fake_db):
    """The hole the fingerprint closes: same ids/status, changed content."""
    first = [_todo("a", id="t1"), _todo("b", id="t2")]
    patched["set_todos"](first)
    fake_db.set_state(sid, "skill_review_fired", True)
    fake_db.set_state(sid, "skill_review_snapshot_hash", review_mod._plan_snapshot_hash(first))
    edited = [_todo("a (revised)", id="t1"), _todo("b", id="t2")]
    patched["set_todos"](edited)

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == [sid]


@pytest.mark.asyncio
async def test_backward_compatible_when_no_hash_is_stored(patched, sid, fake_db):
    """An old session has no fingerprint: the first completion extracts."""
    patched["set_todos"]([_todo("a")])
    fake_db.set_state(sid, "skill_review_fired", True)
    fake_db.values.pop((sid, "skill_review_snapshot_hash"), None)

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == [sid]


@pytest.mark.asyncio
async def test_an_in_flight_extraction_blocks_a_second_fork(patched, sid):
    from runtime import state_register_mem

    patched["set_todos"]([_todo("a")])
    state_register_mem.set_state(sid, review_mod._SKILL_REVIEW_LOCK_KEY, True)
    try:
        await review_mod.maybe_trigger_skill_review(sid)
        await _settle()
    finally:
        state_register_mem.clear_session(sid)

    assert patched["forked"] == []


@pytest.mark.asyncio
async def test_the_feature_switch_off_stops_the_fork(patched, sid, monkeypatch):
    patched["set_todos"]([_todo("a")])
    monkeypatch.setattr(review_mod, "_SKILL_REVIEW_ENABLED", False)

    await review_mod.maybe_trigger_skill_review(sid)
    await _settle()

    assert patched["forked"] == []


# ── the fork itself ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_extraction_fork_runs_on_the_auxiliary_model(base, sid, monkeypatch, fake_db):
    calls: dict[str, Any] = {}

    class _Aux:
        pass

    def _build_auxiliary_llm(temperature: float | None = None):
        calls["temperature"] = temperature
        return _Aux()

    import models

    captured: dict[str, Any] = {}

    async def _fork(**kwargs: Any):
        captured.update(kwargs)
        return ForkResult(session_id=str(kwargs["session_id"]), result_text="ok", fork_mode="light")

    monkeypatch.setattr(models, "build_auxiliary_llm", _build_auxiliary_llm)
    monkeypatch.setattr(review_mod, "fork_agent", _fork)
    monkeypatch.setattr(
        review_mod,
        "_build_plan_context",
        lambda session_id: {"todos": [_todo("a"), _todo("b")]},
    )
    monkeypatch.setattr(
        "agent.middlewares.system_prompt.core._get_and_reload_system_prompt",
        lambda session_id: "sys-prompt",
    )

    await review_mod._run_skill_review(sid)

    assert isinstance(captured["model"], _Aux)
    assert calls["temperature"] == 0
    assert captured["system_prompt"] == "sys-prompt"
    assert captured["tool_gate"] is None, "the bound list is the barrier"


@pytest.mark.asyncio
async def test_the_extraction_agent_binds_only_the_extraction_tools(monkeypatch):
    """The bound list IS the barrier: nothing but the prompt's own tools."""

    class _Tool:
        def __init__(self, name: str) -> None:
            self.name = name
            self.metadata = {}

    face = [
        _Tool("knowledge"),
        _Tool("skill_list"),
        _Tool("skill_view"),
        _Tool("skill_manage"),
        _Tool("memory"),
        _Tool("terminal"),
    ]
    calls: dict[str, Any] = {}
    import agent.fork as fork_mod

    monkeypatch.setattr("agent.get_agent_tools", lambda: face)
    monkeypatch.setattr(fork_mod, "create_agent", lambda **kwargs: calls.update(kwargs) or object())

    fork_mod.build_fork_agent(
        model=object(),
        system_prompt="sys",
        tools=review_mod._skill_review_tool_face(),
        tool_gate=None,
        max_iterations=90,
    )

    assert [tool.name for tool in calls["tools"]] == [
        "skill_list",
        "skill_view",
        "skill_manage",
    ]
    # No tag-based gate: the bound list already excludes everything else.
    assert not any(isinstance(entry, fork_mod.ForkToolGate) for entry in calls["middleware"])


@pytest.mark.asyncio
async def test_the_fork_receives_no_conversation_history(base, sid, monkeypatch):
    from langchain_core.messages import HumanMessage

    captured: dict[str, Any] = {}

    async def _fake_fork(**kwargs: Any):
        captured["messages"] = list(kwargs["messages"])
        captured["session_id"] = kwargs["session_id"]
        captured["system_prompt"] = kwargs["system_prompt"]
        return ForkResult(
            session_id=str(kwargs["session_id"]), result_text="done", fork_mode="light"
        )

    todos = [_todo("a"), _todo("b")]
    monkeypatch.setattr(review_mod, "fork_agent", _fake_fork)
    monkeypatch.setattr(review_mod, "_build_plan_context", lambda session_id: {"todos": todos})
    monkeypatch.setattr(
        "agent.middlewares.system_prompt.core._get_and_reload_system_prompt",
        lambda session_id: "sys-prompt",
    )

    await review_mod._run_skill_review(sid)

    messages = captured["messages"]
    assert len(messages) == 1
    assert isinstance(messages[0], HumanMessage)
    assert "plan_context" not in messages[0].content  # rendered, not a placeholder
    assert captured["session_id"] == sid
    assert captured["system_prompt"] == "sys-prompt"


@pytest.mark.asyncio
async def test_a_successful_pass_stores_the_fingerprint(base, sid, monkeypatch, fake_db):
    todos = [_todo("a"), _todo("b")]
    monkeypatch.setattr(
        review_mod,
        "_build_plan_context",
        lambda session_id: {"todos": todos, "plan_name": "p", "plan_path": "", "plan_content": ""},
    )

    async def _fake_fork(**kwargs: Any):
        return ForkResult(session_id=str(kwargs["session_id"]), result_text="ok", fork_mode="light")

    monkeypatch.setattr(review_mod, "fork_agent", _fake_fork)
    monkeypatch.setattr(
        "agent.middlewares.system_prompt.core._get_and_reload_system_prompt",
        lambda session_id: "sys-prompt",
    )

    await review_mod._run_skill_review(sid)

    stored = fake_db.values.get((sid, "skill_review_snapshot_hash"))
    assert stored == review_mod._plan_snapshot_hash(todos)


@pytest.mark.asyncio
async def test_a_failed_pass_stores_no_fingerprint(base, sid, monkeypatch, fake_db):
    todos = [_todo("a")]
    monkeypatch.setattr(review_mod, "_build_plan_context", lambda session_id: {"todos": todos})

    async def _broken_fork(**_kwargs: Any):
        raise RuntimeError("aux model exploded")

    monkeypatch.setattr(review_mod, "fork_agent", _broken_fork)
    monkeypatch.setattr(
        "agent.middlewares.system_prompt.core._get_and_reload_system_prompt",
        lambda session_id: "sys-prompt",
    )

    await review_mod._run_skill_review(sid)

    assert (sid, "skill_review_snapshot_hash") not in fake_db.values


@pytest.mark.asyncio
async def test_an_empty_plan_context_is_a_no_op(base, sid, monkeypatch, fake_db):
    monkeypatch.setattr(review_mod, "_build_plan_context", lambda session_id: {})

    await review_mod._run_skill_review(sid)

    assert (sid, "skill_review_snapshot_hash") not in fake_db.values


# ── compaction: memory review only ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_compaction_no_longer_extracts_but_keeps_the_memory_review(patched, sid, monkeypatch):
    calls: list[str] = []

    async def _memory(session_id: str, system_prompt: str, messages: list) -> None:
        calls.append("memory")

    monkeypatch.setattr(review_mod, "_execute_memory_review", _memory)
    monkeypatch.setattr(
        "agent.middlewares.system_prompt.core._get_and_reload_system_prompt",
        lambda session_id: "sys-prompt",
    )
    # A completed plan must not make compaction fork the extraction.
    patched["set_todos"]([_todo("a")])

    await review_mod._run_memory_review(sid, [])
    await _settle()

    assert calls == ["memory"]
    assert patched["forked"] == []


@pytest.mark.asyncio
async def test_schedule_memory_review_no_longer_asks_whether_the_plan_is_done(
    base, sid, monkeypatch
):
    """The dispatch must stay memory-only: no completion probe on the path."""
    probes: list[str] = []
    monkeypatch.setattr(
        review_mod,
        "_detect_todo_all_complete",
        lambda session_id: probes.append(session_id) or True,
    )
    dispatched: list[str] = []
    monkeypatch.setattr(
        review_mod,
        "_run_memory_review",
        lambda session_id, messages: dispatched.append(session_id) or _noop(),
    )
    base["set_todos"]([_todo("a")])

    scheduled = review_mod.schedule_memory_review(sid, [])

    assert scheduled is True
    assert probes == []
    assert dispatched == [sid]


async def _noop() -> None:
    return None
