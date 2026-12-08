"""Business invariants of the opt-in agent-controlled browser.

The builder accepts an explicit env mapping, so these tests cover the real
timeouts/ceiling relationships and boolean-like env spellings without touching
global state or the import-time ``BROWSER_AGENT`` constant.
"""

import pytest

from config.features.infra_side.browser_agent import _build_browser_agent
from config.path import SRC_DIR

pytestmark = [pytest.mark.unit]


def test_operation_timeouts_form_a_ladder() -> None:
    """A single page op is bounded tighter than a nav, which is under launch."""
    built = _build_browser_agent({})
    assert 0 < built["op_timeout_s"] < built["nav_timeout_s"] < built["launch_timeout_s"]
    assert 0 < built["wait_default_timeout_s"] < built["nav_timeout_s"]


def test_idle_sweep_is_finer_than_idle_eviction() -> None:
    """The sweep must run more than once before a page is considered idle."""
    built = _build_browser_agent({})
    assert 0 < built["idle_sweep_interval_s"] < built["idle_timeout_s"]


def test_risky_features_are_opt_in_but_debug_capture_is_on() -> None:
    """A default install registers no escape hatch and spawns no browser."""
    built = _build_browser_agent({})
    assert built["enabled"] == 0
    assert built["allow_evaluate"] == 0
    assert built["auto_screenshot"] == 0
    assert built["debug_capture"] == 1


def test_screenshot_and_screencast_bounds_are_sane() -> None:
    """Auto captures stay below the explicit ceiling; quality is a percentage."""
    built = _build_browser_agent({})
    assert 0 < built["auto_screenshot_max_bytes"] < built["screenshot_max_bytes"]
    assert 1 <= built["screencast_quality"] <= 100
    assert 0 < built["screencast_max_height"] <= built["screencast_max_width"]
    assert 0 < built["max_pages"]
    assert 0 < built["debug_buffer_max"]


def test_executable_candidates_and_profile_path_are_well_formed() -> None:
    """PATH probing needs at least one real name; the profile lives under src."""
    built = _build_browser_agent({})
    assert isinstance(built["executable_candidates"], tuple)
    assert built["executable_candidates"]
    assert all(name for name in built["executable_candidates"])
    assert built["user_data_dir"] == str(SRC_DIR / "data" / "browser-profile")


def test_boolean_like_env_spellings_are_normalised() -> None:
    """The import-time builder accepts yes/no/on/off as well as 1/0."""
    assert _build_browser_agent({"SHERRY_BROWSER_AGENT_ENABLED": "yes"})["enabled"] == 1
    assert _build_browser_agent({"SHERRY_BROWSER_AGENT_ENABLED": "off"})["enabled"] == 0
    assert _build_browser_agent({"SHERRY_BROWSER_ALLOW_EVALUATE": "On"})["allow_evaluate"] == 1
    assert _build_browser_agent({"SHERRY_BROWSER_DEBUG_CAPTURE": "FALSE"})["debug_capture"] == 0
