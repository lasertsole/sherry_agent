"""taskflow_resume CompletionJudge-verdict integration + dispatch feedback injection.

StepJudge is gone: a criteria-bearing step now consumes the verdict the child's
CompletionJudge persisted at spawn completion (``completion.judge_verdict`` /
``judge_feedback``). These tests seed that record directly.
"""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

import sys
from pathlib import Path

import pytest

from agent.tools.subagent.spawn.completion_judge import CompletionVerdict
from agent.tools.taskflow import build_legacy_taskflow_tools
from agent.tools.taskflow.config import StepStatus
from agent.tools.taskflow.registry import store_sqlite

_SESSION = "sess-1"
_CRITERIA = "output must contain PASS and must not contain ERROR"
_CHILD_1 = "agent:main:subagent:child-1"

pytestmark = [pytest.mark.unit]

dispatch_module = sys.modules["agent.tools.taskflow.tools._dispatch"]
resume_module = sys.modules["agent.tools.taskflow.tools.taskflow_resume"]


def _tools() -> dict:
    return {t.name: t for t in build_legacy_taskflow_tools()}


def _key_dispatch(keys: list[str], calls: list | None = None):
    iterator = iter(keys)

    async def _dispatch(
        task: str,
        requester_session_key: str,
        label: str | None = None,
        **_kwargs: object,
    ) -> str:
        if calls is not None:
            calls.append(task)
        return next(iterator)

    return _dispatch


def _seed_verdict(
    seed_child_verdict, *, verdict=None, reason="judged", feedback="", child=_CHILD_1
):
    """Seed the child run whose persisted verdict resume will consume."""
    seed_child_verdict(child, verdict, feedback=feedback or reason)


async def _create_dispatched(tools: dict, flow_id: str, task: str = "write report") -> None:
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id=flow_id, description="judge probe"
    )
    out = await tool_coroutine(tools["taskflow_run_task"])(
        flow_id=flow_id, task=task, validation_criteria=_CRITERIA, session_id=_SESSION
    )
    assert "dispatched" in out, out


async def _flow(flow_id: str) -> dict:
    flow = await store_sqlite.get_flow(flow_id, _SESSION)
    assert flow is not None
    return flow


# ---------------------------------------------------------------------------
# DONE -> done (legacy PASS semantics), dependents unlocked
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_done_marks_step_done_and_unlocks_dependents(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    _seed_verdict(seed_child_verdict, verdict=CompletionVerdict.DONE.value, reason="criteria met")
    tools = _tools()
    await _create_dispatched(tools, "flow-1")
    await tool_coroutine(tools["taskflow_run_task"])(
        flow_id="flow-1", task="dependent", depends_on=["step-1"], session_id=_SESSION
    )

    before = await _flow("flow-1")
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="PASS token present",
    )

    assert "judge: PASS criteria met" in out, out
    assert "needs validation" not in out
    assert "⚠" not in out
    assert "unlocked=[step-2]" in out, out

    flow = await _flow("flow-1")
    # Two writes: the resume itself, then the failed-spawn marker for the
    # unlocked dependent (this fake's key list is exhausted, so its automatic
    # dispatch cannot spawn — the board must be able to name it as retryable).
    assert flow["expected_revision"] == before["expected_revision"] + 2
    assert flow["state"]["steps"][0]["status"] == StepStatus.DONE
    assert flow["state"]["steps"][0]["validation_criteria"] == _CRITERIA
    assert flow["state"]["steps"][1]["status"] == StepStatus.READY
    assert flow["state"]["steps"][1].get("last_spawn_error")


# ---------------------------------------------------------------------------
# FAILED within budget -> re-dispatch via the existing _retry helpers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_redispatches_and_persists_feedback(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    calls: list = []
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1, "agent:main:subagent:child-2"], calls),
    )
    _seed_verdict(
        seed_child_verdict,
        verdict=CompletionVerdict.FAILED.value,
        reason="missing PASS token",
        feedback="emit the PASS token",
    )
    tools = _tools()
    await _create_dispatched(tools, "flow-1")

    before = await _flow("flow-1")
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="no token",
    )

    assert "judge: FAILED RETRY (1/2)" in out, out
    assert len(calls) == 2  # run_task spawn + judge re-dispatch
    # The in-place re-dispatch must carry the judge's guidance: a step marked
    # DISPATCHED never goes through taskflow_dispatch again, so this is the only
    # path that can hand the replacement child the feedback.
    assert calls[1].startswith("write report")
    assert "## Previous Attempt Feedback" in calls[1]
    assert "emit the PASS token" in calls[1]

    flow = await _flow("flow-1")
    assert flow["expected_revision"] == before["expected_revision"] + 1
    step = flow["state"]["steps"][0]
    assert step["status"] == StepStatus.DISPATCHED
    assert step["child_session_key"] == "agent:main:subagent:child-2"
    assert step["retry_count"] == 1  # reuses the existing counter, no new budget
    assert step["judge_feedback"] == "emit the PASS token"


# ---------------------------------------------------------------------------
# FAILED with the budget exhausted -> BLOCKED (fail-open to human review)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_budget_exhausted_blocks_step(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    _seed_verdict(
        seed_child_verdict,
        verdict=CompletionVerdict.FAILED.value,
        reason="still wrong",
        feedback="try again",
    )
    tools = _tools()
    await _create_dispatched(tools, "flow-1")

    flow = await _flow("flow-1")
    state = dict(flow["state"])
    state["steps"][0]["retry_count"] = 2  # equal to COMPLETION_JUDGE["max_retries"]
    await store_sqlite.update_flow(
        "flow-1", flow["expected_revision"], session_id=_SESSION, state=state
    )

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="still no token",
    )

    assert "judge: BLOCKED retry budget exhausted" in out, out
    step = (await _flow("flow-1"))["state"]["steps"][0]
    assert step["status"] == StepStatus.BLOCKED
    assert "budget exhausted" in step["block_reason"]


