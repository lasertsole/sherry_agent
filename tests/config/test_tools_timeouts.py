"""Business invariants of the per-tool timeout and size-limit budgets.

The registry's field/type contract is covered by ``test_features_contracts``;
this module locks the *relationships* between budgets that keep a run bounded.
"""

import importlib

import pytest

from config.features.agent_side import tools_timeouts as tools_timeouts_module
from config.features.agent_side.tools_timeouts import TOOLS_TIMEOUTS, _int_env

pytestmark = [pytest.mark.unit]


def test_terminal_default_stays_under_its_hard_ceiling() -> None:
    """A foreground command may be backgrounded, but never outlive the ceiling."""
    assert (
        0
        < TOOLS_TIMEOUTS["terminal_timeout_seconds"]
        <= TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]
    )
    # The human-watched console tracks the agent's own bound today.
    assert TOOLS_TIMEOUTS["user_terminal_timeout_seconds"] == 120


def test_web_fetch_local_budget_is_tighter_than_public_budget() -> None:
    """Loopback either answers fast or is down; its body/output caps still apply."""
    assert (
        0
        < TOOLS_TIMEOUTS["web_fetch_local_timeout_seconds"]
        < TOOLS_TIMEOUTS["web_fetch_timeout_seconds"]
    )
    assert TOOLS_TIMEOUTS["web_fetch_max_output_chars"] < TOOLS_TIMEOUTS["web_fetch_max_bytes"]


def test_read_file_token_budget_ratios_and_streaming_thresholds_are_consistent() -> None:
    """A page reserves room for clipped lines; streaming starts above the refusal line."""
    assert 0 < TOOLS_TIMEOUTS["read_file_budget_ratio"] < 1
    assert (
        0 < TOOLS_TIMEOUTS["read_file_max_line_tokens"] <= TOOLS_TIMEOUTS["read_file_token_budget"]
    )
    assert (
        TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]
        < TOOLS_TIMEOUTS["read_file_fast_path_threshold_bytes"]
    )


def test_question_length_ladder_is_ordered() -> None:
    """Custom answers fit inside options, which fit above the minimum question."""
    assert (
        0
        < TOOLS_TIMEOUTS["question_min_length"]
        <= TOOLS_TIMEOUTS["question_custom_max_length"]
        <= TOOLS_TIMEOUTS["question_option_max_length"]
    )


def test_int_env_helper_honours_only_valid_overrides() -> None:
    """Blank, malformed and below-minimum values must never shrink a timeout."""
    assert _int_env({}, "TIMEOUT", 120) == 120
    assert _int_env({"TIMEOUT": "300"}, "TIMEOUT", 120) == 300
    assert _int_env({"TIMEOUT": " 310 "}, "TIMEOUT", 120) == 310
    assert _int_env({"TIMEOUT": ""}, "TIMEOUT", 120) == 120
    assert _int_env({"TIMEOUT": "not-a-number"}, "TIMEOUT", 120) == 120
    assert _int_env({"TIMEOUT": "0"}, "TIMEOUT", 120, minimum=1) == 120


def test_terminal_env_overrides_reach_the_module_constant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The three terminal-side env knobs are read at import time and move together."""
    with monkeypatch.context() as m:
        m.setenv("TERMINAL_DEFAULT_TIMEOUT_SECONDS", "300")
        m.setenv("TERMINAL_MAX_TIMEOUT_SECONDS", "900")
        m.setenv("PYTHON_REPL_TIMEOUT_SECONDS", "240")
        reloaded = importlib.reload(tools_timeouts_module)
        assert reloaded.TOOLS_TIMEOUTS["terminal_timeout_seconds"] == 300
        assert reloaded.TOOLS_TIMEOUTS["terminal_max_timeout_seconds"] == 900
        assert reloaded.TOOLS_TIMEOUTS["python_repl_timeout_seconds"] == 240
    # Restore the module state for any test that imports it later.
    importlib.reload(tools_timeouts_module)
