"""Business invariants for the LLM retry middleware defaults."""

import pytest

from config.features.agent_side import ITERATION_BUDGET, LLM_RETRY

pytestmark = [pytest.mark.unit]


def test_backoff_ladder_grows_and_is_capped() -> None:
    """The delay ladder grows geometrically but can never exceed max_delay."""
    assert LLM_RETRY["base_delay"] > 0
    assert LLM_RETRY["backoff_factor"] > 1
    assert LLM_RETRY["max_delay"] > LLM_RETRY["base_delay"]

    delay = LLM_RETRY["base_delay"]
    for _ in range(LLM_RETRY["max_retries"]):
        delay = min(delay * LLM_RETRY["backoff_factor"], LLM_RETRY["max_delay"])
        assert delay <= LLM_RETRY["max_delay"]

    # With the shipped values the cap is really reached, not merely theoretical.
    assert delay == LLM_RETRY["max_delay"]


def test_jitter_is_a_unit_fraction_with_a_known_mode() -> None:
    """Jitter must be a fraction; the mode only decides how it is applied."""
    assert 0.0 <= LLM_RETRY["jitter"] <= 1.0
    assert LLM_RETRY["jitter_mode"] in ("full", "symmetric", "none")


def test_retry_after_cap_dominates_the_local_backoff_cap() -> None:
    """A server Retry-After may be honoured, but only up to a larger ceiling."""
    assert LLM_RETRY["retry_after_cap_s"] > LLM_RETRY["max_delay"] > 0


def test_physical_call_cap_exceeds_the_logical_iteration_budget() -> None:
    """0 disables the cap; otherwise it must sit above the main agent's ceiling."""
    cap = LLM_RETRY["max_physical_calls_per_turn"]
    assert cap == 0 or cap > ITERATION_BUDGET["main_agent_max_iterations"]


@pytest.mark.boundary(
    "boundary.timeout.llm_retry_exhaustion",
    category="timeout",
    layer="backend",
    expected="retry then classified error",
)
def test_retry_counters_are_bounded_and_fallback_is_limited() -> None:
    """Retries are non-negative and fallback switching is capped per turn."""
    assert LLM_RETRY["max_retries"] > 0
    assert LLM_RETRY["empty_completion_retries"] >= 0
    assert LLM_RETRY["stale_giveup_threshold"] > 0
    assert 0 <= LLM_RETRY["max_fallback_switches"] <= 1
