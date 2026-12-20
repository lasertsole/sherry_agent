"""Business invariants of the tool-guardrail failure thresholds.

Every pathology has a WARN threshold followed by a stricter BLOCK/HALT threshold;
a reversed pair would block before warning and make the recovery path unreadable.
"""

import pytest

from config.features.agent_side.tool_guardrails import TOOL_GUARDRAILS

pytestmark = [pytest.mark.unit]

_WARN_THEN_BLOCK = (
    (
        "exact_failure",
        TOOL_GUARDRAILS["exact_failure_warn_after"],
        TOOL_GUARDRAILS["exact_failure_block_after"],
    ),
    (
        "same_tool_failure",
        TOOL_GUARDRAILS["same_tool_failure_warn_after"],
        TOOL_GUARDRAILS["same_tool_failure_halt_after"],
    ),
    (
        "no_progress",
        TOOL_GUARDRAILS["no_progress_warn_after"],
        TOOL_GUARDRAILS["no_progress_block_after"],
    ),
    (
        "ping_pong",
        TOOL_GUARDRAILS["ping_pong_warn_after"],
        TOOL_GUARDRAILS["ping_pong_block_after"],
    ),
    (
        "arg_churn",
        TOOL_GUARDRAILS["arg_churn_warn_after"],
        TOOL_GUARDRAILS["arg_churn_block_after"],
    ),
    (
        "result_repetition",
        TOOL_GUARDRAILS["result_repetition_warn_after"],
        TOOL_GUARDRAILS["result_repetition_block_after"],
    ),
)

_POSITIVE_THRESHOLDS = (
    TOOL_GUARDRAILS["exact_failure_warn_after"],
    TOOL_GUARDRAILS["exact_failure_block_after"],
    TOOL_GUARDRAILS["same_tool_failure_warn_after"],
    TOOL_GUARDRAILS["same_tool_failure_halt_after"],
    TOOL_GUARDRAILS["no_progress_warn_after"],
    TOOL_GUARDRAILS["no_progress_block_after"],
    TOOL_GUARDRAILS["ping_pong_warn_after"],
    TOOL_GUARDRAILS["ping_pong_block_after"],
    TOOL_GUARDRAILS["arg_churn_min_calls_per_variant"],
    TOOL_GUARDRAILS["arg_churn_warn_after"],
    TOOL_GUARDRAILS["arg_churn_block_after"],
    TOOL_GUARDRAILS["result_repetition_warn_after"],
    TOOL_GUARDRAILS["result_repetition_block_after"],
    TOOL_GUARDRAILS["streak_warn_after"],
)


@pytest.mark.parametrize(("name", "warn", "block"), _WARN_THEN_BLOCK)
def test_warning_always_precedes_blocking(name: str, warn: int, block: int):
    """A block threshold must never be reached before its warning threshold."""
    assert warn < block, name


def test_all_failure_thresholds_are_positive():
    """A zero threshold would fire on the first call and make the guard unusable."""
    assert all(value > 0 for value in _POSITIVE_THRESHOLDS)


def test_recovery_and_circuit_breaker_budgets_are_positive():
    """Recovery tolerance and the blocked-tool breaker both need a positive budget."""
    assert TOOL_GUARDRAILS["streak_max_warnings_per_turn"] > 0
    assert TOOL_GUARDRAILS["recovery_max_violations"] > 0
    assert TOOL_GUARDRAILS["blocked_tool_halt_after"] > 0


def test_default_posture_warns_without_hard_stop():
    """Warn first, keep recovery available, and do not halt the turn by default."""
    assert TOOL_GUARDRAILS["warnings_enabled"] is True
    assert TOOL_GUARDRAILS["recovery_mode_enabled"] is True
    assert TOOL_GUARDRAILS["hard_stop_enabled"] is False
