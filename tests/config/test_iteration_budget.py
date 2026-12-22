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


def test_taskflow_children_have_a_run_level_cap_above_one_turn() -> None:
    assert SUBAGENT_INFRA["explore_run_max_iterations"] == 150
    assert SUBAGENT_INFRA["executor_run_max_iterations"] == 220
    assert SUBAGENT_INFRA["explore_run_max_iterations"] > ITERATION_BUDGET["explore_max_iterations"]
    assert (
        SUBAGENT_INFRA["executor_run_max_iterations"] > ITERATION_BUDGET["executor_max_iterations"]
    )
