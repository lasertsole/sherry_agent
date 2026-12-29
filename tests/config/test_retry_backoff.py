"""Business invariants for the jittered/adaptive retry-backoff defaults."""

import pytest

from config.features.infra_side import RETRY_BACKOFF

pytestmark = [pytest.mark.unit]


def test_jittered_backoff_has_a_positive_ordered_ladder() -> None:
    """A jittered delay must start above zero and end above its base."""
    assert 0 < RETRY_BACKOFF["jittered_base_delay"] < RETRY_BACKOFF["jittered_max_delay"]


def test_adaptive_backoff_has_a_positive_ordered_ladder() -> None:
    """The adaptive ladder must obey the same base/cap ordering."""
    assert 0 < RETRY_BACKOFF["adaptive_base_delay"] < RETRY_BACKOFF["adaptive_max_delay"]


def test_jitter_is_a_unit_fraction() -> None:
    """Jitter scales a delay, so it must live in [0, 1]."""
    assert 0.0 <= RETRY_BACKOFF["jittered_jitter"] <= 1.0


def test_backoff_floor_cannot_undercut_either_base_delay() -> None:
    """The floor protects every delay from collapsing below a sane minimum."""
    floor = RETRY_BACKOFF["backoff_floor"]
    assert floor > 0
    assert floor <= RETRY_BACKOFF["jittered_base_delay"]
    assert floor <= RETRY_BACKOFF["adaptive_base_delay"]
