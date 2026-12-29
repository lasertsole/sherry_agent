"""Business invariants for the heartbeat watchdog staleness thresholds."""

import pytest

from config.features.agent_side import HEARTBEAT_STALENESS

pytestmark = [pytest.mark.unit]


def test_heartbeat_interval_is_positive() -> None:
    """A zero cadence would stop the watchdog from ever sampling."""
    assert HEARTBEAT_STALENESS["heartbeat_interval_minutes"] > 0


def test_stale_cycle_thresholds_are_positive() -> None:
    assert HEARTBEAT_STALENESS["stale_cycles_idle"] > 0
    assert HEARTBEAT_STALENESS["stale_cycles_in_tool"] > 0


def test_in_tool_tolerance_exceeds_idle_tolerance() -> None:
    """A tool call legitimately looks idle longer; the idle kill would abort it."""
    assert HEARTBEAT_STALENESS["stale_cycles_in_tool"] > HEARTBEAT_STALENESS["stale_cycles_idle"]


def test_derived_stale_windows_are_ordered() -> None:
    """Both kill windows are minute-scaled and the in-tool one is the longer."""
    interval = HEARTBEAT_STALENESS["heartbeat_interval_minutes"]
    idle = interval * HEARTBEAT_STALENESS["stale_cycles_idle"]
    in_tool = interval * HEARTBEAT_STALENESS["stale_cycles_in_tool"]
    assert 0 < idle < in_tool
