"""Resume injects the child's OWN stored result (2026-11-24 DeepSWE defect).

The parent only ever sees a ~4k delivery carrier of a long child report, so a
resume that requires the caller to retype the result invites a short summary in
its place. These tests pin the contract:

* omitting ``result`` injects ``completion.result_text``;
* a materially shorter caller-supplied result is refused while the child is
  recorded successful (``force_result`` submits a deliberate summary);
* a child that is not TERMINAL cannot be resumed (``force_result`` overrides).
"""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

import json
import time

import pytest

from agent.tools.subagent.registry import memory as run_memory
from agent.tools.subagent.spawn.completion_judge import CompletionVerdict
from agent.tools.subagent.types.registry import (
    CompletionState,
    ExecutionState,
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)
from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools.taskflow_create import taskflow_create
from agent.tools.taskflow.tools.taskflow_resume import taskflow_resume

pytestmark = [pytest.mark.unit]

_SESSION = "sess-resume-source"
_LONG = "verified report line\n" * 200  # ~4,200 chars: far above the summary guard


def _run_key(tag: str) -> str:
    return f"agent:main:subagent:resume-src-{tag}"


def _record(
    tag: str,
    *,
    status: ExecutionStatus,
    result_text: str | None,
    outcome: RunOutcomeStatus | None = None,
    started_at: float | None = None,
    judge_verdict: str | None = None,
    judge_feedback: str | None = None,
) -> SubagentRunRecord:
    return SubagentRunRecord(
        run_id=f"run-{tag}",
        child_session_key=_run_key(tag),
        requester_session_key="agent:main:session:" + _SESSION,
        task="research",
        execution=ExecutionState(
            status=status,
            started_at=started_at if started_at is not None else time.monotonic(),
            outcome=RunOutcome(status=outcome) if outcome is not None else None,
        ),
        completion=CompletionState(
            required=True,
            result_text=result_text,
            judge_verdict=judge_verdict,
            judge_feedback=judge_feedback,
        ),
    )


async def _seed_flow(
    flow_id: str,
    child_key: str,
    *,
    judge_criteria: str = "",
    response_schema: dict | None = None,
) -> None:
    step = {
        "step_id": "step-1",
        "task": "investigate",
        "depends_on": [],
        "status": "dispatched",
        "child_session_key": child_key,
    }
    if judge_criteria:
        step["judge_criteria"] = judge_criteria
    if response_schema is not None:
        step["response_schema"] = response_schema
    out = await tool_coroutine(taskflow_create)(
        session_id=_SESSION,
        flow_id=flow_id,
        description="resume source probe",
        initial_state={"steps": [step]},
    )
    assert "Error" not in out, out


async def _step_status(flow_id: str) -> str:
    flow = await store_sqlite.get_flow(flow_id, _SESSION)
    assert flow is not None
    return str(((flow["state"] or {}).get("steps") or [{}])[0].get("status"))


async def _results(flow_id: str) -> list[dict]:
    flow = await store_sqlite.get_flow(flow_id, _SESSION)
    assert flow is not None
    return list((flow["state"] or {}).get("results") or [])


@pytest.fixture()
def run_registry():
    """Insert run records into the process registry and remove them afterwards."""
    created: list[str] = []

    def _add(record: SubagentRunRecord) -> SubagentRunRecord:
        run_memory.set_run(record)
        created.append(record.run_id)
        return record

    yield _add
    for run_id in created:
        run_memory.delete(run_id)


@pytest.mark.asyncio
async def test_an_omitted_result_injects_the_childs_stored_text(isolated_db, run_registry):
    key = _run_key("stored")
    run_registry(_record("stored", status=ExecutionStatus.TERMINAL, result_text=_LONG))
    await _seed_flow("flow-src-stored", key)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION, flow_id="flow-src-stored", child_session_key=key
    )

    assert "Error" not in out, out
    assert "result_source=child_completion" in out
    results = await _results("flow-src-stored")
    assert len(results) == 1 and results[0]["result"] == _LONG


@pytest.mark.asyncio
async def test_a_short_caller_summary_is_refused(isolated_db, run_registry):
    key = _run_key("summary")
    run_registry(_record("summary", status=ExecutionStatus.TERMINAL, result_text=_LONG))
    await _seed_flow("flow-src-summary", key)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-summary",
        child_session_key=key,
        result="Investigation done: the choke point is consumeBodyStream.",
        step_outcome="success",
    )

    assert out.startswith("Error:")
    assert "already stored" in out
    assert await _results("flow-src-summary") == []


