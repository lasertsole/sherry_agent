from typing import Any

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from agent.tools.subagent.announce.delivery import (
    deliver_subagent_announcement,
    _is_already_delivered,
    _mark_delivered,
    _check_delivery_mirror,
    _build_delivery_context,
    _deliver_internal_injection,
    _deliver_completion_message,
    _delivered_keys,
    _delivery_mirror,
)
from agent.tools.subagent.announce.idempotency import build_idempotency_key
from agent.tools.subagent.types.registry import (
    SubagentRunRecord,
    ExecutionState,
    ExecutionStatus,
    CompletionState,
    CompletionDeliveryState,
    DeliveryStatus,
    RunOutcome,
    RunOutcomeStatus,
)
from agent.tools.subagent.types.delivery import DeliveryContext


pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean():
    _delivered_keys.clear()
    _delivery_mirror.clear()
    from agent.tools.subagent.registry.memory import clear

    clear()
    yield
    _delivered_keys.clear()
    _delivery_mirror.clear()
    clear()


def _make_run(**overrides: Any) -> SubagentRunRecord:
    defaults: dict[str, Any] = dict(
        run_id="r1",
        child_session_key="agent:main:subagent:abc",
        requester_session_key="agent:main:session:p1",
        task="test task",
        label="worker-1",
        execution=ExecutionState(
            status=ExecutionStatus.TERMINAL,
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
        ),
        completion=CompletionState(result_text="All done"),
        delivery=CompletionDeliveryState(status=DeliveryStatus.PENDING),
    )
    defaults.update(overrides)
    return SubagentRunRecord(**defaults)


class TestIsAlreadyDelivered:
    def test_not_delivered(self):
        run = _make_run()
        assert _is_already_delivered(run) is False

    def test_delivered(self):
        run = _make_run()
        _mark_delivered(run)
        assert _is_already_delivered(run) is True


class TestMarkDelivered:
    def test_marks_key(self):
        run = _make_run()
        _mark_delivered(run)
        key = build_idempotency_key(run.run_id, run.generation)
        assert key in _delivered_keys

    def test_evicts_oldest_half_when_capacity_exceeded(self):
        from agent.tools.subagent.announce import delivery as delivery_mod

        assert delivery_mod._DELIVERED_KEYS_MAX == 10000
        assert delivery_mod._DELIVERED_KEYS_EVICT_HALF == 5000
        _delivered_keys.update(f"old:{i}" for i in range(delivery_mod._DELIVERED_KEYS_MAX))
        run = _make_run()
        _mark_delivered(run)
        # _delivered_keys is a set, so eviction drops an arbitrary half rather
        # than strictly the oldest; only the bounded size is guaranteed.
        assert len(_delivered_keys) == delivery_mod._DELIVERED_KEYS_EVICT_HALF + 1
        assert any(k.startswith("old:") for k in _delivered_keys)


class TestCheckDeliveryMirror:
    def test_first_delivery_not_mirror(self):
        run = _make_run()
        assert _check_delivery_mirror(run) is False

    def test_duplicate_detected(self):
        run = _make_run()
        _check_delivery_mirror(run)
        assert _check_delivery_mirror(run) is True

    def test_different_run_not_mirror(self):
        run1 = _make_run(run_id="r1")
        run2 = _make_run(run_id="r2", child_session_key="agent:main:subagent:different")
        _check_delivery_mirror(run1)
        assert _check_delivery_mirror(run2) is False


class TestBuildDeliveryContext:
    def test_subagent_to_user(self):
        run = _make_run()
        ctx = _build_delivery_context(run)
        assert ctx.requester_session_key == "agent:main:session:p1"
        assert ctx.child_session_key == "agent:main:subagent:abc"
        assert ctx.task == "test task"
        assert ctx.result_text == "All done"
        assert ctx.run_id == "r1"

    def test_subagent_to_subagent(self):
        run = _make_run()
        with patch("agent.tools.subagent.announce.origin.resolve_announce_origin") as mock_origin:
            mock_origin.return_value = MagicMock(is_requester_subagent=True)
            ctx = _build_delivery_context(run)
            assert ctx.is_requester_subagent is True


class TestDeliverInternalInjection:
    @pytest.mark.asyncio
    async def test_internal_injection_format(self):
        ctx = DeliveryContext(
            requester_session_key="agent:main:subagent:parent",
            child_session_key="agent:main:subagent:child",
            task="test",
            result_text="summary",
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
            run_id="r1",
            is_requester_subagent=True,
        )
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            await _deliver_internal_injection(ctx)
            mock_bus.publish_internal.assert_called_once()
            msg = mock_bus.publish_internal.call_args[0][0]
            assert msg.metadata["internal"] is True
            assert "Subagent Internal" in msg.content


