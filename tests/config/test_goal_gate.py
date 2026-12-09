"""Business invariants of the TaskFlow goal-gate defaults.

The ``goal_satisfaction`` gate is itself a model call, so it is switchable and only runs for flows large
enough that the child-level CompletionJudge does not already cover the work.
"""

import pytest

from config.features.agent_side.goal_gate import GOAL_GATE
from config.features.agent_side.taskflow_infra import TASKFLOW_INFRA

pytestmark = [pytest.mark.unit]


def test_gate_is_enabled_by_default():
    """The flow-level verdict is active unless an operator turns it off."""
    assert GOAL_GATE["enabled"] is True


def test_min_steps_skips_short_flows():
    """One- and two-step flows are already covered; the gate must not double-judge."""
    assert GOAL_GATE["min_steps"] >= 3


def test_gate_can_actually_run_on_a_flow():
    """The skip threshold must be reachable within the allowed flow size."""
    assert GOAL_GATE["min_steps"] < TASKFLOW_INFRA["max_steps_per_flow"]


def test_result_truncation_budget_is_positive_and_bounded():
    """Each step excerpt handed to the judge must be usable but prompt-sized."""
    limit = GOAL_GATE["max_result_chars"]
    assert 0 < limit <= 100_000
