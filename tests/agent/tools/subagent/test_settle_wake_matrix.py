"""Event matrix for the settle-wake state machine."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.subagent.registry.settle_wake import (
    RequesterSettleWakeBatch,
    SettleWakeState,
)

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = [state.value for state in SettleWakeState]
EVENTS = ["child_completed", "all_settled", "woke", "new_child"]
_EXPECTED = {
    (SettleWakeState.IDLE.value, "child_completed"): SettleWakeState.COMPLETING.value,
    (SettleWakeState.COMPLETING.value, "all_settled"): SettleWakeState.SETTLED.value,
    (SettleWakeState.SETTLED.value, "woke"): SettleWakeState.DONE.value,
    (SettleWakeState.DONE.value, "new_child"): SettleWakeState.COMPLETING.value,
}


@pytest.mark.parametrize(("state", "event"), product(STATES, EVENTS))
def test_state_event_matrix(state, event, matrix_recorder):
    batch = RequesterSettleWakeBatch()
    batch._state["parent"] = SettleWakeState(state)
    output = batch.transition_batch("parent", event)
    expected = _EXPECTED.get((state, event), state)
    assert output.value == expected
    matrix_recorder.record_state("SettleWakeState", state)
    matrix_recorder.record(
        "SettleWakeState",
        state,
        expected,
        event=event,
        accepted=expected != state,
    )


def test_event_matrix_is_complete(matrix_recorder):
    matrix_recorder.assert_covered(
        "SettleWakeState",
        expected_states=STATES,
        expected_events=[
            (state, event, _EXPECTED.get((state, event), state))
            for state, event in product(STATES, EVENTS)
        ],
    )
