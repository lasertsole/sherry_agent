"""Business invariants of the user-input queue tunables."""

import pytest

from config.features.infra_side.input_queue import INPUT_QUEUE

pytestmark = [pytest.mark.unit]


def test_all_queue_tunables_are_positive() -> None:
    assert INPUT_QUEUE["busy_timeout_ms"] > 0
    assert INPUT_QUEUE["init_wait_timeout_s"] > 0
    assert INPUT_QUEUE["max_active_per_session"] > 0
    assert INPUT_QUEUE["expiry_seconds"] > 0
    assert INPUT_QUEUE["lock_sweep_threshold"] > 0


def test_busy_timeout_is_shorter_than_initialisation_wait() -> None:
    # busy_timeout_ms is the inner SQLite lock wait; init_wait_timeout_s is
    # the outer deadline. The inner wait must fail before the outer gives up.
    assert INPUT_QUEUE["busy_timeout_ms"] / 1000 < INPUT_QUEUE["init_wait_timeout_s"]


def test_expiry_outlives_initialisation_wait() -> None:
    # An entry must not expire while its owner is still waiting to acquire it.
    assert INPUT_QUEUE["expiry_seconds"] > INPUT_QUEUE["init_wait_timeout_s"] * 60


def test_per_session_cap_is_a_practical_bound() -> None:
    # One session must not flood the queue with unbounded entries, but the cap
    # must still allow ordinary multi-user bursts.
    assert 1 <= INPUT_QUEUE["max_active_per_session"] <= 1000


def test_lock_sweep_threshold_exceeds_per_session_capacity() -> None:
    # The global stale-lock dictionary is swept only above this many entries,
    # so it must hold at least one session's worth of locks before sweeping.
    assert INPUT_QUEUE["lock_sweep_threshold"] >= INPUT_QUEUE["max_active_per_session"]
