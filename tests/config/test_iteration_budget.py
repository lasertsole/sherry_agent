"""Business invariants for per-turn model-call budgets."""

import pytest

from config.features.agent_side import ITERATION_BUDGET, SUBAGENT_INFRA

pytestmark = [pytest.mark.unit]


def test_every_budget_is_positive() -> None:
    for value in (
        ITERATION_BUDGET["default_max_iterations"],
        ITERATION_BUDGET["main_agent_max_iterations"],
        ITERATION_BUDGET["explore_max_iterations"],
        ITERATION_BUDGET["executor_max_iterations"],
    ):
        assert value > 0


def test_budgets_form_an_authority_ladder() -> None:
    """Default <= explore < executor < main agent: children never outrank parents."""
    assert (
        ITERATION_BUDGET["default_max_iterations"]
        <= ITERATION_BUDGET["explore_max_iterations"]
        < ITERATION_BUDGET["executor_max_iterations"]
        < ITERATION_BUDGET["main_agent_max_iterations"]
    )


def test_executor_has_more_room_than_a_plain_explore() -> None:
    """The write-capable executor needs headroom over a plain explore."""
    assert ITERATION_BUDGET["executor_max_iterations"] > ITERATION_BUDGET["explore_max_iterations"]


def test_main_agent_budget_dominates_every_child() -> None:
    """A runaway child must not outlive its parent's turn."""
    children = (
        ITERATION_BUDGET["default_max_iterations"],
        ITERATION_BUDGET["explore_max_iterations"],
        ITERATION_BUDGET["executor_max_iterations"],
    )
    assert max(children) < ITERATION_BUDGET["main_agent_max_iterations"]


def test_continuation_boost_settings_are_bounded() -> None:
    assert 0 < SUBAGENT_INFRA["continuation_boost_ratio"] < 1
    assert SUBAGENT_INFRA["continuation_boost_max_rounds"] >= 1
    assert 1 < SUBAGENT_INFRA["continuation_boost_cap_multiplier"] <= 2
    assert 0 < SUBAGENT_INFRA["continuation_boost_threshold"] < 1
    assert 0 < SUBAGENT_INFRA["continuation_repeat_threshold"] <= 1
    assert SUBAGENT_INFRA["continuation_repeat_min_chars"] > 0
