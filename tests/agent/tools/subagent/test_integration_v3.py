"""Integration tests for robustness-plan-v3 features across phases.

Tests end-to-end flows that span multiple modules:
- Structured-output prompt/validation across spawn and TaskFlow
- Kill arbitration → lifecycle → announce suppression
- Terminal generation guard → lifecycle → settle-wake
- Delivery dual-path routing
- Orphan recovery → reclassify → finalize
- Progress hooks full lifecycle
"""

import pytest

from agent.tools.subagent.types.registry import (
    SubagentRunRecord,
    ExecutionState,
    ExecutionStatus,
    CompletionState,
    CompletionDeliveryState,
    DeliveryStatus,
    RunOutcome,
    RunOutcomeStatus,
    KillReconciliationState,
)
from agent.tools.subagent.types.capability import SubagentSessionRole
from agent.tools.subagent.registry.memory import set_run, clear
from agent.tools.subagent.registry.terminal_gen import TerminalGenerationTracker
from agent.tools.subagent.registry.settle_wake import RequesterSettleWakeBatch, SettleWakeState
from agent.tools.subagent.registry.work_admission import set_draining, _root_work_tasks
from agent.tools.subagent.structured_output import build_structured_output_prompt
from agent.tools.subagent.spawn.runtime_isolation import (
    resolve_runtime_isolation,
    validate_runtime_isolation,
)
from agent.tools.subagent.spawn.origin_routing import resolve_requester_origin_for_child
from agent.tools.subagent.spawn.gateway_dispatch import resolve_least_privilege_scopes
from agent.tools.subagent.control.kill import resolve_kill_target_state
from agent.tools.subagent.control.list import is_subagent_run_visible_to_session
from agent.tools.subagent.announce.idempotency import build_idempotency_key
from agent.tools.subagent.announce.output import build_child_completion_findings
from agent.tools.subagent.registry.lifecycle import (
    _should_suspend_pending_final_delivery,
    _should_retain_attachments,
    _arbitrate_kill_vs_completion,
)
from agent.tools.subagent.orphan.recovery import evaluate_recovery_gate, reclassify_legacy_timeout
from agent.tools.subagent.hooks.progress import (
    fire_spawned_hook,
    fire_ended_hook,
)


pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean():
    clear()
    set_draining(False)
    _root_work_tasks.clear()
    from agent.tools.subagent.hooks import progress as _progress

    _progress._spawned_hooks.clear()
    _progress._progress_hooks.clear()
    _progress._ended_hooks.clear()
    yield
    clear()
    set_draining(False)
    for t in list(_root_work_tasks):
        if not t.done():
            t.cancel()
    _root_work_tasks.clear()
    _progress._spawned_hooks.clear()
    _progress._progress_hooks.clear()
    _progress._ended_hooks.clear()


class TestStructuredOutputIntegration:
    """Structured-output helpers survive the swarm removal (pure utilities)."""

    def test_structured_output_prompt_integration(self):
        schema = {"type": "object", "properties": {"result": {"type": "string"}}}
        prompt = build_structured_output_prompt(schema)
        assert "JSON schema" in prompt
        assert "result" in prompt


