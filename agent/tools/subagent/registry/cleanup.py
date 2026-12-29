"""Cleanup decision logic: determines whether a finished sub-agent's session and attachments should be removed.

Implements a 3-way branching strategy: defer-descendants / give-up / cleanup.
"""

import time
from ..types.registry import SubagentRunRecord, DeliveryStatus, ExecutionStatus
from ..config import get_config


def resolve_cleanup_completion_reason(run: SubagentRunRecord) -> str | None:
    """Return a cleanup reason string if the run's delivery reached a terminal state, else None."""
    if run.delivery.status == DeliveryStatus.DELIVERED:
        return "delivered"
    if run.delivery.status == DeliveryStatus.DISCARDED:
        return "discarded"
    if run.delivery.status == DeliveryStatus.NOT_REQUIRED:
        return "not_required"
    return None


_TERMINAL_STEP_STATUSES = frozenset({"done", "failed", "skipped", "cancelled"})


def _chain_cleanup_blocker(run: SubagentRunRecord) -> str | None:
    """Return why a chain run must retain its shared session (None = allowed).

    Head/intermediate runs always keep the thread for the next step. A chain
    tail may clean only once every step in its chain is terminal and any
    branch children have already been forked (they still need the checkpoint).
    """
    position = getattr(run, "chain_position", None)
    if position in ("head", "intermediate"):
        return "chain_continues"
    if position != "tail" or not run.flow_id or not run.chain_id:
        return None
    try:
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store

        flow = taskflow_store.get_flow_by_id_sync(run.flow_id)
    except Exception:
        return None
    if flow is None:
        return None
    steps = list((flow.get("state") or {}).get("steps") or [])
    chain_steps = [
        step
        for step in steps
        if isinstance(step, dict) and str(step.get("chain_id") or "") == run.chain_id
    ]
    if not chain_steps:
        return None
    if any(str(step.get("status") or "") not in _TERMINAL_STEP_STATUSES for step in chain_steps):
        return "chain_waiting"
    tail_step_id = str(getattr(run, "step_id", None) or "")
    tail = next(
        (step for step in chain_steps if str(step.get("step_id") or "") == tail_step_id),
        None,
    )
    if tail is not None:
        tail_id = str(tail.get("step_id") or "")
        children = [
            step
            for step in steps
            if isinstance(step, dict)
            and tail_id in {str(dep) for dep in (step.get("depends_on") or [])}
        ]
        if len(children) > 1:
            for child in children:
                status = str(child.get("status") or "")
                if status not in _TERMINAL_STEP_STATUSES and not child.get("child_session_key"):
                    return "chain_fork_pending"
    return None


def resolve_deferred_cleanup_decision(run: SubagentRunRecord) -> tuple[bool, str]:
    """Decide whether cleanup can proceed now or must be deferred.

    Returns (should_cleanup, reason). Cleanup is deferred when descendants are still
    active, or when the delivery has not yet reached a terminal or expired state.
    Linear-chain runs keep their shared checkpoint until the chain is terminal.
    """
    if run.cleanup == "keep":
        return False, "cleanup=keep"

    chain_blocker = _chain_cleanup_blocker(run)
    if chain_blocker is not None:
        return False, chain_blocker

    reason = resolve_cleanup_completion_reason(run)
    if reason is not None:
        return True, reason

    from .queries import count_active_descendant_runs

    active_descendants = count_active_descendant_runs(run.child_session_key)
    if active_descendants > 0:
        return False, "defer_descendants"

    config = get_config()
    now = time.monotonic()

    if run.delivery.attempt_count >= config.max_announce_retry_count:
        if run.delivery.status in (DeliveryStatus.FAILED, DeliveryStatus.SUSPENDED):
            return True, "give_up_max_retries"

    if run.execution.ended_at is not None:
        elapsed_ms = (now - run.execution.ended_at) * 1000
        if elapsed_ms > config.announce_hard_expiry_ms:
            return True, "give_up_hard_expiry"

    return False, f"delivery_status={run.delivery.status}"


def should_cleanup_run(run: SubagentRunRecord) -> bool:
    """Return True if the run is terminal and cleanup is not deferred or already done."""
    if run.cleanup_completed_at is not None:
        return False
    if run.execution.status != ExecutionStatus.TERMINAL:
        return False
    should, _ = resolve_deferred_cleanup_decision(run)
    return should
