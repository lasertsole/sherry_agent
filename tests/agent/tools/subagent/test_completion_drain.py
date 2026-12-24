"""Task 7 — before_model middleware: subagent completion drain (TDD).

Contractual test names (task 7):
- test_drain_before_model_call
- test_internal_message_skips_guard_and_budget
- test_resume_drains_persisted_injection
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from langchain.agents.middleware import AgentState
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from agent.middlewares.iteration_budget import IterationBudget
from agent.middlewares.output_repetition_guard import OutputRepetitionGuard
from agent.middlewares.output_repetition_guard.repetition_state import (
    SESSION_STATE_KEYS,
    _HISTORY_KEY,
    _REASONING_HISTORY_KEY,
)
from agent.middlewares.subagent_completion_drain import core as drain_mod
from agent.middlewares.subagent_completion_drain.core import (
    _VERIFICATION_GATE_MESSAGE,
    SubagentCompletionDrainMiddleware,
)
from agent.tools.subagent.announce import steering_queue as sq
from agent.tools.subagent.announce.steering_queue import SteeringQueue
from agent.tools.subagent.registry.pending_injections import PendingInjectionStore
from runtime import state_register_mem

pytestmark = pytest.mark.unit

SID_DRAIN = "sess-cd-drain"
SID_RESUME = "sess-cd-resume"
SID_GUARD = "sess-cd-guard"


def _completion_human(
    content: str = "子任务完成: report ready",
    run_id: str = "run-test-1",
) -> HumanMessage:
    """Task-4-shaped completion carrier (frozen metadata contract)."""
    return HumanMessage(
        content=content,
        metadata={
            "internal": True,
            "provenance": "subagent_completion",
            "run_id": run_id,
            "status": "completed",
        },
    )


def _internal_ai(content: str = "completion notification") -> AIMessage:
    return AIMessage(
        content=content,
        metadata={
            "internal": True,
            "provenance": "subagent_completion",
            "run_id": "run-test-1",
            "status": "completed",
        },
    )


@pytest.fixture(autouse=True)
def _clean_guard_and_budget_state():
    """Clear budget counters + repetition-guard history for this module's sessions."""
    for sid in (SID_DRAIN, SID_RESUME, SID_GUARD):
        for key in ("iteration_budget", "iteration_budget_used", *SESSION_STATE_KEYS):
            try:
                state_register_mem.delete_state(sid, key)
            except Exception:  # noqa: S110
                pass
    yield


@pytest.fixture()
def isolated_queue(tmp_path, monkeypatch):
    """Swap the module-level queue singleton to a temp-db SteeringQueue."""
    queue = SteeringQueue(store=PendingInjectionStore(db_path=tmp_path / "t.db"))
    monkeypatch.setitem(sq._QUEUE_HOLDER, "queue", queue)
    return queue


def test_drain_before_model_call(isolated_queue, monkeypatch):
    monkeypatch.setattr(drain_mod, "_completion_gate_violated", lambda _key: True)
    injected = _completion_human()
    asyncio.run(sq.enqueue_steering(SID_DRAIN, injected))

    mw = SubagentCompletionDrainMiddleware()
    state = {"session_id": SID_DRAIN, "messages": [AIMessage(content="hi")]}

    # The middleware's LangGraph state/runtime are dict/None stand-ins here.
    result = asyncio.run(mw.abefore_model(cast(AgentState[Any], state), cast(Runtime[None], None)))
    assert result is not None
    msgs = result["messages"]
    assert len(msgs) == 2
    assert isinstance(msgs[0], HumanMessage)
    meta = getattr(msgs[0], "metadata", None) or {}
    assert meta.get("internal") is True
    assert meta.get("provenance") == "subagent_completion"
    assert msgs[0].text == injected.text
    assert msgs[1].text == _VERIFICATION_GATE_MESSAGE

    # drain marks rows CONSUMED: no re-drain on the same session
    assert (
        asyncio.run(mw.abefore_model(cast(AgentState[Any], state), cast(Runtime[None], None)))
        is None
    )


def test_internal_message_skips_guard_and_budget():
    """Internal completion messages bypass guard history and budget consumption."""
    internal_ai = _internal_ai()

    guard = OutputRepetitionGuard()
    request = SimpleNamespace(state={"session_id": SID_GUARD, "messages": [internal_ai]})
    assert guard._wrap_model_call_post(cast(ModelRequest[Any], request), internal_ai) is None
    # skip happens BEFORE any history bookkeeping
    assert state_register_mem.get_state(SID_GUARD, _HISTORY_KEY, None) is None
    assert state_register_mem.get_state(SID_GUARD, _REASONING_HISTORY_KEY, None) is None

    budget = IterationBudget()
    request = SimpleNamespace(state={"session_id": SID_GUARD, "messages": [internal_ai]})
    assert budget._wrap_model_call_impl(cast(ModelRequest[Any], request)) is None
    assert state_register_mem.get_state(SID_GUARD, budget._USED_KEY, 0) == 0

    # negative control: a NORMAL message DOES consume budget (branch is live)
    normal = AIMessage(content="x" * 64)
    request_normal = SimpleNamespace(state={"session_id": SID_GUARD, "messages": [normal]})
    assert budget._wrap_model_call_impl(cast(ModelRequest[Any], request_normal)) is None
    assert state_register_mem.get_state(SID_GUARD, budget._USED_KEY, 0) == 1


