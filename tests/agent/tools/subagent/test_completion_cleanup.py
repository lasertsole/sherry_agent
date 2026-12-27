from agent.tools.subagent.registry.completion import (
    should_update_run_outcome,
    resolve_finalized_task_state,
    resolve_lifecycle_outcome,
)
from agent.tools.subagent.registry.cleanup import (
    resolve_cleanup_completion_reason,
    resolve_deferred_cleanup_decision,
)
from agent.tools.subagent.types.registry import (
    SubagentRunRecord,
    RunOutcome,
    RunOutcomeStatus,
    ExecutionState,
    DeliveryStatus,
    CompletionDeliveryState,
)
from agent.tools.subagent.types.lifecycle import LifecycleEndedReason


import pytest

pytestmark = [pytest.mark.unit]


class TestCompletion:
    def test_should_update_from_none(self):
        assert should_update_run_outcome(None, RunOutcome(status=RunOutcomeStatus.OK))

    def test_should_not_update_from_ok_to_unknown(self):
        assert not should_update_run_outcome(
            RunOutcome(status=RunOutcomeStatus.OK),
            RunOutcome(status=RunOutcomeStatus.UNKNOWN),
        )

    def test_should_update_from_unknown_to_ok(self):
        assert should_update_run_outcome(
            RunOutcome(status=RunOutcomeStatus.UNKNOWN),
            RunOutcome(status=RunOutcomeStatus.OK),
        )

    def test_resolve_finalized_ok(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="c",
            requester_session_key="p",
            task="t",
            execution=ExecutionState(outcome=RunOutcome(status=RunOutcomeStatus.OK)),
        )
        result = resolve_finalized_task_state(run)
        assert result["ended_reason"] == LifecycleEndedReason.COMPLETE
        assert result["terminal_state"] == "succeeded"

    def test_resolve_finalized_timeout(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="c",
            requester_session_key="p",
            task="t",
            execution=ExecutionState(outcome=RunOutcome(status=RunOutcomeStatus.TIMEOUT)),
        )
        result = resolve_finalized_task_state(run)
        assert result["ended_reason"] == LifecycleEndedReason.TIMEOUT

    def test_resolve_finalized_no_outcome(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="c",
            requester_session_key="p",
            task="t",
        )
        result = resolve_finalized_task_state(run)
        assert result["ended_reason"] == LifecycleEndedReason.ORPHANED

    def test_resolve_lifecycle_outcome(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="c",
            requester_session_key="p",
            task="t",
            execution=ExecutionState(
                outcome=RunOutcome(status=RunOutcomeStatus.ERROR, error="fail")
            ),
        )
        assert resolve_lifecycle_outcome(run) == RunOutcomeStatus.ERROR


class TestCleanup:
    def test_delivered_cleanup(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="c",
            requester_session_key="p",
            task="t",
            delivery=CompletionDeliveryState(status=DeliveryStatus.DELIVERED),
        )
        assert resolve_cleanup_completion_reason(run) == "delivered"

    def test_deferred_cleanup_keep(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="c",
            requester_session_key="p",
            task="t",
            cleanup="keep",
        )
        should, reason = resolve_deferred_cleanup_decision(run)
        assert not should
        assert "keep" in reason

    def test_deferred_cleanup_delivered(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="c",
            requester_session_key="p",
            task="t",
            delivery=CompletionDeliveryState(status=DeliveryStatus.DELIVERED),
        )
        should, reason = resolve_deferred_cleanup_decision(run)
        assert should


@pytest.mark.asyncio
async def test_cleanup_uses_latest_delivery_after_announce(monkeypatch):
    """The cleanup decision must not inspect the pre-announce run snapshot."""
    import agent.tools.subagent.registry.lifecycle as lifecycle
    import agent.tools.subagent.registry.queries as queries
    from agent.tools.subagent.types.registry import (
        CompletionState,
        ExecutionState,
        ExecutionStatus,
    )

    stale = SubagentRunRecord(
        run_id="run-stale-delivery",
        child_session_key="child-stale",
        requester_session_key="agent:main:session:parent",
        task="t",
        cleanup="delete",
        execution=ExecutionState(status=ExecutionStatus.TERMINAL),
        completion=CompletionState(required=True, result_text="done"),
        delivery=CompletionDeliveryState(status=DeliveryStatus.PENDING),
    )
    delivered = stale.model_copy(
        update={
            "delivery": CompletionDeliveryState(
                status=DeliveryStatus.DELIVERED,
                delivered_at=1.0,
                announced_at=1.0,
            )
        }
    )
    calls: dict[str, object] = {}

    async def _fake_announce(run):
        calls["announce"] = run.run_id

    async def _fake_finalize(run, reason):
        calls["finalize"] = (run.run_id, run.delivery.status, reason)

    class _SettleBatch:
        def register_run_for_settle(self, *_args, **_kwargs):
            pass

        async def complete_batch(self, *_args, **_kwargs):
            return False

        def retire_after_settle(self, *_args, **_kwargs):
            pass

    monkeypatch.setattr(lifecycle, "run_subagent_announce_flow", _fake_announce)
    monkeypatch.setattr(
        lifecycle, "get_run", lambda rid: delivered if rid == stale.run_id else None
    )
    monkeypatch.setattr(lifecycle, "_finalize_cleanup", _fake_finalize)
    monkeypatch.setattr(lifecycle, "get_settle_wake_batch", lambda: _SettleBatch())
    monkeypatch.setattr(queries, "count_active_descendant_runs", lambda _key: 0)

    await lifecycle._start_announce_cleanup_flow(stale)

    assert calls["announce"] == stale.run_id
    assert calls["finalize"] == (stale.run_id, DeliveryStatus.DELIVERED, "delivered")
