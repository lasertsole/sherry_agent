"""TaskFlow auto-resume: an announce resumes the flow that dispatched the child.

The loop-closure half of the announce pipeline (plan: TaskFlow closed loop, option 1):
a child spawned by a TaskFlow step has its result injected back into the flow
before the human-facing announcement goes out — and the flow's own
``auto_dispatch`` then starts the wave it just unlocked. Fail-open in both
directions: no owning flow, or a failing resume, keeps today's behaviour.
"""

from __future__ import annotations

import pytest

from agent.tools.subagent.announce import delivery as delivery_mod
from agent.tools.subagent.types.registry import (
    CompletionState,
    ExecutionState,
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)

pytestmark = [pytest.mark.unit]


def _run(
    child_key: str = "agent:main:subagent:c1",
    result: str = "step result",
    *,
    outcome_status=None,
) -> SubagentRunRecord:
    outcome = RunOutcome(
        status=outcome_status if outcome_status is not None else RunOutcomeStatus.OK,
        error="boom" if outcome_status is not None else None,
    )
    execution = ExecutionState(status=ExecutionStatus.TERMINAL, outcome=outcome)
    return SubagentRunRecord(
        run_id="run-1",
        requester_session_key="agent:main:session:user1",
        child_session_key=child_key,
        task="test task",
        execution=execution,
        completion=CompletionState(result_text=result, required=True),
    )


class _FakeResume:
    """Stands in for the ``taskflow_resume`` tool object (only ``coroutine`` is used)."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

        async def coroutine(**kwargs) -> str:
            self.calls.append(kwargs)
            return "TaskFlow resumed: flow_id=flow-1, unlocked=[step-2]"

        self.coroutine = coroutine


@pytest.fixture()
def flow_store(monkeypatch):
    class _Store:
        def __init__(self, flow):
            self.flow = flow

        async def get_flow_for_child_session(self, key):
            return self.flow

    return _Store({"flow_id": "flow-1", "state": {}, "session_id": "sess-parent"})


@pytest.mark.asyncio
async def test_resume_runs_for_a_flow_owned_child(monkeypatch, flow_store):
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    fake_resume = _FakeResume()
    monkeypatch.setattr(
        taskflow_store, "get_flow_for_child_session", flow_store.get_flow_for_child_session
    )
    import importlib

    # The package re-exports the StructuredTool under the module's own name, so
    # the module must be imported by path (that is the attribute the delivery
    # helper resolves).
    resume_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_resume")
    monkeypatch.setattr(resume_mod, "taskflow_resume", fake_resume)

    resumed = await delivery_mod._try_auto_resume_taskflow(_run())

    assert resumed is True
    assert fake_resume.calls[0]["flow_id"] == "flow-1"
    assert fake_resume.calls[0]["child_session_key"] == "agent:main:subagent:c1"
    assert fake_resume.calls[0]["result"] == "step result"
    # The resume is scoped to the flow's owner, not the child key.
    assert fake_resume.calls[0]["session_id"] == "sess-parent"


@pytest.mark.asyncio
async def test_no_owning_flow_keeps_manual_behaviour(monkeypatch):
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    async def _none(key):
        return None

    monkeypatch.setattr(taskflow_store, "get_flow_for_child_session", _none)

    assert await delivery_mod._try_auto_resume_taskflow(_run()) is False


@pytest.mark.asyncio
async def test_a_failing_resume_is_fail_open(monkeypatch):
    import importlib

    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    resume_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_resume")

    async def _flow(key):
        return {"flow_id": "flow-1"}

    monkeypatch.setattr(taskflow_store, "get_flow_for_child_session", _flow)

    class _Boom:
        async def coroutine(self, **kwargs):
            raise RuntimeError("registry down")

    monkeypatch.setattr(resume_mod, "taskflow_resume", _Boom())

    assert await delivery_mod._try_auto_resume_taskflow(_run()) is False


@pytest.mark.asyncio
async def test_error_outcome_is_declared_failure(monkeypatch, flow_store):
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    fake_resume = _FakeResume()
    monkeypatch.setattr(
        taskflow_store, "get_flow_for_child_session", flow_store.get_flow_for_child_session
    )
    import importlib

    resume_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_resume")
    monkeypatch.setattr(resume_mod, "taskflow_resume", fake_resume)

    ok = await delivery_mod._try_auto_resume_taskflow(
        _run(result="", outcome_status=RunOutcomeStatus.ERROR)
    )

    assert ok is True
    assert fake_resume.calls[0]["step_outcome"] == "failure"


@pytest.mark.asyncio
async def test_chain_run_routes_by_flow_id_step_id_without_scanning_child_key(monkeypatch):
    import importlib

    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    fake_resume = _FakeResume()
    flow = {
        "flow_id": "flow-1",
        "state": {},
        "session_id": "sess-parent",
    }

    async def _by_id(flow_id):
        assert flow_id == "flow-1"
        return flow

    async def _must_not_scan(key):
        raise AssertionError("chain run must route by flow_id/step_id")

    monkeypatch.setattr(taskflow_store, "get_flow_by_id", _by_id)
    monkeypatch.setattr(taskflow_store, "get_flow_for_child_session", _must_not_scan)
    resume_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_resume")
    monkeypatch.setattr(resume_mod, "taskflow_resume", fake_resume)
    run = _run().model_copy(update={"flow_id": "flow-1", "step_id": "step-2"})

    ok = await delivery_mod._try_auto_resume_taskflow(run)

    assert ok is True
    assert fake_resume.calls[0]["flow_id"] == "flow-1"
    assert fake_resume.calls[0]["step_id"] == "step-2"
    assert fake_resume.calls[0]["child_session_key"] == "agent:main:subagent:c1"