@pytest.mark.asyncio
async def test_a_partial_summary_is_refused_too(isolated_db, run_registry):
    """`partial` is success-shaped: a summary must not slip through under it."""
    key = _run_key("partial")
    run_registry(_record("partial", status=ExecutionStatus.TERMINAL, result_text=_LONG))
    await _seed_flow("flow-src-partial", key)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-partial",
        child_session_key=key,
        result="partial summary",
        step_outcome="partial",
    )

    assert out.startswith("Error:")
    assert await _results("flow-src-partial") == []


@pytest.mark.asyncio
async def test_a_declared_failure_may_carry_the_callers_own_note(isolated_db, run_registry):
    key = _run_key("failed-note")
    run_registry(_record("failed-note", status=ExecutionStatus.TERMINAL, result_text=_LONG))
    await _seed_flow("flow-src-failed-note", key)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-failed-note",
        child_session_key=key,
        result="the child produced an unusable dump",
        step_outcome="failure",
    )

    assert "Error" not in out, out
    results = await _results("flow-src-failed-note")
    assert results and results[0]["result"] == "the child produced an unusable dump"


@pytest.mark.asyncio
async def test_force_result_accepts_a_deliberate_summary(isolated_db, run_registry):
    key = _run_key("forced")
    run_registry(_record("forced", status=ExecutionStatus.TERMINAL, result_text=_LONG))
    await _seed_flow("flow-src-forced", key)
    summary = "Deliberate summary."

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-forced",
        child_session_key=key,
        result=summary,
        force_result=True,
    )

    assert "Error" not in out, out
    assert "result_source=caller" in out
    results = await _results("flow-src-forced")
    assert results and results[0]["result"] == summary


@pytest.mark.asyncio
async def test_a_running_child_cannot_be_resumed(isolated_db, run_registry):
    key = _run_key("running")
    run_registry(
        _record(
            "running",
            status=ExecutionStatus.RUNNING,
            result_text=None,
            started_at=time.monotonic() - 36.0,
        )
    )
    await _seed_flow("flow-src-running", key)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-running",
        child_session_key=key,
        result="speaking for a live child",
    )

    assert out.startswith("Error:")
    assert "still running" in out and "force_result=true" in out
    assert await _results("flow-src-running") == []


@pytest.mark.asyncio
async def test_force_result_resumes_a_running_child(isolated_db, run_registry):
    key = _run_key("running-forced")
    run_registry(_record("running-forced", status=ExecutionStatus.RUNNING, result_text=None))
    await _seed_flow("flow-src-running-forced", key)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-running-forced",
        child_session_key=key,
        result="explicit override",
        force_result=True,
    )

    assert "Error" not in out, out
    assert len(await _results("flow-src-running-forced")) == 1


@pytest.mark.asyncio
async def test_no_run_record_keeps_the_legacy_path(isolated_db):
    """A child the registry does not know (old tests / delivery paths) is unchanged."""
    key = _run_key("unknown")
    await _seed_flow("flow-src-unknown", key)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-unknown",
        child_session_key=key,
        result="caller text",
    )

    assert "Error" not in out, out
    results = await _results("flow-src-unknown")
    assert results and results[0]["result"] == "caller text"


@pytest.mark.asyncio
async def test_redeclaring_the_same_result_as_success_rejudges_it(isolated_db, run_registry):
    """The delivery auto-resume records the stored text as BLOCKED; the agent must
    be able to re-declare that SAME text as a success so its verdict is consumed."""
    key = _run_key("redeclare")
    run_registry(
        _record(
            "redeclare",
            status=ExecutionStatus.TERMINAL,
            result_text=_LONG,
            outcome=RunOutcomeStatus.BUDGET_EXHAUSTED,
            judge_verdict=CompletionVerdict.DONE.value,
            judge_feedback="full report judged",
        )
    )
    await _seed_flow("flow-src-redeclare", key, judge_criteria="the full report")
    blocked = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-redeclare",
        child_session_key=key,
        result=_LONG,
        step_outcome="blocked",
    )
    assert "Error" not in blocked, blocked
    assert await _step_status("flow-src-redeclare") == "blocked"

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION, flow_id="flow-src-redeclare", child_session_key=key
    )

    assert "already resumed" not in out, out
    assert "judge: PASS full report judged" in out, out
    assert await _step_status("flow-src-redeclare") == "done"


_SCHEMA = {
    "type": "object",
    "properties": {"status": {"type": "string"}, "count": {"type": "integer"}},
    "required": ["status", "count"],
    "additionalProperties": False,
}


