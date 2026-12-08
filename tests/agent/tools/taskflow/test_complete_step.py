"""``taskflow(action="complete_step")``: the MAIN session attests a READY step.

Covers the deadlock the GIC/Anon runs exposed: on a host where children cannot
execute, the agent does the work itself but the DAG only accepted completion
through ``resume`` (a dispatched child), so a READY step could never become
DONE. The action records the main executor, keeps the schema gate, unlocks
dependents only on success, and leaves the flow's finish gates untouched.
"""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

from pathlib import Path

import pytest

from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools.taskflow_complete_step import taskflow_complete_step

pytestmark = [pytest.mark.unit]

SESSION = "sess-complete"
_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "detail": {"type": "string"}},
    "required": ["ok"],
    "additionalProperties": False,
}


def _state(*, schema: dict | None = None) -> dict:
    first = {"step_id": "step-1", "task": "do the work", "status": "ready", "depends_on": []}
    if schema is not None:
        first["response_schema"] = schema
    return {
        "description": "main completes a step",
        "steps": [
            first,
            {
                "step_id": "step-2",
                "task": "verify it",
                "status": "blocked",
                "depends_on": ["step-1"],
            },
        ],
        "results": [],
    }


async def _create(flow_id: str = "flow-complete", *, schema: dict | None = None) -> dict:
    return await store_sqlite.create_flow(flow_id, _state(schema=schema), session_id=SESSION)


async def _call(**kwargs):
    return await tool_coroutine(taskflow_complete_step)(session_id=SESSION, **kwargs)


async def _steps(flow_id: str = "flow-complete") -> list[dict]:
    flow = await store_sqlite.get_flow(flow_id, SESSION)
    assert flow is not None
    return list((flow.get("state") or {}).get("steps") or [])


@pytest.mark.asyncio
async def test_completes_ready_step_unlocks_dependents_and_records_result(isolated_db: Path):
    await _create()

    out = await _call(
        flow_id="flow-complete",
        step_id="step-1",
        result="wrote app/pages/index.vue and ran the unit suite (220/220)",
    )

    assert "step_id=step-1" in out
    assert "status=done" in out
    assert "unlocked: step-2" in out

    steps = {step["step_id"]: step for step in await _steps()}
    assert steps["step-1"]["status"] == "done"
    assert steps["step-1"]["executor"] == "main"
    assert steps["step-1"]["completed_by"] == "main"
    assert steps["step-2"]["status"] == "ready"

    flow = await store_sqlite.get_flow("flow-complete", SESSION)
    assert flow is not None
    results = (flow.get("state") or {}).get("results") or []
    assert len(results) == 1
    assert results[0]["step_id"] == "step-1"
    assert results[0]["executor"] == "main"
    assert results[0]["step_outcome"] == "success"


@pytest.mark.asyncio
async def test_a_second_completion_is_idempotent(isolated_db: Path):
    await _create()
    await _call(flow_id="flow-complete", step_id="step-1", result="done once")

    again = await _call(flow_id="flow-complete", step_id="step-1", result="done twice")

    assert "already done" in again
    flow = await store_sqlite.get_flow("flow-complete", SESSION)
    assert flow is not None
    assert len((flow.get("state") or {}).get("results") or []) == 1


@pytest.mark.asyncio
async def test_a_dispatched_step_is_refused_with_the_resume_hint(isolated_db: Path):
    await _create()
    # Dispatch step-1 through the store (the tool seams are covered elsewhere).
    flow = await store_sqlite.get_flow("flow-complete", SESSION)
    assert flow is not None
    state = dict(flow["state"])
    steps = list(state["steps"])
    steps[0]["status"] = "dispatched"
    steps[0]["child_session_key"] = "agent:main:subagent:child-1"
    state["steps"] = steps
    await store_sqlite.update_flow(
        "flow-complete",
        flow["expected_revision"],
        session_id=SESSION,
        state=state,
    )

    out = await _call(flow_id="flow-complete", step_id="step-1", result="main did it anyway")

    assert "dispatched" in out
    assert "resume" in out
    assert {step["step_id"]: step["status"] for step in await _steps()}["step-1"] == "dispatched"


@pytest.mark.asyncio
async def test_a_blocked_step_is_refused(isolated_db: Path):
    await _create()

    out = await _call(flow_id="flow-complete", step_id="step-2", result="tried early")

    assert "is blocked" in out
    steps = {step["step_id"]: step["status"] for step in await _steps()}
    assert steps["step-2"] == "blocked"


@pytest.mark.asyncio
async def test_a_schema_step_refuses_a_non_matching_result_without_writing(isolated_db: Path):
    await _create(schema=_SCHEMA)

    bad = await _call(flow_id="flow-complete", step_id="step-1", result="plain prose, not JSON")

    assert bad.startswith("Error:")
    assert "response_schema" in bad
    steps = {step["step_id"]: step["status"] for step in await _steps()}
    assert steps["step-1"] == "ready"
    flow = await store_sqlite.get_flow("flow-complete", SESSION)
    assert flow is not None
    assert (flow.get("state") or {}).get("results") == []

    good = await _call(
        flow_id="flow-complete",
        step_id="step-1",
        result='{"ok": true, "detail": "suite green"}',
    )

    assert "status=done" in good
    assert "schema_validated=True" in good
    flow = await store_sqlite.get_flow("flow-complete", SESSION)
    assert flow is not None
    record = ((flow.get("state") or {}).get("results") or [])[0]
    assert record["schema_validated"] is True
    assert record["structured_result"] == {"ok": True, "detail": "suite green"}


@pytest.mark.asyncio
async def test_structured_result_is_validated_instead_of_the_text(isolated_db: Path):
    await _create(schema=_SCHEMA)

    out = await _call(
        flow_id="flow-complete",
        step_id="step-1",
        result="see the structured payload",
        structured_result={"ok": True},
    )

    assert "status=done" in out


@pytest.mark.asyncio
async def test_a_declared_failure_fails_the_step_and_keeps_dependents_blocked(isolated_db: Path):
    await _create()

    out = await _call(
        flow_id="flow-complete",
        step_id="step-1",
        result="the host has no OS sandbox backend, so the child could not run the suite",
        step_outcome="failure",
    )

    assert "status=failed" in out
    assert "unlocked: (none)" in out
    steps = {step["step_id"]: step["status"] for step in await _steps()}
    assert steps["step-1"] == "failed"
    assert steps["step-2"] == "blocked"


@pytest.mark.asyncio
async def test_waiting_flow_returns_to_running(isolated_db: Path):
    await _create()
    flow = await store_sqlite.get_flow("flow-complete", SESSION)
    assert flow is not None
    await store_sqlite.update_flow(
        "flow-complete",
        flow["expected_revision"],
        session_id=SESSION,
        state=flow["state"],
        status="waiting",
        wait={"reason": "child"},
    )

    await _call(flow_id="flow-complete", step_id="step-1", result="done by main")

    updated = await store_sqlite.get_flow("flow-complete", SESSION)
    assert updated is not None
    assert updated["status"] == "running"
