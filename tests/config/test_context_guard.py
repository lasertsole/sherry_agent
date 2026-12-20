"""Business invariants of the mid-stream output-budget guard.

Field presence and types are covered by ``test_features_contracts``; this
module locks the guard's two tunables: a cut must trim only a fraction of the
output, and the check interval must stay a small positive turn count.
"""

import pytest

from config.features.agent_side.context_guard import CONTEXT_GUARD

pytestmark = [pytest.mark.unit]


def test_cut_ratio_is_a_fraction() -> None:
    """Cutting nothing or everything would make the guard useless."""
    assert 0 < CONTEXT_GUARD["output_cut_ratio"] < 1


def test_cut_ratio_removes_only_a_minority() -> None:
    """The guard trims a slice, not the bulk of a streamed answer."""
    assert CONTEXT_GUARD["output_cut_ratio"] <= 0.5


def test_check_interval_bounds_the_guard_frequency() -> None:
    """Checks happen at least once, and often enough to catch an overflow."""
    assert 1 <= CONTEXT_GUARD["check_interval"] <= 100