class TestDeliverCompletionMessage:
    @pytest.mark.asyncio
    async def test_completion_message_format(self):
        ctx = DeliveryContext(
            requester_session_key="agent:main:session:user1",
            child_session_key="agent:main:subagent:child",
            child_label="worker-1",
            task="test",
            result_text="All done",
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
            run_id="r1",
            is_requester_subagent=False,
        )
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            await _deliver_completion_message(ctx)
            msg = mock_bus.publish_internal.call_args[0][0]
            assert "Subagent Task" in msg.content
            assert "review" in msg.content
            assert "internal" not in msg.metadata

    @pytest.mark.asyncio
    async def test_completion_delivery_scales_with_the_model_budget(self):
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            scaled = DeliveryContext(
                requester_session_key="agent:main:session:user1",
                child_session_key="agent:main:subagent:child",
                task="test",
                result_text="x" * 6000,
                outcome=RunOutcome(status=RunOutcomeStatus.OK),
                run_id="r1",
                max_output_tokens=16384,
            )
            await _deliver_completion_message(scaled)
            assert "x" * 6000 in mock_bus.publish_internal.call_args[0][0].content

            legacy = DeliveryContext(
                requester_session_key="agent:main:session:user1",
                child_session_key="agent:main:subagent:child",
                task="test",
                result_text="x" * 6000,
                outcome=RunOutcome(status=RunOutcomeStatus.OK),
                run_id="r1",
            )
            await _deliver_completion_message(legacy)
            content = mock_bus.publish_internal.call_args[0][0].content
            assert "x" * 6000 not in content
            assert "[truncated]" in content

    @pytest.mark.asyncio
    async def test_completion_message_killed(self):
        ctx = DeliveryContext(
            requester_session_key="agent:main:session:user1",
            child_session_key="agent:main:subagent:child",
            task="test",
            outcome=RunOutcome(status=RunOutcomeStatus.KILLED),
            run_id="r1",
            is_requester_subagent=False,
        )
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            await _deliver_completion_message(ctx)
            msg = mock_bus.publish_internal.call_args[0][0]
            assert "killed" in msg.content

    @pytest.mark.asyncio
    async def test_a_first_turn_timeout_points_at_the_transcript_reader(self):
        """No partial result text → the checkpoint reader is the only lead."""
        ctx = DeliveryContext(
            requester_session_key="agent:main:session:user1",
            child_session_key="agent:main:subagent:child",
            task="test",
            outcome=RunOutcome(status=RunOutcomeStatus.TIMEOUT),
            run_id="r1",
            is_requester_subagent=False,
        )
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            await _deliver_completion_message(ctx)
            msg = mock_bus.publish_internal.call_args[0][0]
            assert "timed out" in msg.content
            assert "sessions_messages" in msg.content
            assert 'target_session_key="agent:main:subagent:child"' in msg.content
            assert "Partial work may be available" in msg.content

    @pytest.mark.asyncio
    async def test_a_later_turn_timeout_keeps_its_partial_result_unhinted(self):
        """A goal-loop turn timeout already carries the previous turn's text."""
        ctx = DeliveryContext(
            requester_session_key="agent:main:session:user1",
            child_session_key="agent:main:subagent:child",
            task="test",
            result_text="everything worked up to the last step",
            outcome=RunOutcome(status=RunOutcomeStatus.TIMEOUT),
            run_id="r1",
            is_requester_subagent=False,
        )
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            await _deliver_completion_message(ctx)
            msg = mock_bus.publish_internal.call_args[0][0]
            assert "everything worked up to the last step" in msg.content
            assert "sessions_messages" not in msg.content, (
                "a partial result already answers the question — no pointer needed"
            )

    @pytest.mark.asyncio
    async def test_a_completed_run_is_never_hinted(self):
        """The hint is timeout-only: a clean completion has nothing to recover."""
        ctx = DeliveryContext(
            requester_session_key="agent:main:session:user1",
            child_session_key="agent:main:subagent:child",
            task="test",
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
            run_id="r1",
            is_requester_subagent=False,
        )
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            await _deliver_completion_message(ctx)
            msg = mock_bus.publish_internal.call_args[0][0]
            assert "sessions_messages" not in msg.content

    @pytest.mark.asyncio
    async def test_completion_message_error(self):
        ctx = DeliveryContext(
            requester_session_key="agent:main:session:user1",
            child_session_key="agent:main:subagent:child",
            task="test",
            outcome=RunOutcome(status=RunOutcomeStatus.ERROR, error="crash"),
            run_id="r1",
            is_requester_subagent=False,
        )
        mock_bus = MagicMock()
        mock_bus.publish_internal = AsyncMock()
        with patch("agent.tools.subagent.events.get_event_bus", return_value=mock_bus):
            await _deliver_completion_message(ctx)
            msg = mock_bus.publish_internal.call_args[0][0]
            assert "crash" in msg.content


class TestDeliverSubagentAnnouncement:
    @pytest.mark.asyncio
    async def test_skips_already_delivered(self):
        run = _make_run()
        _mark_delivered(run)
        result = await deliver_subagent_announcement(run)
        assert result.success is True

    @pytest.mark.asyncio
    async def test_skips_mirror_hit(self):
        run = _make_run()
        _check_delivery_mirror(run)
        result = await deliver_subagent_announcement(run)
        assert result.success is True

    @pytest.mark.asyncio
    async def test_skips_non_required(self):
        run = _make_run(
            completion=CompletionState(required=False),
            delivery=CompletionDeliveryState(status=DeliveryStatus.NOT_REQUIRED),
        )
        from agent.tools.subagent.registry.memory import set_run

        set_run(run)
        result = await deliver_subagent_announcement(run)
        assert result.success is True