# ---------------------------------------------------------------------------
# Missing verdict (judge outage) -> blocked with a reason, persisted
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_verdict_blocks_step(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    _seed_verdict(seed_child_verdict, verdict=None, reason="dependency missing")
    tools = _tools()
    await _create_dispatched(tools, "flow-1")

    before = await _flow("flow-1")
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="cannot proceed",
    )

    assert "judge: BLOCKED (unverified, judge outage)" in out, out
    flow = await _flow("flow-1")
    assert flow["expected_revision"] == before["expected_revision"] + 1
    step = flow["state"]["steps"][0]
    assert step["status"] == StepStatus.BLOCKED
    assert "unverified" in step["block_reason"]


# ---------------------------------------------------------------------------
# CONTINUE/DRIFTED leftover verdict -> treated as an outage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unsettled_verdict_blocks_like_an_outage(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    _seed_verdict(
        seed_child_verdict, verdict=CompletionVerdict.CONTINUE.value, reason="tests not run"
    )
    tools = _tools()
    await _create_dispatched(tools, "flow-1")

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="partial",
    )

    assert "judge: BLOCKED (unverified, judge outage)" in out, out
    assert (await _flow("flow-1"))["state"]["steps"][0]["status"] == StepStatus.BLOCKED


# ---------------------------------------------------------------------------
# Judge outage already failed open inside the goal loop: DONE is persisted
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_judge_failure_fails_open_to_done(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    _seed_verdict(
        seed_child_verdict,
        verdict=CompletionVerdict.DONE.value,
        reason="judge error (fail-open): boom",
    )
    tools = _tools()
    await _create_dispatched(tools, "flow-1")

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="whatever",
    )

    assert "judge: PASS" in out, out
    step = (await _flow("flow-1"))["state"]["steps"][0]
    assert step["status"] == StepStatus.DONE


# ---------------------------------------------------------------------------
# no criteria -> no verdict is consulted (legacy path preserved)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_criteria_skips_judge(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    tools = _tools()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="compat probe"
    )
    await tool_coroutine(tools["taskflow_run_task"])(
        flow_id="flow-1", task="plain step", session_id=_SESSION
    )

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="plain result",
    )

    assert "TaskFlow resumed" in out, out
    assert "validation_criteria" not in out
    assert "judge:" not in out
    step = (await _flow("flow-1"))["state"]["steps"][0]
    assert step["status"] == StepStatus.DONE
    assert "judge_feedback" not in step


# ---------------------------------------------------------------------------
# dispatch consumes judge_feedback and clears it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_injects_and_clears_judge_feedback(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    calls: list = []
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch(["agent:main:subagent:child-9"], calls),
    )
    tools = _tools()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION,
        flow_id="flow-1",
        description="feedback probe",
        initial_state={
            "steps": [
                {
                    "step_id": "step-1",
                    "task": "write report",
                    "depends_on": [],
                    "status": str(StepStatus.READY),
                    "retry_count": 0,
                    "judge_feedback": "emit the PASS token",
                }
            ]
        },
    )

    out = await tool_coroutine(tools["taskflow_dispatch"])(
        flow_id="flow-1", step_ids=["step-1"], session_id=_SESSION
    )
    assert "Error" not in out, out

    assert len(calls) == 1
    assert "## Previous Attempt Feedback" in calls[0]
    assert "emit the PASS token" in calls[0]

    step = (await _flow("flow-1"))["state"]["steps"][0]
    assert step["status"] == StepStatus.DISPATCHED
    assert "judge_feedback" not in step


# ---------------------------------------------------------------------------
# Missing verdict (judge outage) must not masquerade as PASS
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_verdict_blocks_and_keeps_dependents_locked(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    """Default: judge outage -> BLOCKED, never DONE -> no dependent unlock."""
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    _seed_verdict(seed_child_verdict, verdict=None, reason="judge error (outage): timeout")
    tools = _tools()
    await _create_dispatched(tools, "flow-1")
    await tool_coroutine(tools["taskflow_run_task"])(
        flow_id="flow-1", task="dependent", depends_on=["step-1"], session_id=_SESSION
    )

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="unverified result",
    )

    assert "judge: BLOCKED (unverified, judge outage)" in out, out
    assert "unlocked=[]" in out, out  # no dependent was unlocked
    flow = await _flow("flow-1")
    assert flow["state"]["steps"][0]["status"] == StepStatus.BLOCKED
    assert "unverified" in flow["state"]["steps"][0].get("block_reason", "")
    assert flow["state"]["steps"][1]["status"] == StepStatus.BLOCKED


@pytest.mark.asyncio
async def test_missing_verdict_fails_open_when_configured(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, seed_child_verdict
):
    """Legacy fail-open is preserved when explicitly opted in via config."""
    monkeypatch.setattr(
        dispatch_module,
        "dispatch_child",
        _key_dispatch([_CHILD_1]),
    )
    _seed_verdict(seed_child_verdict, verdict=None, reason="judge error (outage): timeout")
    monkeypatch.setitem(resume_module.COMPLETION_JUDGE, "on_judge_error", "pass")
    tools = _tools()
    await _create_dispatched(tools, "flow-1")

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key=_CHILD_1,
        result="unverified result",
    )

    assert "judge: PASS (fail-open, judge unavailable)" in out, out
    step = (await _flow("flow-1"))["state"]["steps"][0]
    assert step["status"] == StepStatus.DONE
