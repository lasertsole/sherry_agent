"""S x S / S^3 matrices for both StepStatus guards."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.taskflow.config import StepStatus
from agent.tools.taskflow.step_state import (
    _ALLOWED_TRANSITIONS,
    InvalidStepTransitionError,
    set_step_status,
)
from agent.tools.taskflow.tools.taskflow_update_steps import _merge_steps

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = [status.value for status in StepStatus]


def _central_allowed(frm: str, to: str) -> bool:
    return frm == to or to in _ALLOWED_TRANSITIONS.get(frm, ())


def _merge_allowed(frm: str, to: str) -> bool:
    if frm == StepStatus.BLOCKED.value or frm == StepStatus.READY.value:
        return to in (StepStatus.READY.value, StepStatus.BLOCKED.value)
    if frm == StepStatus.DISPATCHED.value:
        return to != StepStatus.READY.value and to != StepStatus.BLOCKED.value
    if frm == StepStatus.DONE.value:
        return to == StepStatus.DONE.value
    structural = (StepStatus.READY.value, StepStatus.BLOCKED.value)
    if frm in (
        StepStatus.SKIPPED.value,
        StepStatus.FAILED.value,
        StepStatus.CANCELLED.value,
    ):
        return to in structural
    return False


def _seed_step(status: str) -> dict:
    return {
        "step_id": "s1",
        "task": "task",
        "depends_on": [],
        "status": status,
        "child_session_key": "child-1",
        "dispatched_at": 1.0,
    }


@pytest.mark.parametrize(("frm", "to"), product(STATES, repeat=2))
def test_central_guard_transition_matrix(frm, to, matrix_recorder):
    step = _seed_step(frm)
    allowed = _central_allowed(frm, to)
    if allowed:
        set_step_status(step, StepStatus(to))
        assert step["status"] == to
    else:
        with pytest.raises(InvalidStepTransitionError):
            set_step_status(step, StepStatus(to))
    matrix_recorder.record(
        "StepStatus", frm, to, lane="central", accepted=allowed, event="set_status"
    )


@pytest.mark.parametrize(("s0", "s1", "s2"), product(STATES, repeat=3))
def test_central_guard_pair_matrix(s0, s1, s2, matrix_recorder):
    step = _seed_step(s1)
    allowed = _central_allowed(s1, s2)
    if allowed:
        set_step_status(step, StepStatus(s2))
    else:
        with pytest.raises(InvalidStepTransitionError):
            set_step_status(step, StepStatus(s2))
    matrix_recorder.record(
        "StepStatus", s1, s2, previous=s0, lane="central", accepted=allowed, event="set_status"
    )


@pytest.mark.parametrize(("frm", "to"), product(STATES, repeat=2))
def test_update_steps_guard_transition_matrix(frm, to, matrix_recorder):
    existing = [_seed_step(frm)]
    incoming = [_seed_step(to)]
    merged, error = _merge_steps(existing, incoming)
    allowed = _merge_allowed(frm, to)
    assert (error is None) is allowed
    if allowed:
        assert merged is not None and merged[0]["status"] == to
    matrix_recorder.record(
        "StepStatus", frm, to, lane="update_steps", accepted=allowed, event="merge_steps"
    )


@pytest.mark.parametrize(("s0", "s1", "s2"), product(STATES, repeat=3))
def test_update_steps_guard_pair_matrix(s0, s1, s2, matrix_recorder):
    existing = [_seed_step(s1)]
    incoming = [_seed_step(s2)]
    merged, error = _merge_steps(existing, incoming)
    allowed = _merge_allowed(s1, s2)
    assert (error is None) is allowed
    if allowed:
        assert merged is not None and merged[0]["status"] == s2
    matrix_recorder.record(
        "StepStatus",
        s1,
        s2,
        previous=s0,
        lane="update_steps",
        accepted=allowed,
        event="merge_steps",
    )


def test_matrix_is_exhaustive(matrix_recorder):
    expected = list(product(STATES, repeat=2))
    expected_pairs = list(product(STATES, repeat=3))
    lane_events = {"central": "set_status", "update_steps": "merge_steps"}
    for lane in ("central", "update_steps"):
        matrix_recorder.assert_covered(
            "StepStatus",
            expected_states=STATES,
            expected_transitions=expected,
            expected_pairs=expected_pairs,
            expected_events=[(frm, lane_events[lane], to) for frm, to in expected],
            lane=lane,
        )
