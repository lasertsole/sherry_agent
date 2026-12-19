"""Kill sub-agent runs with control-scope checks, reconciliation snapshots, and cascade support."""

import asyncio
from loguru import logger
from ..types.registry import SubagentRunRecord, ExecutionStatus, RunOutcome, RunOutcomeStatus
from ..registry import (
    get_run,
    set_run,
    cancel_task,
    wake_yield_if_all_children_settled,
    save_kill_reconciliation,
)
from ..registry.queries import get_run_by_child_session_key, list_runs_for_requester
from ..registry.generation import get_latest_run_by_child_session_key
from .controller import can_control_run


def resolve_kill_run_target(identifier: str) -> tuple[str, SubagentRunRecord | None]:
    """Resolve a kill identifier: run_id (UUID) or child_session_key.

    Returns ``(canonical_run_id, run)``; when nothing matches, returns
    ``(identifier, None)`` so callers can report the caller's input verbatim.
    """
    ident = str(identifier or "").strip()
    run = get_run(ident)
    if run is not None:
        return run.run_id, run
    by_child = get_run_by_child_session_key(ident)
    if by_child is None:
        by_child = get_latest_run_by_child_session_key(ident)
    if by_child is not None:
        return by_child.run_id, by_child
    return ident, None


def describe_missing_kill_target(identifier: str, requester_session_key: str | None = None) -> str:
    """Actionable not-found error for sessions_kill."""
    message = (
        f"No subagent found with run_id={identifier!r}, or it was already terminated. "
        "run_id is the UUID shown by `subagents_list` (a child_session_key is also accepted)."
    )
    try:
        runs = list_runs_for_requester(requester_session_key) if requester_session_key else []
        active = [
            run
            for run in runs
            if run.execution.status
            in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING, ExecutionStatus.INTERRUPTED)
        ]
        if active:
            pairs = "; ".join(f"{run.run_id} (child={run.child_session_key})" for run in active[:8])
            message += f" Active run_ids: {pairs}."
        else:
            message += " Active run_ids: none."
    except Exception:  # noqa: BLE001 - the hint is best-effort, never mask the kill result
        logger.debug("describe_missing_kill_target: active run lookup failed", exc_info=True)
    return message


def resolve_kill_target_state(run: SubagentRunRecord) -> str:
    """Determine if a run is 'killable', 'finalizing', or already 'terminal'."""
    if run.execution.status == ExecutionStatus.TERMINAL:
        return "terminal"
    if run.kill_reconciliation is not None and not run.kill_reconciliation.reconciled:
        # Kill reconciliation is in progress but not yet finalized
        return "finalizing"
    return "killable"


async def kill_subagent_run(
    run_id: str,
    reason: str = "killed",
    requester_session_key: str | None = None,
) -> SubagentRunRecord | None:
    """Kill a single sub-agent run: cancel its task, clear queues, and mark as KILLED."""
    run_id, run = resolve_kill_run_target(run_id)
    if run is None:
        logger.warning("kill_subagent_run: run {} not found", run_id)
        return None

    # Captured before the terminal transition: an INTERRUPTED run (paused on a
    # HITL prompt, or restored from disk after a restart) has no live child
    # agent whose ``finally`` would release its per-session state.
    was_interrupted = run.execution.status == ExecutionStatus.INTERRUPTED

    target_state = resolve_kill_target_state(run)
    if target_state == "terminal":
        logger.debug("kill_subagent_run: run {} already terminal", run_id)
        return run
    if target_state == "finalizing":
        logger.warning("kill_subagent_run: run {} is finalizing, waiting before kill", run_id)
        await asyncio.sleep(1.0)  # Brief grace period for reconciliation to complete
        refreshed = get_run(run_id)
        if refreshed is None:
            logger.warning("kill_subagent_run: run {} not found after finalizing wait", run_id)
            return None
        run = refreshed
        if run.execution.status == ExecutionStatus.TERMINAL:
            return run

    if requester_session_key:
        allowed, deny_reason = can_control_run(run, requester_session_key)
        if not allowed:
            logger.warning("kill_subagent_run: control denied for run {}: {}", run_id, deny_reason)
            return None

    from ..orphan.recovery import cancel_recovery

    cancel_recovery(run_id)

    save_kill_reconciliation(run_id)
    # cancel_task is keyed by run_id (task_refs.register_task) and is the whole
    # cancellation story: the child's background task is registered under its
    # run, never under its session key — a session-keyed clear would match
    # nothing and cancel nothing.
    cancel_task(run_id)

    from ..registry.lifecycle import complete_subagent_run

    outcome = RunOutcome(status=RunOutcomeStatus.KILLED, error=reason)
    updated = await complete_subagent_run(run_id, outcome)
    if updated is None:
        logger.warning("kill_subagent_run: complete_subagent_run returned None for {}", run_id)
        return get_run(run_id)

    updated = updated.model_copy(
        update={"aborted_last_run": True}
    )  # Flag for orphan recovery detection
    set_run(updated)

    if was_interrupted:
        from ..spawn.core import release_child_session_state

        release_child_session_state(updated)

    logger.info("Killed subagent run {}: reason={}", run_id, reason)
    return updated


