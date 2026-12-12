"""Event matrix for subagent ExecutionStatus."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.subagent.registry import memory, run_manager
from agent.tools.subagent.types.registry import (
    ExecutionState,
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = [status.value for status in ExecutionStatus]
EVENTS = ("start", "pause", "complete", "steer")


def _seed(run_id: str, status: str) -> None:
    memory.set_run(
        SubagentRunRecord(
            run_id=run_id,
            child_session_key=f"child-{run_id}",
            requester_session_key="parent",
            task="task",
            execution=ExecutionState(status=ExecutionStatus(status)),
        )
    )


def _drive(monkeypatch, run_id: str, event: str, status: str) -> str:
    monkeypatch.setattr(
        "agent.tools.subagent.registry.run_manager.store_sqlite.upsert_run_sync",
        lambda *_args, **_kwargs: None,
    )
    if event == "start":
        moved = run_manager.mark_run_running(run_id)
    elif event == "pause":
        moved = run_manager.mark_run_paused_after_yield(run_id)
    elif event == "complete":
        moved = run_manager.complete_run(run_id, RunOutcome(status=RunOutcomeStatus.OK), "done")
    else:
        moved = run_manager.replace_run_after_steer(run_id, "new task")
    assert moved is not None
    return moved.execution.status.value


def _expected(status: str, event: str) -> str:
    if event == "start":
        return "running" if status in ("pending", "interrupted") else status
    if event in ("pause", "steer"):
        return "interrupted"
    return "terminal" if status != "terminal" else "terminal"


@pytest.mark.parametrize(("status", "event"), product(STATES, EVENTS))
def test_execution_event_matrix(status, event, monkeypatch, matrix_recorder):
    run_id = f"run-{status}-{event}"
    _seed(run_id, status)
    observed = _drive(monkeypatch, run_id, event, status)
    expected = _expected(status, event)
    assert observed == expected
    matrix_recorder.record_state("ExecutionStatus", status)
    matrix_recorder.record(
        "ExecutionStatus",
        status,
        observed,
        event=event,
        accepted=observed != status,
    )


def test_event_matrix_is_complete(matrix_recorder):
    matrix_recorder.assert_covered(
        "ExecutionStatus",
        expected_states=STATES,
        expected_events=[
            (status, event, _expected(status, event)) for status, event in product(STATES, EVENTS)
        ],
    )
