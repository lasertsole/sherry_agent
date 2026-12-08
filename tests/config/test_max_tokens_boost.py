"""Business invariants for the tool-call truncation boost defaults."""

import importlib

import pytest

from config.features.agent_side import MAX_TOKENS_BOOST
from config.features.agent_side import max_tokens_boost as mtb
from config.features.agent_side.max_tokens_boost import _build_max_tokens_boost

pytestmark = [pytest.mark.unit]


def test_empty_env_defaults_form_a_positive_ladder() -> None:
    """Build from a clean env so a developer override cannot skew the ladder."""
    built = _build_max_tokens_boost({})
    assert 0 < built["default_max_tokens"] == built["base_max_tokens"]
    assert built["max_cap"] > built["default_max_tokens"]
    assert built["max_retries"] > 0


def test_module_snapshot_respects_the_cap_and_retry_budget() -> None:
    """These three fields are fixed defaults, independent of the process env."""
    assert MAX_TOKENS_BOOST["default_max_tokens"] <= MAX_TOKENS_BOOST["max_cap"]
    assert MAX_TOKENS_BOOST["max_cap"] > 0
    assert MAX_TOKENS_BOOST["max_retries"] > 0


def test_cap_leaves_headroom_for_the_boost() -> None:
    """A cap equal to the default would make the truncation boost a no-op."""
    assert MAX_TOKENS_BOOST["max_cap"] > MAX_TOKENS_BOOST["default_max_tokens"]


def test_module_snapshot_reflects_the_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """The import-time constant is rebuilt from MAIN_LLM_OUTPUT_MAX_TOKEN.

    Restore both the environment and the module snapshot afterwards.
    """
    default_cap = MAX_TOKENS_BOOST["default_max_tokens"]
    monkeypatch.setenv("MAIN_LLM_OUTPUT_MAX_TOKEN", "16384")
    try:
        importlib.reload(mtb)
        built = mtb.MAX_TOKENS_BOOST
        assert built["base_max_tokens"] == 16384
        assert built["default_max_tokens"] == default_cap
        assert built["max_cap"] == MAX_TOKENS_BOOST["max_cap"]
    finally:
        monkeypatch.undo()
        importlib.reload(mtb)
