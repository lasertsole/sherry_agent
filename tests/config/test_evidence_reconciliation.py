"""Business invariants of the TaskFlow evidence_reconciliation Phase 2 defaults.

Phase 2 of ``evidence_reconciliation`` is itself a model call (the absorbed goal judge), so it is
switchable and only runs for flows large enough that the child-level CompletionJudge does not already cover the work.
"""

import pytest

from config.features.agent_side.evidence_reconciliation import EVIDENCE_RECONCILIATION
from config.features.agent_side.taskflow_infra import TASKFLOW_INFRA

pytestmark = [pytest.mark.unit]


def test_gate_is_enabled_by_default():
    """The flow-level verdict is active unless an operator turns it off."""
    assert EVIDENCE_RECONCILIATION["enabled"] is True


def test_min_steps_skips_short_flows():
    """One- and two-step flows are already covered; the gate must not double-judge."""
    assert EVIDENCE_RECONCILIATION["min_steps"] >= 3


def test_gate_can_actually_run_on_a_flow():
    """The skip threshold must be reachable within the allowed flow size."""
    assert EVIDENCE_RECONCILIATION["min_steps"] < TASKFLOW_INFRA["max_steps_per_flow"]


def test_result_truncation_budget_is_positive_and_bounded():
    """Each step excerpt handed to the judge must be usable but prompt-sized."""
    limit = EVIDENCE_RECONCILIATION["max_result_chars"]
    assert 0 < limit <= 100_000


def test_fork_has_a_bounded_iteration_budget():
    """The read-only verification fork's only budget is its iteration ceiling."""
    assert EVIDENCE_RECONCILIATION["fork_max_turns"] == 10
