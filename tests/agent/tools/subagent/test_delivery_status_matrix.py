"""S x S / S^3 matrices for DeliveryStatus."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.subagent.registry.delivery_state import (
    _ALLOWED_TRANSITIONS,
    InvalidDeliveryTransitionError,
    transition_delivery,
)
from agent.tools.subagent.types.registry import DeliveryStatus, SubagentRunRecord

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = [status.value for status in DeliveryStatus]


def _run(status: str) -> SubagentRunRecord:
    run = SubagentRunRecord(
        run_id="run-matrix",
        child_session_key="child",
        requester_session_key="requester",
        task="task",
    )
    run.delivery.status = DeliveryStatus(status)
    return run


def _allowed(frm: str, to: str) -> bool:
    return frm == to or DeliveryStatus(to) in _ALLOWED_TRANSITIONS[DeliveryStatus(frm)]


@pytest.mark.parametrize(("frm", "to"), product(STATES, repeat=2))
def test_transition_matrix(frm, to, matrix_recorder):
    run = _run(frm)
    allowed = _allowed(frm, to)
    if allowed:
        moved = transition_delivery(run, DeliveryStatus(to))
        assert moved.delivery.status.value == to
    else:
        with pytest.raises(InvalidDeliveryTransitionError):
            transition_delivery(run, DeliveryStatus(to))
    matrix_recorder.record("DeliveryStatus", frm, to, accepted=allowed, event="transition_delivery")


@pytest.mark.parametrize(("s0", "s1", "s2"), product(STATES, repeat=3))
def test_pair_matrix(s0, s1, s2, matrix_recorder):
    run = _seed(s1)
    allowed = _allowed(s1, s2)
    if allowed:
        moved = transition_delivery(run, DeliveryStatus(s2))
        assert moved.delivery.status.value == s2
    else:
        with pytest.raises(InvalidDeliveryTransitionError):
            transition_delivery(run, DeliveryStatus(s2))
    matrix_recorder.record(
        "DeliveryStatus", s1, s2, previous=s0, accepted=allowed, event="transition_delivery"
    )


def _seed(status: str) -> SubagentRunRecord:
    return _run(status)


def test_pair_matrix_is_complete(matrix_recorder):
    matrix_recorder.assert_covered(
        "DeliveryStatus",
        expected_states=STATES,
        expected_transitions=list(product(STATES, repeat=2)),
        expected_pairs=list(product(STATES, repeat=3)),
        expected_events=[(frm, "transition_delivery", to) for frm, to in product(STATES, repeat=2)],
    )
