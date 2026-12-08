"""Business invariants of the subagent completion-judge / goal loop.

Field presence and types are covered by ``test_features_contracts``; here we
lock the goal-loop semantics: the master switch is on and the turn budget is
large enough to be useful yet finite.
"""

import pytest

from config.features.agent_side.completion_judge import COMPLETION_JUDGE

pytestmark = [pytest.mark.unit]


def test_judge_is_enabled_by_default() -> None:
    """A spawned subagent is judged unless a caller explicitly opts out."""
    assert COMPLETION_JUDGE["enabled"] is True


def test_goal_loop_allows_at_least_one_continuation_turn() -> None:
    """A CONTINUE verdict needs a second turn or the loop is meaningless."""
    assert COMPLETION_JUDGE["goal_max_turns"] >= 2


def test_goal_loop_budget_is_bounded() -> None:
    """Fail-open cannot help if a stuck subagent may spin for unbounded turns."""
    assert COMPLETION_JUDGE["goal_max_turns"] <= 10
