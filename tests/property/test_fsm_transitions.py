"""Property tests for the shared FSM transition guards.

The transition tables are the single source of truth for step/delivery state
edges. These properties generate arbitrary source/target pairs and assert that
the public guard accepts exactly the declared edges, rejects everything else,
and never mutates state on a rejected transition.
"""

from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

from agent.tools.subagent.registry.delivery_state import (
    InvalidDeliveryTransitionError,
    _ALLOWED_TRANSITIONS as DELIVERY_TRANSITIONS,
    transition_delivery,
)
from agent.tools.subagent.types.registry import DeliveryStatus, SubagentRunRecord
from agent.tools.taskflow.config import StepStatus
from agent.tools.taskflow.step_state import (
    InvalidStepTransitionError,
    _ALLOWED_TRANSITIONS as STEP_TRANSITIONS,
    set_step_status,
)

pytestmark = [pytest.mark.property, pytest.mark.unit]

step_status = st.sampled_from(list(StepStatus))
delivery_status = st.sampled_from(list(DeliveryStatus))


@given(current=step_status, target=step_status)
def test_step_status_transitions_match_allowlist(current: StepStatus, target: StepStatus) -> None:
    """Step transitions must match the declared table and stay atomic."""
    step = {"step_id": "s-prop", "status": current.value}
    allowed = target == current or target.value in STEP_TRANSITIONS.get(current.value, frozenset())

    if allowed:
        set_step_status(step, target)
        assert step["status"] == target.value
    else:
        with pytest.raises(InvalidStepTransitionError):
            set_step_status(step, target)
        assert step["status"] == current.value


@given(current=delivery_status, target=delivery_status)
def test_delivery_transitions_match_allowlist(
    current: DeliveryStatus, target: DeliveryStatus
) -> None:
    """Delivery transitions must match the declared table and stay atomic."""
    run = SubagentRunRecord(
        run_id="r-prop",
        child_session_key="child",
        requester_session_key="parent",
        task="property",
    )
    run = run.model_copy(update={"delivery": run.delivery.model_copy(update={"status": current})})
    allowed = target == current or target in DELIVERY_TRANSITIONS.get(current, frozenset())

    if allowed:
        moved = transition_delivery(run, target)
        assert moved.delivery.status == target
        assert run.delivery.status == current  # the guard returns a copy
    else:
        with pytest.raises(InvalidDeliveryTransitionError):
            transition_delivery(run, target)
        assert run.delivery.status == current