class TestGenerationGuardLifecycle:
    """Phase 3: Terminal generation guard + kill arbitration + settle-wake."""

    def test_generation_guard_blocks_stale_callback(self):
        tracker = TerminalGenerationTracker()
        tracker.register_expected("r1", 5)
        assert tracker.is_callback_current("r1", 3) is False
        assert tracker.is_callback_current("r1", 5) is True

    def test_kill_vs_completion_provider_wins(self):
        kr = KillReconciliationState(
            snapshot_execution=ExecutionState(
                outcome=RunOutcome(status=RunOutcomeStatus.KILLED),
            ),
            reconciled=False,
        )
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            kill_reconciliation=kr,
            completion=CompletionState(result_text="done"),
        )
        result = _arbitrate_kill_vs_completion(run, RunOutcome(status=RunOutcomeStatus.OK))
        assert result.kill_reconciliation is not None
        assert result.kill_reconciliation.reconciled is True
        assert result.suppress_completion_delivery is False

    def test_kill_vs_completion_kill_wins(self):
        kr = KillReconciliationState(
            snapshot_execution=ExecutionState(
                outcome=RunOutcome(status=RunOutcomeStatus.KILLED),
            ),
            reconciled=False,
        )
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            kill_reconciliation=kr,
        )
        result = _arbitrate_kill_vs_completion(run, RunOutcome(status=RunOutcomeStatus.ERROR))
        assert result.kill_reconciliation is not None
        assert result.kill_reconciliation.reconciled is True

    def test_settle_wake_batch_lifecycle(self):
        batch = RequesterSettleWakeBatch()
        batch.register_run_for_settle("r1", "parent1")
        assert batch._state["parent1"] == SettleWakeState.IDLE

        batch.transition_batch("parent1", "child_completed")
        assert batch._state["parent1"] == SettleWakeState.COMPLETING

        batch.transition_batch("parent1", "all_settled")
        assert batch._state["parent1"] == SettleWakeState.SETTLED

        batch.transition_batch("parent1", "woke")
        assert batch._state["parent1"] == SettleWakeState.DONE

        batch.retire_after_settle("parent1")
        assert "parent1" not in batch._state

    def test_suspend_delivery_conditions(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            cleanup="keep",
            ended_reason="complete",
            expects_completion_message=True,
            execution=ExecutionState(outcome=RunOutcome(status=RunOutcomeStatus.OK)),
            delivery=CompletionDeliveryState(status=DeliveryStatus.PENDING),
        )
        assert _should_suspend_pending_final_delivery(run) is True

        run2 = run.model_copy(update={"cleanup": "delete"})
        assert _should_suspend_pending_final_delivery(run2) is False

    def test_retain_attachments_integration(self):
        run_keep = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            cleanup="keep",
        )
        assert _should_retain_attachments(run_keep) is True

        run_delete = SubagentRunRecord(
            run_id="r3",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            cleanup="delete",
        )
        assert _should_retain_attachments(run_delete) is False


class TestDeliveryDualPathIntegration:
    """Phase 4: Sub→sub internal injection vs sub→user completion message."""

    def test_idempotency_with_suffix(self):
        k1 = build_idempotency_key("r1", 0)
        k2 = build_idempotency_key("r1", 0, suffix="wake")
        assert k1 != k2

    def test_sub_to_sub_findings_format(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="agent:main:subagent:child",
            requester_session_key="agent:main:subagent:parent",
            task="build",
            label="builder",
            execution=ExecutionState(outcome=RunOutcome(status=RunOutcomeStatus.OK)),
            completion=CompletionState(result_text="Built successfully"),
        )
        findings = build_child_completion_findings(run)
        assert "builder" in findings
        assert "ok" in findings

    def test_sub_to_user_findings_format(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="agent:main:subagent:child",
            requester_session_key="agent:main:session:user1",
            task="build",
            label="builder",
            execution=ExecutionState(outcome=RunOutcome(status=RunOutcomeStatus.OK)),
            completion=CompletionState(result_text="Built successfully"),
        )
        findings = build_child_completion_findings(run)
        assert "builder" in findings


class TestControlPrecisionIntegration:
    """Phase 5: Kill target-state + visibility."""

    def test_kill_target_state_flow(self):
        running_run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            execution=ExecutionState(status=ExecutionStatus.RUNNING),
        )
        assert resolve_kill_target_state(running_run) == "killable"

        terminal_run = SubagentRunRecord(
            run_id="r2",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            execution=ExecutionState(
                status=ExecutionStatus.TERMINAL, outcome=RunOutcome(status=RunOutcomeStatus.OK)
            ),
        )
        assert resolve_kill_target_state(terminal_run) == "terminal"

        kr = KillReconciliationState(reconciled=False)
        finalizing_run = SubagentRunRecord(
            run_id="r3",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            execution=ExecutionState(status=ExecutionStatus.RUNNING),
            kill_reconciliation=kr,
        )
        assert resolve_kill_target_state(finalizing_run) == "finalizing"

    def test_visibility_filtering(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            controller_session_key="controller1",
        )
        assert is_subagent_run_visible_to_session(run, "controller1") is True
        assert is_subagent_run_visible_to_session(run, "parent") is True
        assert is_subagent_run_visible_to_session(run, "other") is False