@pytest.mark.asyncio
async def test_a_schema_step_does_not_default_to_the_stored_prose(isolated_db, run_registry):
    """A schema-bound step keeps its structured contract: no prose injection."""
    key = _run_key("schema-null")
    run_registry(_record("schema-null", status=ExecutionStatus.TERMINAL, result_text=_LONG))
    await _seed_flow("flow-src-schema-null", key, response_schema=_SCHEMA)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION, flow_id="flow-src-schema-null", child_session_key=key
    )

    assert "Error" not in out, out
    results = await _results("flow-src-schema-null")
    assert results and results[0]["result"] == "", "the prose must NOT be injected"
    assert results[0].get("schema_validated") is False


@pytest.mark.asyncio
async def test_a_schema_step_accepts_a_short_valid_json_beside_a_long_stored_text(
    isolated_db, run_registry
):
    """The summary guard must not refuse a schema payload that is legitimately short."""
    key = _run_key("schema-json")
    run_registry(_record("schema-json", status=ExecutionStatus.TERMINAL, result_text=_LONG))
    await _seed_flow("flow-src-schema-json", key, response_schema=_SCHEMA)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-schema-json",
        child_session_key=key,
        result=json.dumps({"status": "ok", "count": 3}),
        step_outcome="success",
    )

    assert "Error" not in out, out
    results = await _results("flow-src-schema-json")
    assert results and results[0]["schema_validated"] is True
    assert await _step_status("flow-src-schema-json") == "done"


@pytest.mark.asyncio
async def test_a_declared_failure_skips_schema_validation(isolated_db, run_registry):
    """An explicitly failed child has no structured result; its outcome must not
    be overwritten by a misleading 'result is not JSON' schema contradiction."""
    key = _run_key("schema-failure")
    run_registry(_record("schema-failure", status=ExecutionStatus.TERMINAL, result_text=""))
    await _seed_flow("flow-src-schema-failure", key, response_schema=_SCHEMA)

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-src-schema-failure",
        child_session_key=key,
        result="",
        step_outcome="failure",
    )

    assert "Error" not in out, out
    assert "declared by the caller" in out, out
    results = await _results("flow-src-schema-failure")
    assert results and results[0]["result"] == ""
    assert results[0].get("schema_validated") is None
    assert await _step_status("flow-src-schema-failure") == "failed"


@pytest.mark.asyncio
async def test_a_failed_schema_step_recovers_with_a_valid_resume(isolated_db):
    schema = {
        "type": "object",
        "properties": {"status": {"type": "string"}},
        "required": ["status"],
        "additionalProperties": False,
    }
    key = _run_key("recover")
    await _seed_flow("flow-recover", key, response_schema=schema)
    flow = await store_sqlite.get_flow("flow-recover", _SESSION)
    assert flow is not None
    state = dict(flow["state"])
    state["steps"][0]["status"] = "failed"
    state["steps"][0]["fail_reason"] = "response_schema not satisfied: old error"
    await store_sqlite.update_flow(
        "flow-recover", flow["expected_revision"], session_id=_SESSION, state=state
    )

    out = await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-recover",
        child_session_key=key,
        structured_result={"status": "ok"},
    )

    assert "Error" not in out, out
    assert await _step_status("flow-recover") == "done"
    results = await _results("flow-recover")
    assert results and results[-1]["schema_validated"] is True


@pytest.mark.asyncio
async def test_a_repeated_invalid_resume_preserves_the_failed_reason(isolated_db):
    schema = {
        "type": "object",
        "properties": {"status": {"type": "string"}},
        "required": ["status"],
        "additionalProperties": False,
    }
    key = _run_key("preserve-reason")
    await _seed_flow("flow-preserve", key, response_schema=schema)
    flow = await store_sqlite.get_flow("flow-preserve", _SESSION)
    assert flow is not None
    state = dict(flow["state"])
    state["steps"][0]["status"] = "failed"
    state["steps"][0]["fail_reason"] = "original failure"
    await store_sqlite.update_flow(
        "flow-preserve", flow["expected_revision"], session_id=_SESSION, state=state
    )

    await tool_coroutine(taskflow_resume)(
        session_id=_SESSION,
        flow_id="flow-preserve",
        child_session_key=key,
        result="not json",
        step_outcome="success",
    )

    flow = await store_sqlite.get_flow("flow-preserve", _SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["status"] == "failed"
    assert flow["state"]["steps"][0]["fail_reason"] == "original failure"
