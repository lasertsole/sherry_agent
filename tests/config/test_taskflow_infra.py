"""Business invariants of the TaskFlow store and flow resource ceilings.

Field presence and types are covered by ``test_features_contracts``; this
module locks the ordering that keeps polling, liveness sweeps and synthesis
prompts inside their intended windows.
"""

import pytest

from config.features.agent_side.taskflow_infra import TASKFLOW_INFRA

pytestmark = [pytest.mark.unit]


def test_wait_all_polling_is_bounded_below_the_default_timeout() -> None:
    """The floor is finer than the default poll, which is far below the wait."""
    assert (
        0
        < TASKFLOW_INFRA["wait_all_min_poll_interval_seconds"]
        <= TASKFLOW_INFRA["wait_all_default_poll_interval_seconds"]
        < TASKFLOW_INFRA["wait_all_default_timeout_seconds"]
    )


def test_inactivity_sweep_fails_before_the_waiting_timeout() -> None:
    """A silent flow is failed by the 12h sweep well before waiting gives up."""
    assert 0 < TASKFLOW_INFRA["stale_action_hours"] < TASKFLOW_INFRA["waiting_timeout_hours"]


def test_fast_heartbeat_watchdog_precedes_the_deadlock_notice() -> None:
    """The 10 min watchdog only notices; the 30 min stall check comes later."""
    assert 0 < TASKFLOW_INFRA["heartbeat_timeout_s"] < TASKFLOW_INFRA["deadlock_no_progress_s"]
    assert TASKFLOW_INFRA["deadlock_tool_fail_count"] > 0
    assert TASKFLOW_INFRA["deadlock_judge_fail_count"] > 0


def test_finish_gate_budgets_are_independent_and_positive() -> None:
    """Nudges, failures and protocol violations each have their own bounded pot."""
    assert TASKFLOW_INFRA["finish_nudge_max"] > 0
    assert TASKFLOW_INFRA["finish_failure_limit"] > 0
    assert TASKFLOW_INFRA["finish_protocol_violation_limit"] > 0


def test_flow_ceilings_and_dispatch_wave_are_ordered() -> None:
    """Active-flow lanes fit inside total rows; a wave fits inside one flow."""
    assert (
        0 < TASKFLOW_INFRA["max_flows_per_session"] <= TASKFLOW_INFRA["max_total_flows_per_session"]
    )
    assert 0 < TASKFLOW_INFRA["max_parallel_dispatch"] <= TASKFLOW_INFRA["max_steps_per_flow"]
    # A failed spawn or blocked step needs the model, reminded sooner than the board's 5 turns.
    assert 0 < TASKFLOW_INFRA["taskflow_reminder_cooldown_when_ready"] < 5


def test_synthesis_and_prune_windows_are_bounded() -> None:
    """Per-dependency caps fit in the block budget; prune is throttled inside grace."""
    assert (
        0
        < TASKFLOW_INFRA["aggregate_result_per_dep_max_chars"]
        < TASKFLOW_INFRA["aggregate_result_total_max_chars"]
    )
    assert (
        0
        < TASKFLOW_INFRA["prune_debounce_seconds"]
        < TASKFLOW_INFRA["unreferenced_flow_grace_seconds"]
    )
