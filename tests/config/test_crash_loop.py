"""Business invariants for the crash-loop breaker defaults."""

import pytest

from config.features.infra_side import CRASH_LOOP

pytestmark = [pytest.mark.unit]


def test_window_and_retention_are_positive() -> None:
    assert CRASH_LOOP["window_s"] > 0
    assert CRASH_LOOP["retention_s"] > 0


def test_retention_outlives_the_detection_window() -> None:
    """A tripped state must survive until the whole crash window has slid by."""
    assert CRASH_LOOP["retention_s"] > CRASH_LOOP["window_s"]


def test_trip_threshold_requires_multiple_crashes() -> None:
    """One crash is normal; the breaker should only trip on a repeated loop."""
    assert CRASH_LOOP["trip_threshold"] > 1


def test_reason_length_cap_is_bounded() -> None:
    """The stored reason is long enough to diagnose, short enough to index."""
    assert 64 <= CRASH_LOOP["reason_max_len"] <= 4096
