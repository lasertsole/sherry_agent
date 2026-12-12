"""Business invariants of the TodoList store and stagnation tracker.

Field presence and types are covered by ``test_features_contracts``; this
module locks the cooldown/ceiling relationships that stop a stuck plan without
cutting off a plan that is still making progress.
"""

import pytest

from config.features.agent_side.todolist_infra import TODOLIST_INFRA

pytestmark = [pytest.mark.unit]


def test_stagnation_cooldowns_are_bounded() -> None:
    """The exponential backoff has a floor and a ceiling."""
    assert (
        0
        < TODOLIST_INFRA["stagnation_base_cooldown_s"]
        < TODOLIST_INFRA["stagnation_max_cooldown_s"]
    )


def test_diff_stagnation_trips_no_later_than_plan_text_stagnation() -> None:
    """Editing the plan without touching code is caught at least as early."""
    assert (
        0
        < TODOLIST_INFRA["diff_stagnation_threshold"]
        <= TODOLIST_INFRA["stagnation_max_stagnation"]
    )


def test_continuation_idle_poll_is_finer_than_the_wait() -> None:
    """The deferred-continuation wait must be sampled more than once."""
    assert (
        0
        < TODOLIST_INFRA["continuation_self_idle_poll_s"]
        < TODOLIST_INFRA["continuation_self_idle_wait_s"]
    )


def test_continuation_ceiling_leaves_room_for_stagnation_and_recovery() -> None:
    """A progressing plan outlives the stagnation stop plus its recoveries."""
    assert TODOLIST_INFRA["max_continuation_turns"] >= (
        TODOLIST_INFRA["stagnation_max_stagnation"]
        + TODOLIST_INFRA["stagnation_max_recovery_attempts"]
    )


def test_orphan_flow_policy_is_one_of_the_documented_modes() -> None:
    """Dropping a GC-root todo cannot be silently ignored."""
    assert TODOLIST_INFRA["orphan_flow_on_drop"] in {"refuse", "cancel", "sweep_only"}
    assert TODOLIST_INFRA["trigger_sweep_after_replace"] is True


def test_verify_todo_budget_and_position_offset_are_positive() -> None:
    """Verification is inserted with a finite settle budget."""
    assert TODOLIST_INFRA["verify_todo_enabled"] is True
    assert TODOLIST_INFRA["verify_settle_wait_s"] > 0
    assert TODOLIST_INFRA["position_shift_offset"] > 0


def test_verify_fork_has_a_bounded_iteration_budget() -> None:
    """The shadow-git-triggered fork cannot run unbounded."""
    assert TODOLIST_INFRA["verify_fork_max_turns"] == 30