def test_resume_drains_persisted_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(drain_mod, "_completion_gate_violated", lambda _key: True)
    db = tmp_path / "resume.db"
    monkeypatch.setitem(
        sq._QUEUE_HOLDER,
        "queue",
        SteeringQueue(store=PendingInjectionStore(db_path=db)),
    )
    asyncio.run(
        sq.enqueue_steering(SID_RESUME, _completion_human("resume me", run_id="run-resume-1"))
    )

    # simulate restart: fresh queue instance over the same persisted db
    monkeypatch.setitem(
        sq._QUEUE_HOLDER,
        "queue",
        SteeringQueue(store=PendingInjectionStore(db_path=db)),
    )

    mw = SubagentCompletionDrainMiddleware()
    result = asyncio.run(
        mw.abefore_model(
            cast(AgentState[Any], {"session_id": SID_RESUME}), cast(Runtime[None], None)
        )
    )
    assert result is not None
    assert len(result["messages"]) == 2
    assert result["messages"][0].text == "resume me"
    assert result["messages"][1].text == _VERIFICATION_GATE_MESSAGE

    # consumed exactly once after resume
    assert (
        asyncio.run(
            mw.abefore_model(
                cast(AgentState[Any], {"session_id": SID_RESUME}), cast(Runtime[None], None)
            )
        )
        is None
    )


def test_completed_flow_evidence_suppresses_gate_and_hints_finish(isolated_queue, monkeypatch):
    """A completed TaskFlow with passing child evidence must not force a parent re-check."""
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.taskflow import evidence_collector

    monkeypatch.setattr(drain_mod, "_completion_gate_violated", lambda _key: True)

    async def _fake_get_flow(flow_id: str, session_id: str):
        assert flow_id == "flow-done"
        return {"status": "running", "state": {"steps": [{"step_id": "step-1", "status": "done"}]}}

    monkeypatch.setattr(taskflow_store, "get_flow", _fake_get_flow)
    monkeypatch.setattr(
        evidence_collector,
        "collect_evidence_state",
        lambda **kwargs: (
            evidence_collector.EvidenceState(rows=1, has_fresh_pass=True)
            if kwargs.get("flow_id") == "flow-done"
            else None
        ),
    )
    asyncio.run(
        sq.enqueue_steering(
            SID_DRAIN,
            _completion_human("flow done", run_id="run-flow-done"),
            flow_id="flow-done",
        )
    )

    mw = SubagentCompletionDrainMiddleware()
    result = asyncio.run(
        mw.abefore_model(
            cast(AgentState[Any], {"session_id": SID_DRAIN}), cast(Runtime[None], None)
        )
    )

    assert result is not None
    texts = [m.text for m in result["messages"]]
    assert any("flow done" in text for text in texts)
    assert not any(_VERIFICATION_GATE_MESSAGE in text for text in texts)
    assert any("taskflow(action='finish')" in text for text in texts)


def test_completed_flow_without_passing_evidence_keeps_gate(isolated_queue, monkeypatch):
    """Missing/stale flow evidence must keep the parent verification gate."""
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.taskflow import evidence_collector

    monkeypatch.setattr(drain_mod, "_completion_gate_violated", lambda _key: True)

    async def _fake_get_flow(flow_id: str, session_id: str):
        return {"status": "running", "state": {"steps": [{"step_id": "step-1", "status": "done"}]}}

    monkeypatch.setattr(taskflow_store, "get_flow", _fake_get_flow)
    monkeypatch.setattr(
        evidence_collector,
        "collect_evidence_state",
        lambda **kwargs: evidence_collector.EvidenceState(rows=1, has_stale=True),
    )
    asyncio.run(
        sq.enqueue_steering(
            SID_DRAIN,
            _completion_human("flow failed evidence", run_id="run-flow-stale"),
            flow_id="flow-stale",
        )
    )

    mw = SubagentCompletionDrainMiddleware()
    result = asyncio.run(
        mw.abefore_model(
            cast(AgentState[Any], {"session_id": SID_DRAIN}), cast(Runtime[None], None)
        )
    )

    assert result is not None
    texts = [m.text for m in result["messages"]]
    assert any(_VERIFICATION_GATE_MESSAGE in text for text in texts)


def test_incomplete_flow_keeps_gate_even_with_evidence(isolated_queue, monkeypatch):
    """A partially-done flow must not suppress the parent gate."""
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.taskflow import evidence_collector

    monkeypatch.setattr(drain_mod, "_completion_gate_violated", lambda _key: True)

    async def _fake_get_flow(flow_id: str, session_id: str):
        return {
            "status": "running",
            "state": {
                "steps": [
                    {"step_id": "step-1", "status": "done"},
                    {"step_id": "step-2", "status": "dispatched"},
                ]
            },
        }

    monkeypatch.setattr(taskflow_store, "get_flow", _fake_get_flow)
    monkeypatch.setattr(
        evidence_collector,
        "collect_evidence_state",
        lambda **kwargs: evidence_collector.EvidenceState(rows=1, has_fresh_pass=True),
    )
    asyncio.run(
        sq.enqueue_steering(
            SID_DRAIN,
            _completion_human("partial flow", run_id="run-flow-partial"),
            flow_id="flow-partial",
        )
    )

    mw = SubagentCompletionDrainMiddleware()
    result = asyncio.run(
        mw.abefore_model(
            cast(AgentState[Any], {"session_id": SID_DRAIN}), cast(Runtime[None], None)
        )
    )

    assert result is not None
    texts = [m.text for m in result["messages"]]
    assert any(_VERIFICATION_GATE_MESSAGE in text for text in texts)