async def kill_descendants_of_run(run_id: str, reason: str) -> list[SubagentRunRecord]:
    """Cascade-kill every live descendant of *run_id*, sparing the run itself.

    Used when a parent run ends without OK (timeout/kill/error): its children
    and grandchildren can never have their results collected, and each live one
    holds a SUBAGENT lane slot. Same guards as the cascade path — latest
    generation only, terminal runs skipped, control scope enforced — and
    fail-open per child is the caller's concern.
    """
    run = get_run(run_id)
    if run is None:
        return []
    killed: list[SubagentRunRecord] = []
    seen_keys: set[str] = set()
    for child in list_runs_for_requester(run.child_session_key):
        if child.child_session_key in seen_keys:
            continue
        latest = get_latest_run_by_child_session_key(child.child_session_key)
        if latest is None or latest.run_id != child.run_id:
            continue  # Skip stale generations — only cascade-kill the latest generation
        seen_keys.add(child.child_session_key)

        if child.execution.status == ExecutionStatus.TERMINAL:
            continue

        allowed, _ = can_control_run(child, run.child_session_key)
        if not allowed:
            logger.warning("Cascade kill skipped child {}: no control permission", child.run_id)
            continue

        killed.extend(
            await kill_subagent_run_with_cascade(
                child.run_id,
                reason=reason,
                cascade=True,
                requester_session_key=child.controller_session_key,
            )
        )
    return killed


async def kill_subagent_run_with_cascade(
    run_id: str,
    reason: str = "killed",
    cascade: bool = True,
    requester_session_key: str | None = None,
) -> list[SubagentRunRecord]:
    """Kill a sub-agent run and optionally cascade to all its descendants."""
    killed: list[SubagentRunRecord] = []

    original = run_id
    run_id, run = resolve_kill_run_target(run_id)
    if run is None:
        return killed
    if run_id != original:
        logger.info(
            "kill_subagent_run_with_cascade: resolved identifier {} to run_id {}",
            original,
            run_id,
        )

    if cascade:
        killed.extend(await kill_descendants_of_run(run_id, f"parent killed: {reason}"))

    result = await kill_subagent_run(run_id, reason, requester_session_key)
    if result is not None:
        killed.append(result)

    if run and killed:
        try:
            await wake_yield_if_all_children_settled(run.requester_session_key)
        except Exception as e:
            logger.warning("wake_yield failed for run {}: {}", run_id, e)

    return killed


def list_killable_children(session_key: str) -> list[SubagentRunRecord]:
    """List non-terminal child runs that are eligible for killing (PENDING included)."""
    children = list_runs_for_requester(session_key)
    return [
        c
        for c in children
        if c.execution.status
        in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING, ExecutionStatus.INTERRUPTED)
    ]


async def kill_subagent_run_admin(
    run_id: str, reason: str = "admin_kill"
) -> SubagentRunRecord | None:
    """Admin kill that bypasses requester-session-key checks."""
    return await kill_subagent_run(run_id, reason=reason)


async def kill_all_controlled_subagent_runs(
    requester_session_key: str,
    reason: str = "kill_all",
) -> list[SubagentRunRecord]:
    """Kill all killable children belonging to the given requester session."""
    killable = list_killable_children(requester_session_key)
    if not killable:
        return []

    first = get_run(killable[0].run_id)
    if first:
        allowed, deny_reason = can_control_run(first, requester_session_key)
        if not allowed:
            logger.warning(
                "kill_all: control denied for {}: {}", requester_session_key, deny_reason
            )
            return []

    killed: list[SubagentRunRecord] = []
    for child in killable:
        result = await kill_subagent_run(
            child.run_id,
            reason=reason,
            requester_session_key=requester_session_key,
        )
        if result is not None:
            killed.append(result)
    if killed:
        try:
            await wake_yield_if_all_children_settled(requester_session_key)
        except Exception as e:
            logger.warning("wake_yield failed for session {}: {}", requester_session_key, e)
    return killed
