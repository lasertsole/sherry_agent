import pytest
from agent.tools.subagent.registry.delivery_state import (
    is_delivery_pending,
    is_delivery_delivered,
    is_delivery_failed,
    is_delivery_suspended,
    is_delivery_terminal,
    should_retry_delivery,
    mark_delivery_pending,
    mark_delivery_in_progress,
    mark_delivery_delivered,
    mark_delivery_failed,
    mark_delivery_suspended,
    mark_delivery_discarded,
    get_delivery_attempt_count,
)
from agent.tools.subagent.registry.memory import set_run, get, clear
from agent.tools.subagent.types.registry import SubagentRunRecord, DeliveryStatus


pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean():
    clear()
    yield
    clear()


def _make_run(run_id="r1"):
    r = SubagentRunRecord(
        run_id=run_id,
        child_session_key="agent:main:subagent:abc",
        requester_session_key="agent:main:session:p1",
        task="test",
    )
    set_run(r)
    return r


class TestDeliveryState:
    def test_initial_not_required(self):
        run = _make_run()
        assert run.delivery.status == DeliveryStatus.NOT_REQUIRED

    def test_mark_pending(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        assert updated.delivery.status == DeliveryStatus.PENDING
        set_run(updated)
        stored = get("r1")
        assert stored is not None
        assert is_delivery_pending(stored)

    def test_mark_in_progress(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        updated = mark_delivery_in_progress(updated)
        assert updated.delivery.status == DeliveryStatus.IN_PROGRESS

    def test_mark_delivered(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        updated = mark_delivery_delivered(updated)
        assert is_delivery_delivered(updated)
        assert is_delivery_terminal(updated)

    def test_mark_failed(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        updated = mark_delivery_in_progress(updated)
        updated = mark_delivery_failed(updated, "connection error")
        assert is_delivery_failed(updated)
        assert get_delivery_attempt_count(updated) == 1
        assert updated.delivery.last_error == "connection error"

    def test_should_retry(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        updated = mark_delivery_failed(updated, "err1")
        assert should_retry_delivery(updated, max_attempts=3)

        updated = mark_delivery_failed(updated, "err2")
        assert should_retry_delivery(updated, max_attempts=3)

        updated = mark_delivery_failed(updated, "err3")
        assert not should_retry_delivery(updated, max_attempts=3)

    def test_mark_suspended(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        updated = mark_delivery_suspended(updated)
        assert is_delivery_suspended(updated)
        assert updated.delivery.suspended_at is not None

    def test_mark_discarded(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        updated = mark_delivery_discarded(updated)
        assert updated.delivery.status == DeliveryStatus.DISCARDED
        assert is_delivery_terminal(updated)

    def test_full_lifecycle(self):
        run = _make_run()
        updated = mark_delivery_pending(run)
        set_run(updated)
        stored = get("r1")
        assert stored is not None
        updated = mark_delivery_in_progress(stored)
        set_run(updated)
        stored = get("r1")
        assert stored is not None
        updated = mark_delivery_delivered(stored)
        set_run(updated)
        delivered = get("r1")
        assert delivered is not None
        assert is_delivery_delivered(delivered)


# ---------------------------------------------------------------------------
# H3 (2026-11-09 audit): the transition table guards terminal rows
# ---------------------------------------------------------------------------


class TestTransitionGuards:
    def test_a_delivered_row_cannot_be_reopened(self):
        from agent.tools.subagent.registry.delivery_state import InvalidDeliveryTransitionError

        run = mark_delivery_delivered(mark_delivery_pending(_make_run()))

        for transition in (
            mark_delivery_pending,
            mark_delivery_in_progress,
            mark_delivery_suspended,
            lambda value: mark_delivery_failed(value, "late"),
            mark_delivery_discarded,
        ):
            with pytest.raises(InvalidDeliveryTransitionError):
                transition(run)

    def test_a_discarded_row_cannot_be_delivered(self):
        from agent.tools.subagent.registry.delivery_state import InvalidDeliveryTransitionError

        run = mark_delivery_discarded(mark_delivery_pending(_make_run()), reason="expired")

        with pytest.raises(InvalidDeliveryTransitionError):
            mark_delivery_delivered(run)

    def test_same_state_transitions_stay_idempotent(self):
        run = mark_delivery_delivered(mark_delivery_pending(_make_run()))

        again = mark_delivery_delivered(run)

        assert again.delivery.status == DeliveryStatus.DELIVERED

    def test_a_failed_row_can_be_retried(self):
        run = mark_delivery_failed(mark_delivery_pending(_make_run()), "transient")

        retried = mark_delivery_pending(run)

        assert retried.delivery.status == DeliveryStatus.PENDING
        assert retried.delivery.attempt_count == 1
