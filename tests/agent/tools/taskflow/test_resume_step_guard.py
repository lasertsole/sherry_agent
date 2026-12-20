"""Resume with an explicit step_id: validate it instead of dropping it.

The lookup matched only ``child_session_key``, so a resume naming an
undispatched step injected an orphan result with ``step_id=None`` while the
step stayed ready — a silent no-op the caller could not detect.
"""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

import importlib

import pytest

from agent.tools.taskflow.config import StepStatus
from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools._shared import new_step

resume_mod = importlib.import_module("agent.tools.taskflow.tools.taskflow_resume")

_SESSION = "sess-resume-guard"

pytestmark = [pytest.mark.unit]


async def _seed(flow_id: str, steps: list[dict]) -> None:
    await store_sqlite.create_flow(
        flow_id,
        {"description": "goal", "steps": steps, "results": []},
        session_id=_SESSION,
    )


@pytest.mark.asyncio
async def test_resume_with_an_undispatched_step_id_is_refused(isolated_db):
    await _seed("f-ready", [new_step("s1", "do it")])

    out = await tool_coroutine(resume_mod.taskflow_resume)(
        flow_id="f-ready", step_id="s1", result="done", session_id=_SESSION
    )

    assert "has not been dispatched" in out
    flow = await store_sqlite.get_flow("f-ready", _SESSION)
    assert flow is not None
    assert flow["state"]["results"] == []
    assert flow["state"]["steps"][0]["status"] == StepStatus.READY.value


@pytest.mark.asyncio
async def test_resume_with_an_unknown_step_id_is_refused(isolated_db):
    await _seed("f-unknown", [new_step("s1", "do it", status=StepStatus.DISPATCHED)])

    out = await tool_coroutine(resume_mod.taskflow_resume)(
        flow_id="f-unknown", step_id="nope", result="done", session_id=_SESSION
    )

    assert "does not exist" in out


@pytest.mark.asyncio
async def test_resume_with_a_mismatched_child_key_is_refused(isolated_db):
    dispatched = new_step("s1", "do it", status=StepStatus.DISPATCHED)
    dispatched["child_session_key"] = "agent:main:subagent:child-1"
    await _seed("f-mismatch", [dispatched])

    out = await tool_coroutine(resume_mod.taskflow_resume)(
        flow_id="f-mismatch",
        step_id="s1",
        child_session_key="agent:main:subagent:child-2",
        result="done",
        session_id=_SESSION,
    )

    assert "is dispatched to child" in out
    assert "child-1" in out and "child-2" in out


@pytest.mark.asyncio
async def test_resume_with_a_dispatched_step_id_is_accepted(isolated_db):
    await _seed("f-ok", [new_step("s1", "do it", status=StepStatus.DISPATCHED)])

    out = await tool_coroutine(resume_mod.taskflow_resume)(
        flow_id="f-ok", step_id="s1", result="done", session_id=_SESSION
    )

    assert "Error" not in out, out
    flow = await store_sqlite.get_flow("f-ok", _SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["status"] == StepStatus.DONE.value
