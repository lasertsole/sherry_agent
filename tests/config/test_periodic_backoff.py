"""Business invariants for the periodic-task backoff defaults."""

import pytest

from config.features.infra_side import PERIODIC_BACKOFF

pytestmark = [pytest.mark.unit]


def test_backoff_factor_is_strictly_greater_than_one() -> None:
    """A factor <= 1 would never widen the interval after a failure."""
    assert PERIODIC_BACKOFF["factor"] > 1


def test_max_interval_is_a_positive_ceiling() -> None:
    """The cap must be a real ceiling, not a shorter-than-a-minute typo."""
    assert PERIODIC_BACKOFF["max_interval_s"] > 60.0


def test_failure_threshold_is_positive() -> None:
    """A zero threshold would disable the breaker entirely."""
    assert PERIODIC_BACKOFF["max_consecutive_failures"] > 0


def test_capped_growth_reaches_the_ceiling_without_exceeding_it() -> None:
    """Repeated failures widen the interval until the cap, never past it."""
    interval = 1.0
    cap = PERIODIC_BACKOFF["max_interval_s"]
    for _ in range(32):
        interval = min(interval * PERIODIC_BACKOFF["factor"], cap)
        assert interval <= cap
    assert interval == cap
