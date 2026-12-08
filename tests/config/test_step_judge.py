"""Business invariants of the TaskFlow step-judge defaults.

The judge reviews a step's subagent result, and an UNKNOWN caused by the judge
itself failing must keep the step non-terminal. These tests lock that safe
default plus the retry and prompt-size budgets.
"""

import pytest

from config.features.agent_side.step_judge import STEP_JUDGE

pytestmark = [pytest.mark.unit]

_ON_JUDGE_ERROR_CHOICES = frozenset({"block", "pass"})


def test_retry_budget_is_positive():
    """A zero RETRY budget would make the RETRY verdict meaningless."""
    assert STEP_JUDGE["max_retries"] > 0


def test_result_truncation_budget_is_positive_and_bounded():
    """The judge prompt needs a real result excerpt, not the whole transcript."""
    limit = STEP_JUDGE["max_result_chars"]
    assert 0 < limit <= 100_000


def test_evidence_summary_is_included_by_default():
    """Verification evidence is part of what the judge is asked to review."""
    assert STEP_JUDGE["evidence_aware"] is True


def test_judge_outage_fails_closed():
    """UNKNOWN must be one of the two legal policies and default to block."""
    policy = STEP_JUDGE["on_judge_error"]
    assert policy in _ON_JUDGE_ERROR_CHOICES
    assert policy == "block"
