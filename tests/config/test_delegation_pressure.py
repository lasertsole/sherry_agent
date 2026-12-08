"""Business invariants of the per-turn delegation-pressure gate.

Field presence and types are covered by ``test_features_contracts``; this
module locks the escalation ladder: a plan nudge, a todo-only escalation, a
system reminder, then the escalated directive.
"""

import pytest

from config.features.agent_side.delegation_pressure import DELEGATION_PRESSURE

pytestmark = [pytest.mark.unit]


def test_escalation_ladder_is_strictly_ordered() -> None:
    """Plan nudge, warn and block fires in that order and are all positive."""
    assert (
        0
        < DELEGATION_PRESSURE["plan_nudge_after"]
        < DELEGATION_PRESSURE["warn_after"]
        < DELEGATION_PRESSURE["block_after"]
    )


def test_todo_escalation_happens_no_later_than_the_warn_directive() -> None:
    """A todo-only plan is nudged to TaskFlow by the time the warn fires."""
    assert 0 < DELEGATION_PRESSURE["todo_count_escalate_after"] <= DELEGATION_PRESSURE["warn_after"]


def test_plan_nudge_precedes_todo_escalation() -> None:
    """The generic 'plan first' advice comes before the TaskFlow upgrade."""
    assert (
        DELEGATION_PRESSURE["plan_nudge_after"] < DELEGATION_PRESSURE["todo_count_escalate_after"]
    )


def test_gate_is_enabled_by_default() -> None:
    """The pressure advice is part of the shipped agent behaviour."""
    assert DELEGATION_PRESSURE["enabled"] is True
