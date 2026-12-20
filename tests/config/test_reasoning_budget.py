"""Business invariants for reasoning/thinking token budgets."""

import importlib

import pytest

from config.features.agent_side import reasoning_budget as rb

pytestmark = [pytest.mark.unit]

# Build from a clean mapping so an ambient MAIN_LLM_THINKING_BUDGET cannot skew
# the shipped-default invariants.
_DEFAULTS = rb._build_reasoning_budget({})
_LADDER = ("minimal", "low", "medium", "high", "xhigh", "max")


def test_thinking_budget_ladder_is_strictly_increasing() -> None:
    """More effort must buy monotonically more reasoning headroom."""
    ladder = _DEFAULTS["thinking_budgets"]
    values = [ladder[level] for level in _LADDER]
    assert len(values) == len(_LADDER)
    assert values == sorted(set(values))


def test_default_thinking_budget_matches_the_high_rung() -> None:
    """The ON default is the 'high' rung, so existing sessions keep their cost."""
    assert (
        _DEFAULTS["non_anthropic_default_thinking_budget"] == _DEFAULTS["thinking_budgets"]["high"]
    )


def test_every_budget_is_positive_and_default_sits_inside_the_ladder() -> None:
    ladder = _DEFAULTS["thinking_budgets"]
    assert _DEFAULTS["anthropic_default_thinking_budget"] > 0
    assert all(value > 0 for value in ladder.values())
    assert (
        min(ladder.values())
        <= _DEFAULTS["non_anthropic_default_thinking_budget"]
        <= max(ladder.values())
    )


def test_module_snapshot_follows_the_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """The import-time constant is rebuilt from MAIN_LLM_THINKING_BUDGET.

    Restore both the environment and the module snapshot so the reload cannot
    leak into other tests.
    """
    original_ladder = rb.REASONING_BUDGET["thinking_budgets"]
    monkeypatch.setenv("MAIN_LLM_THINKING_BUDGET", "2048")
    try:
        importlib.reload(rb)
        assert rb.REASONING_BUDGET["non_anthropic_default_thinking_budget"] == 2048
        assert rb.REASONING_BUDGET["thinking_budgets"] == original_ladder
    finally:
        monkeypatch.undo()
        importlib.reload(rb)
