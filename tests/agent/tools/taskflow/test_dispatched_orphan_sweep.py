"""Dead DISPATCHED step sweep for completion coalescing crash recovery."""

from __future__ import annotations

import time

import pytest

from agent.tools.taskflow.registry import store_sqlite
from agent.tools.subagent.registry import memory as run_memory
from agent.tools.subagent.registry import sweeper
from agent.tools.subagent.types.registry import (
    ExecutionState,
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)

pytestmark = [pytest.mark.unit]

_SESSION = "sess-dispatched-sweep"


def _run(child_key: str, *, status: ExecutionStatus, ended_age_s: float | None = None):
    return SubagentRunRecord(
        run_id=f"run-{child_key}",
        child_session_key=child_key,
        requester_session_key=f"agent:main:session:{_SESSION}",
        task="dead child",
        execution=ExecutionState(
            status=status,
            started_at=time.monotonic() - 1000.0 if ended_age_s is not None else None,
            ended_at=time.monotonic() - ended_age_s if ended_age_s is not None else None,
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
        ),
    )


async def _seed_flow(child_key: str, *, status: str = "dispatched") -> None:
    await store_sqlite.create_flow(
        "flow-dispatched",
        {
            "description": "dead step",
            "steps": [
                {
                    "step_id": "step-1",
                    "task": "work",
                    "status": status,
                    "child_session_key": child_key,
                }
            ],
            "results": [],
        },
        session_id=_SESSION,
    )


@pytest.fixture(autouse=True)
def _clean_memory():
    run_memory.clear()
    yield
    run_memory.clear()


@pytest.mark.asyncio
async def test_dead_dispatched_step_fails_after_grace(isolated_db, monkeypatch):
    child_key = "agent:main:subagent:dead-1"
    await _seed_flow(child_key)
    run_memory.set_run(_run(child_key, status=ExecutionStatus.TERMINAL, ended_age_s=600.0))

    failed = await sweeper._fail_dead_dispatched_steps()

    assert failed == 1
    flow = await store_sqlite.get_flow("flow-dispatched", _SESSION)
    assert flow is not None
    step = flow["state"]["steps"][0]
    assert step["status"] == "failed"
    assert step["fail_reason"] == "child_dead_after_grace"


@pytest.mark.asyncio
async def test_live_dispatched_step_is_kept(isolated_db):
    child_key = "agent:main:subagent:live-1"
    await _seed_flow(child_key)
    run_memory.set_run(_run(child_key, status=ExecutionStatus.RUNNING))

    failed = await sweeper._fail_dead_dispatched_steps()

    assert failed == 0
    flow = await store_sqlite.get_flow("flow-dispatched", _SESSION)
    assert flow["state"]["steps"][0]["status"] == "dispatched"


@pytest.mark.asyncio
async def test_recently_ended_child_waits_for_grace(isolated_db):
    child_key = "agent:main:subagent:recent-1"
    await _seed_flow(child_key)
    run_memory.set_run(_run(child_key, status=ExecutionStatus.TERMINAL, ended_age_s=30.0))

    failed = await sweeper._fail_dead_dispatched_steps()

    assert failed == 0
    flow = await store_sqlite.get_flow("flow-dispatched", _SESSION)
    assert flow["state"]["steps"][0]["status"] == "dispatched"


@pytest.mark.asyncio
async def test_unknown_child_run_is_left_alone(isolated_db):
    child_key = "agent:main:subagent:unknown-1"
    await _seed_flow(child_key)

    failed = await sweeper._fail_dead_dispatched_steps()

    assert failed == 0
    flow = await store_sqlite.get_flow("flow-dispatched", _SESSION)
    assert flow["state"]["steps"][0]["status"] == "dispatched"
