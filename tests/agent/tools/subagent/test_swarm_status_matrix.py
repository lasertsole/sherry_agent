"""Event matrix for SwarmRunState."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.subagent.registry import memory
from agent.tools.subagent.swarm import collector
from agent.tools.subagent.types.registry import (
    ExecutionState,
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)
from agent.tools.subagent.types.swarm import (
    SwarmGroupConfig,
    SwarmRunState,
)

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = [state.value for state in SwarmRunState]
EVENTS = ("activate", "complete_ok", "complete_error")


def _seed(run_id: str, group_id: str, status: str) -> None:
    collector.configure_swarm_group(
        SwarmGroupConfig(group_id=group_id, max_concurrent=4, max_children_per_group=4)
    )
    memory.set_run(
        SubagentRunRecord(
            run_id=run_id,
            child_session_key=f"child-{run_id}",
            requester_session_key="parent",
            task="task",
            swarm_group_id=group_id,
            swarm_run_state=SwarmRunState(status),
            execution=ExecutionState(status=ExecutionStatus.RUNNING),
        )
    )


def _expected(status: str, event: str) -> str:
    if event == "activate":
        return "active" if status == "reserved" else status
    if event == "complete_ok":
        return "completed"
    return "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "event"), product(STATES, EVENTS))
async def test_swarm_event_matrix(status, event, monkeypatch, matrix_recorder):
    run_id = f"swarm-{status}-{event}"
    group_id = f"group-{status}-{event}"
    _seed(run_id, group_id, status)
    monkeypatch.setattr(
        "agent.tools.subagent.registry.run_manager.store_sqlite.upsert_run_sync",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(collector, "_on_swarm_run_started", lambda *_args, **_kwargs: _noop())
    if event == "activate":
        moved = await collector.activate_swarm_run(run_id, budget_checked=True)
    else:
        outcome_status = RunOutcomeStatus.OK if event == "complete_ok" else RunOutcomeStatus.ERROR
        moved = await collector.complete_swarm_run(
            run_id, RunOutcome(status=outcome_status), "done"
        )
    assert moved is not None
    observed = str(moved.swarm_run_state)
    assert observed == _expected(status, event)
    matrix_recorder.record_state("SwarmRunState", status)
    matrix_recorder.record(
        "SwarmRunState",
        status,
        observed,
        event=event,
        accepted=observed != status,
    )


async def _noop() -> None:
    return None


def test_event_matrix_is_complete(matrix_recorder):
    matrix_recorder.assert_covered(
        "SwarmRunState",
        expected_states=STATES,
        expected_events=[
            (status, event, _expected(status, event)) for status, event in product(STATES, EVENTS)
        ],
    )