class TestSpawnPrecisionIntegration:
    """Phase 6: Runtime isolation + origin routing + scope resolution."""

    def test_runtime_isolation_blocks_cross_runtime(self):
        cfg = resolve_runtime_isolation("agent:main:session:p1", agent_id="other")
        ok, reason = validate_runtime_isolation(cfg)
        assert ok is False
        assert "Cross-runtime" in reason

    def test_origin_routing_integration(self):
        origin = resolve_requester_origin_for_child("agent:main:session:p1")
        assert origin.channel == "agent"
        assert origin.account_id is not None

    def test_least_privilege_scopes_by_role(self):
        orch_scopes = resolve_least_privilege_scopes("main", SubagentSessionRole.ORCHESTRATOR)
        leaf_scopes = resolve_least_privilege_scopes("main", SubagentSessionRole.LEAF)
        assert len(orch_scopes) > len(leaf_scopes)
        assert "subagent:spawn" in orch_scopes
        assert "subagent:spawn" not in leaf_scopes


class TestOrphanRecoveryIntegration:
    """Phase 7: Orphan evaluation → reclassify → finalize."""

    def test_recovery_gate_wedged(self):
        import time

        old_time = time.monotonic() - 100000
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            execution=ExecutionState(started_at=old_time),
        )
        assert evaluate_recovery_gate(run) == "wedged"

    def test_recovery_gate_aborted(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            aborted_last_run=True,
        )
        assert evaluate_recovery_gate(run) == "aborted_last_run"

    def test_reclassify_legacy_timeout_integration(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            aborted_last_run=True,
            ended_reason="timeout",
            execution=ExecutionState(
                status=ExecutionStatus.TERMINAL, outcome=RunOutcome(status=RunOutcomeStatus.TIMEOUT)
            ),
        )
        set_run(run)
        result = reclassify_legacy_timeout(run)
        assert result is not None
        assert result.ended_reason == "interrupted"
        assert result.execution.status == ExecutionStatus.INTERRUPTED


class TestProgressHooksFullLifecycle:
    """Phase 7: Full spawned → progress → ended hook lifecycle."""

    @pytest.mark.asyncio
    async def test_full_hook_lifecycle(self):
        events = []

        async def on_spawned(run):
            events.append(("spawned", run.run_id))

        async def on_progress(run, msg):
            events.append(("progress", msg))

        async def on_ended(run):
            events.append(("ended", run.run_id))

        from agent.tools.subagent.hooks import progress as _progress

        _progress._spawned_hooks.append(on_spawned)
        _progress._progress_hooks.append(on_progress)
        _progress._ended_hooks.append(on_ended)

        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
        )
        await fire_spawned_hook(run)
        from agent.tools.subagent.hooks.progress import fire_progress_hook

        await fire_progress_hook(run, "50% done")
        await fire_ended_hook(run)

        assert events == [
            ("spawned", "r1"),
            ("progress", "50% done"),
            ("ended", "r1"),
        ]

    @pytest.mark.asyncio
    async def test_hooks_exception_isolation_in_lifecycle(self):
        events = []

        async def bad_hook(run):
            raise RuntimeError("fail")

        async def good_hook(run):
            events.append("ok")

        from agent.tools.subagent.hooks import progress as _progress

        _progress._spawned_hooks.append(bad_hook)
        _progress._spawned_hooks.append(good_hook)
        await fire_spawned_hook(
            SubagentRunRecord(
                run_id="r1", child_session_key="child", requester_session_key="parent", task="test"
            )
        )
        assert "ok" in events


class TestRunRecordFields:
    """Verify the SubagentRunRecord fields from v3 plan."""

    def test_suppress_completion_delivery_field(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            suppress_completion_delivery=True,
        )
        assert run.suppress_completion_delivery is True

    def test_retain_attachments_on_keep_field(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            retain_attachments_on_keep=True,
        )
        assert run.retain_attachments_on_keep is True

    def test_transcript_target_field(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
        )
        assert run.execution.transcript_target is None
        updated = run.model_copy(
            update={
                "execution": run.execution.model_copy(
                    update={"transcript_target": "target_session"}
                ),
            }
        )
        assert updated.execution.transcript_target == "target_session"

    def test_kill_reconciliation_field(self):
        kr = KillReconciliationState(reconciled=False, killed_at=100.0)
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="child",
            requester_session_key="parent",
            task="test",
            kill_reconciliation=kr,
        )
        assert run.kill_reconciliation is not None
        assert run.kill_reconciliation.killed_at == 100.0
