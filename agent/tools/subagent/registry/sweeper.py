"""Background sweeper daemon: periodically recovers orphans, retries suspended deliveries, detects stale runs, fails dead DISPATCHED TaskFlow steps, pressure-prunes, and persists to disk."""

# allow: SIZE_OK — every scanner shares one sweep loop, one backoff, and one
# persist; forking the TaskFlow scans into another module would split the
# lifecycle they are driven by.

import asyncio
import time
from loguru import logger
from runtime.process.periodic_backoff import PeriodicBackoff
from runtime.event_wait import WakeSubscription
from ..config import get_config
from ..types.registry import ExecutionStatus
from .completion_events import subscribe_run_terminal, unsubscribe_run_terminal

_backoff: PeriodicBackoff | None = None

#: Minimum spacing between two EVENT-driven sweeps. A burst of terminal
#: transitions (a dispatch wave finishing) must coalesce into one sweep: the
#: sweep is intentionally heavy (registry scan, TaskFlow GC, disk + git), so an
#: unbounded wake-per-completion would multiply that work by the child count.
#: The fallback interval (``sweeper_interval_seconds``) is unchanged and is the
#: real cadence; this floor only bounds the event fast path.
_EVENT_SWEEP_MIN_SPACING_SECONDS = 5.0

#: The loop's live subscription to terminal transitions (one per sweep loop).
_sweep_subscription: WakeSubscription | None = None


def _get_backoff() -> PeriodicBackoff:
    """Lazily build the sweeper's backoff state from the configured base interval (avoids reading config at import time)."""
    global _backoff
    if _backoff is None:
        _backoff = PeriodicBackoff(base_interval=float(get_config().sweeper_interval_seconds))
    return _backoff


def _subscribe_terminal_events() -> WakeSubscription | None:
    """Subscribe the loop to run terminal transitions; None keeps pure polling."""
    try:
        return subscribe_run_terminal(None)
    except Exception:  # noqa: BLE001 - the fallback interval still sweeps
        logger.debug("Sweeper: terminal-event subscription unavailable", exc_info=True)
        return None


async def _wait_for_trigger(subscription: WakeSubscription | None, interval: float) -> bool:
    """Wait for the fallback interval OR a terminal notification.

    The fallback timer is an explicit ``asyncio.sleep`` task (not a wait_for
    timeout) so the loop keeps its historical cadence — and the one primitive
    the backoff tests patch.

    :returns: True when a notification woke the loop, False when the interval
        elapsed first.
    """
    if subscription is None:
        await asyncio.sleep(interval)
        return False
    if subscription.is_set():
        # A transition landed before the loop started waiting (or between the
        # previous sweep and this call): consume it and sweep now.
        subscription.rearm()
        return True
    # Re-arm BEFORE suspending. A notification from this loop is synchronous,
    # and a cross-thread one is queued onto this loop by ``wake`` — neither can
    # slip between the re-arm and the event task's first check.
    subscription.rearm()
    sleep_task = asyncio.ensure_future(asyncio.sleep(interval))
    event_task = asyncio.ensure_future(subscription.wait(interval))
    try:
        done, _pending = await asyncio.wait(
            {sleep_task, event_task}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        for task in (sleep_task, event_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(sleep_task, event_task, return_exceptions=True)
    # Consume the wake that ended the wait; a transition DURING the coming
    # sweep sets the event again and is picked up at the top of the next
    # iteration (subject to the coalescing floor below).
    subscription.rearm()
    return event_task in done and not event_task.cancelled()


async def _wait_for_event_spacing(last_sweep_finished: float | None) -> None:
    """Coalesce a burst of terminal notifications into one sweep.

    A DEGRADED loop keeps its backoff cadence: while the backoff has recorded
    consecutive failures, a notification may not accelerate the loop past the
    current backoff interval (the backoff exists to stop hammering a broken
    subsystem, and an event burst is not evidence that it recovered).
    """
    if last_sweep_finished is None:
        return
    floor = _EVENT_SWEEP_MIN_SPACING_SECONDS
    backoff = _get_backoff()
    if backoff.consecutive_failures > 0:
        floor = max(floor, backoff.current_interval)
    if floor <= 0:
        return
    remaining = floor - (time.monotonic() - last_sweep_finished)
    if remaining > 0:
        await asyncio.sleep(remaining)


async def _sweep_loop() -> None:
    """Main sweeper loop: a terminal notification or the fallback interval runs a sweep.

    Terminal notifications make the recovery/announce/cleanup passes react to a
    child ending instead of waiting for the next periodic tick. The periodic
    interval is KEPT: it is the missed-notification / orphan / expiry safety
    net, and it is the only cadence when no notification is subscribed.
    """
    global _running, _sweep_subscription
    _running = True
    config = get_config()
    interval = config.sweeper_interval_seconds

    logger.info("Subagent sweeper started (interval={}s)", interval)
    subscription = _subscribe_terminal_events()
    _sweep_subscription = subscription
    last_sweep_finished: float | None = None
    try:
        while _running:
            if subscription is not None and subscription.is_set():
                # A transition landed while the previous sweep was running;
                # consume it and sweep again after the coalescing floor.
                subscription.rearm()
                await _wait_for_event_spacing(last_sweep_finished)
            else:
                woke = await _wait_for_trigger(subscription, _get_backoff().current_interval)
                if woke:
                    await _wait_for_event_spacing(last_sweep_finished)
            try:
                # A sweeper has no session of its own; bind ``component`` so its
                # periodic/failure logs are separable from turn-scoped records.
                with logger.contextualize(component="sweeper"):
                    await _do_sweep()
            except Exception as e:
                backoff = _get_backoff()
                backoff.record_failure(repr(e))
                logger.warning(
                    "Sweeper failed (consecutive={}, next_interval={}s): {}",
                    backoff.consecutive_failures,
                    backoff.current_interval,
                    e,
                )
                if backoff.is_exhausted():
                    logger.critical(
                        "Sweeper backoff exhausted after {} consecutive failures; stopping loop: {}",
                        backoff.consecutive_failures,
                        backoff.reason,
                    )
                    _running = False
            else:
                _get_backoff().record_success()
            last_sweep_finished = time.monotonic()
    finally:
        _sweep_subscription = None
        if subscription is not None:
            unsubscribe_run_terminal(subscription)


async def _do_sweep() -> None:
    """Execute one full sweep cycle: orphans, suspended deliveries, failed deliveries, pressure prune, and persist."""
    from .lifecycle import (
        recover_orphaned_runs,
        finalize_suspended_deliveries,
        finalize_failed_deliveries,
        pressure_prune_suspended_deliveries,
        sweep_stale_lifecycle_state,
    )
    from .work_admission import run_with_work_admission
    from ..orphan.recovery import (
        scan_orphaned_sessions,
        schedule_orphan_recovery,
        reclassify_legacy_timeout,
    )

    failed_dispatched = await _fail_dead_dispatched_steps()
    if failed_dispatched > 0:
        logger.warning("Sweeper: failed {} dead DISPATCHED TaskFlow step(s)", failed_dispatched)

    orphans = await recover_orphaned_runs()
    if orphans > 0:
        logger.info("Sweeper recovered {} orphaned runs", orphans)

    orphaned_sessions = await scan_orphaned_sessions()
    for orun in orphaned_sessions:
        if orun.ended_reason == "wedged_recovery":
            logger.info("Sweeper: skipping wedged run {} (already finalized)", orun.run_id)
            continue
        if orun.aborted_last_run and orun.ended_reason == "timeout":
            reclassified = reclassify_legacy_timeout(orun)
            if reclassified:
                logger.info("Sweeper reclassified legacy timeout for run {}", orun.run_id)
        else:
            await schedule_orphan_recovery(orun.run_id)

    retried = await finalize_suspended_deliveries()
    if retried > 0:
        logger.info("Sweeper retried {} suspended deliveries", retried)

    expired = await _expire_suspended_by_requester_type()
    if expired > 0:
        logger.info("Sweeper expired {} suspended deliveries by requester type", expired)

    failed_retried = await finalize_failed_deliveries()
    if failed_retried > 0:
        logger.info("Sweeper retried {} failed deliveries", failed_retried)

    stragglers = await _scan_undelivered_terminal_runs()
    if stragglers > 0:
        logger.info("Sweeper announced {} undelivered terminal run(s)", stragglers)

    pruned = await pressure_prune_suspended_deliveries()
    if pruned > 0:
        logger.warning("Sweeper pressure pruned {} suspended deliveries", pruned)

    await _finalize_killed_unterminated()

    swept = sweep_stale_lifecycle_state()
    if swept > 0:
        logger.debug("Sweeper pruned {} stale lifecycle entries", swept)

    from ..control.steer import prune_stale_steer_marks

    stale_steers = prune_stale_steer_marks()
    if stale_steers > 0:
        logger.debug("Sweeper pruned {} stale steer mark(s)", stale_steers)

    expired_flows = await _expire_overdue_taskflows()
    if expired_flows > 0:
        logger.warning("Sweeper: {} TaskFlow(s) exceeded deadline, marked as failed", expired_flows)

    # Unified orphan collection: the unreferenced-flow sweep first (mark active
    # todo roots, collect unmarked flows), then liveness (stuck-but-referenced),
    # then the zombie-todo pass inside liveness.
    unreferenced = await _unreferenced_flow_sweep()
    if unreferenced.get("swept"):
        logger.warning(
            "Sweeper: unreferenced-flow sweep collected {} TaskFlow(s) (sessions={}, roots={})",
            unreferenced["swept"],
            unreferenced["sessions"],
            unreferenced["roots"],
        )
    # Pause structurally deadlocked flows BEFORE liveness: without this pass a
    # flow with all steps blocked/failed but a fresh updated_at sits until the
    # 12h stale timer fails it. Pausing keeps it alive and makes the stall
    # reminder surface the decision to the agent.
    paused = await _pause_deadlocked_taskflows()
    if paused:
        logger.warning("Sweeper: paused {} structurally deadlocked TaskFlow(s)", paused)
    live = await _liveness_sweep()
    if live.get("session_dead") or live.get("stale_swept") or live.get("todo_cancelled"):
        logger.warning(
            "Sweeper: liveness collected {} dead-session + {} stale TaskFlow(s), "
            "cancelled {} zombie todo(s)",
            live["session_dead"],
            live["stale_swept"],
            live["todo_cancelled"],
        )

    stale_waiting = await _scan_stale_waiting_taskflows()
    if stale_waiting > 0:
        logger.warning("Sweeper: {} TaskFlow(s) in stale WAITING state", stale_waiting)

    # Task-level watchdog: NOTICE-only detection of stale heartbeats and retry
    # deadlocks. Unlike the liveness pass above it never fails a flow — it only
    # raises a warning notice so the agent/user can decide to cancel or continue.
    try:
        from agent.tools.taskflow.watchdog import sweep_and_notify

        watchdog = await sweep_and_notify()
        if watchdog.get("alerts"):
            logger.info("Sweeper: TaskFlow watchdog {}", watchdog)
    except Exception:  # noqa: BLE001 - watchdog is best-effort, never blocks a sweep
        logger.debug("TaskFlow watchdog sweep skipped", exc_info=True)

    await run_with_work_admission(_persist_async(), label="sweeper-persist")

    # Isolated workspaces are not registry rows: a crash between their creation
    # and the run's registration leaves a directory + worktree + branch that no
    # other scanner can see. Same cycle, its own scan.
    from ..isolation.sweep import sweep_stale_isolated_workspaces

    stale_workspaces = sweep_stale_isolated_workspaces()
    if stale_workspaces > 0:
        logger.info("Sweeper cleaned {} stale isolated workspace(s)", stale_workspaces)


async def _fail_dead_dispatched_steps() -> int:
    """Fail DISPATCHED TaskFlow steps whose child run is dead past the grace window.

    Faster than the 12h liveness sweep: after a crash/OOM the step can stay
    DISPATCHED forever while its child is already TERMINAL, which keeps
    ``count_dispatched_steps`` > 0 and leaves completion coalescing stuck.
    Fail-open: a read/lookup problem on one flow must never stop the sweep.
    """
    from config.features import TASKFLOW_INFRA
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.subagent.registry.queries import get_run_by_child_session_key
    from agent.tools.subagent.registry.helpers import is_live_unended_run

    grace = float(TASKFLOW_INFRA["dispatched_orphan_grace_s"])
    failed = 0
    try:
        flows = await taskflow_store.get_non_terminal_flows()
    except Exception as exc:  # noqa: BLE001 - fail-open sweep read
        logger.debug("Sweeper: dead DISPATCHED scan could not read flows: {}", exc)
        return 0
    for flow in flows:
        flow_id = str(flow.get("flow_id") or "")
        session_id = str(flow.get("session_id") or "")
        steps = (flow.get("state") or {}).get("steps") or []
        if not flow_id or not session_id or not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            if str(step.get("status") or "") != "dispatched":
                continue
            step_id = str(step.get("step_id") or "")
            child_key = str(step.get("child_session_key") or "").strip()
            if not step_id or not child_key:
                continue
            child_run = get_run_by_child_session_key(child_key)
            if child_run is None:
                continue
            if is_live_unended_run(child_run):
                continue
            ended_at = child_run.execution.ended_at
            if ended_at is None:
                continue
            age = time.monotonic() - float(ended_at)
            if age < grace:
                continue
            if await _fail_step_in_flow(
                flow_id, step_id, "child_dead_after_grace", session_id=session_id
            ):
                failed += 1
                logger.warning(
                    "Sweeper: failed dead DISPATCHED step {} in flow {} (child {} dead {}s ago)",
                    step_id,
                    flow_id,
                    child_key,
                    int(age),
                )
    return failed


async def _fail_step_in_flow(
    flow_id: str, step_id: str, reason: str, *, session_id: str | None = None
) -> bool:
    """Mark one DISPATCHED step FAILED with *reason*, retrying revision conflicts."""
    from config.features import TASKFLOW_INFRA
    from agent.tools.taskflow.config import TERMINAL_STATUSES
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.taskflow.registry.store_sqlite import FlowConflictError, FlowNotFoundError

    if not flow_id or not step_id:
        return False
    if not session_id:
        try:
            for candidate in await taskflow_store.get_non_terminal_flows():
                if str(candidate.get("flow_id") or "") == flow_id:
                    session_id = str(candidate.get("session_id") or "")
                    break
        except Exception:  # noqa: BLE001 - fail-open lookup
            return False
    if not session_id:
        return False
    max_attempts = max(1, int(TASKFLOW_INFRA["persist_max_attempts"]))
    for _attempt in range(max_attempts):
        try:
            flow = await taskflow_store.get_flow(flow_id, session_id)
        except Exception:  # noqa: BLE001 - fail-open lookup
            return False
        if flow is None or str(flow.get("status") or "") in TERMINAL_STATUSES:
            return False
        state = dict(flow.get("state") or {})
        steps = state.get("steps") or []
        if not isinstance(steps, list):
            return False
        updated = False
        new_steps: list[object] = []
        for raw_step in steps:
            if not isinstance(raw_step, dict):
                new_steps.append(raw_step)
                continue
            step = dict(raw_step)
            if (
                str(step.get("step_id") or "") == step_id
                and str(step.get("status") or "") == "dispatched"
            ):
                step["status"] = "failed"
                step["fail_reason"] = reason
                updated = True
            new_steps.append(step)
        if not updated:
            return False
        state["steps"] = new_steps
        try:
            await taskflow_store.update_flow(
                flow_id,
                int(flow.get("expected_revision") or 0),
                session_id=session_id,
                state=state,
            )
            return True
        except FlowConflictError:
            continue
        except FlowNotFoundError:
            return False
        except Exception as exc:  # noqa: BLE001 - one flow must not stop the sweep
            logger.debug(
                "Sweeper: could not fail dead DISPATCHED step {} in flow {}: {}",
                step_id,
                flow_id,
                exc,
            )
            return False
    return False


async def _pause_deadlocked_taskflows() -> int:
    """Pause non-terminal flows whose every live step is blocked/failed.

    A failed dependency leaves its children ``blocked`` by design (a human
    decision is required), so a flow can settle where no step is ``ready`` and
    none is ``dispatched``. The watchdog only emits time-based notices and the
    liveness sweep needs 12h of inactivity, so nothing surfaces the blockage.
    We mark ``state["pause_reason"]`` instead of failing the flow: the stall
    reminder tells the agent, and an explicit state-changing action clears it.
    Fail-open and revision-guarded — a conflict just retries next sweep.
    """
    import time

    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.taskflow.tools._shared import (
        PAUSE_STRUCTURAL_DEADLOCK,
        is_structurally_deadlocked,
    )

    try:
        flows = await taskflow_store.get_non_terminal_flows()
    except Exception:  # noqa: BLE001 - advisory pass, never break the sweep
        return 0

    paused = 0
    for flow in flows:
        state = dict(flow.get("state") or {})
        if state.get("pause_reason"):
            continue
        steps = state.get("steps") or []
        if not isinstance(steps, list) or not is_structurally_deadlocked(
            [s for s in steps if isinstance(s, dict)]
        ):
            continue
        state["pause_reason"] = PAUSE_STRUCTURAL_DEADLOCK
        state["paused_at"] = time.time()
        try:
            await taskflow_store.update_flow(
                flow["flow_id"],
                flow["expected_revision"],
                session_id=flow["session_id"],
                state=state,
                wait=None,
                status=flow["status"],
            )
            paused += 1
        except Exception:  # noqa: BLE001 - conflict/vanished; next cycle retries
            logger.debug("TaskFlow structural-deadlock pause skipped", exc_info=True)
    return paused


async def _expire_overdue_taskflows() -> int:
    """Mark non-terminal TaskFlows whose deadline has passed as failed."""
    from agent.tools.taskflow.config import TaskFlowStatus
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    try:
        overdue = await taskflow_store.get_overdue_flows(time.time())
        expired = 0
        for flow in overdue:
            deadline_ts = flow["deadline_ts"]
            try:
                state = dict(flow.get("state") or {})
                state["failure_reason"] = "Deadline exceeded: " + time.strftime(
                    "%Y-%m-%d %H:%M", time.localtime(deadline_ts)
                )
                await taskflow_store.update_flow(
                    flow["flow_id"],
                    flow["expected_revision"],
                    session_id=flow["session_id"],
                    state=state,
                    wait=None,
                    status=TaskFlowStatus.FAILED.value,
                    terminal_reason="deadline_exceeded",
                )
                expired += 1
                logger.warning("TaskFlow '{}' deadline exceeded, marked failed", flow["flow_id"])
            except Exception as e:
                logger.warning("Failed to expire TaskFlow '{}': {}", flow["flow_id"], e)
        return expired
    except Exception as e:
        logger.warning("TaskFlow deadline sweep failed: {}", e)
        return 0


def _child_session_keys(flow: dict) -> list[str]:
    """Every child session bound to a flow (row-level + per-step)."""
    keys: list[str] = []
    row_key = str(flow.get("child_session_key") or "").strip()
    if row_key:
        keys.append(row_key)
    for step in (flow.get("state") or {}).get("steps") or []:
        if not isinstance(step, dict):
            continue
        key = str(step.get("child_session_key") or "").strip()
        if key and key not in keys:
            keys.append(key)
    return keys


def _has_live_child(flow: dict) -> bool:
    """True when a child may still finish and resume this flow.

    A failed lookup is treated as LIVE (veto): the sweeper must never collect a
    flow whose child liveness is unknown.
    """
    try:
        from agent.tools.subagent.registry.helpers import is_live_unended_run
        from agent.tools.subagent.registry.queries import get_run_by_child_session_key
    except Exception as exc:  # noqa: BLE001 - optional subsystem
        logger.warning(
            "child liveness lookup failed for {}; vetoing GC (treated live): {}",
            flow.get("flow_id"),
            exc,
        )
        return True
    for key in _child_session_keys(flow):
        try:
            run = get_run_by_child_session_key(key)
            if run is not None and is_live_unended_run(run):
                return True
        except Exception as exc:  # noqa: BLE001 - unknown is live
            logger.warning(
                "child liveness lookup failed for {}; vetoing GC (treated live): {}", key, exc
            )
            return True
    return False


def _is_child_session(session_id: str) -> bool:
    """A subagent/swarm session key (never an independent main session)."""
    value = str(session_id or "")
    return value.startswith("agent:") and (":subagent:" in value or ":swarm:" in value)


def _session_has_live_presence(session_id: str) -> bool:
    """Conservative evidence that a session is alive: socket, turn, or live run."""
    try:
        from runtime.session.relation_register import relation_register

        if relation_register.get_websockets_by_session_id(session_id):
            return True
    except Exception as exc:  # noqa: BLE001 - an unreadable signal is treated as live
        logger.warning(
            "child liveness lookup failed for {}; vetoing GC (treated live): {}", session_id, exc
        )
        return True
    try:
        from agent.tools.subagent.registry.session_state import is_session_busy

        if is_session_busy(session_id):
            return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "child liveness lookup failed for {}; vetoing GC (treated live): {}", session_id, exc
        )
        return True
    try:
        from agent.tools.subagent.registry.queries import has_live_run_for_session

        if has_live_run_for_session(session_id):
            return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "child liveness lookup failed for {}; vetoing GC (treated live): {}", session_id, exc
        )
        return True
    return False


async def _unreferenced_flow_sweep(
    *,
    now: float | None = None,
    grace_seconds: float | None = None,
    session_ids: set[str] | None = None,
) -> dict[str, int]:
    """Collect non-terminal flows that no active todo references.

    This is a mark-and-sweep reachability pass. GC roots
    are active todos (``pending``/``in_progress``) carrying a ``flow_id``; a
    root's flow is marked reachable. A non-terminal, non-superseded flow older
    than the grace window and absent from the marked set is failed as
    ``orphan_unreferenced``. The grace window covers the create/bind race across
    the two SQLite files. ``session_ids`` narrows the scan for an immediate
    post-replacement pass; None keeps the system-wide sweep.
    """
    from config.features import TASKFLOW_INFRA
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.todolist.service import TodoService

    current = time.time() if now is None else float(now)
    grace = (
        float(TASKFLOW_INFRA["unreferenced_flow_grace_seconds"])
        if grace_seconds is None
        else float(grace_seconds)
    )
    cutoff = current - grace
    try:
        if session_ids is None:
            sessions = await taskflow_store.get_non_terminal_session_ids()
        else:
            sessions = sorted(
                str(session_id) for session_id in session_ids if str(session_id or "").strip()
            )
    except Exception as exc:  # noqa: BLE001 - a sweep read failure must not stop the loop
        logger.warning("Unreferenced-flow sweep could not read non-terminal sessions: {}", exc)
        return {"sessions": 0, "roots": 0, "swept": 0}

    roots_total = 0
    swept_total = 0
    for session_id in sessions:
        try:
            root_ids = await TodoService.get_active_flow_ids(session_id)
            roots_total += len(root_ids)
            for flow in await taskflow_store.get_non_terminal_flows(session_id):
                if str(flow.get("flow_id") or "") in root_ids:
                    continue
                updated_at = flow.get("updated_at")
                if updated_at is not None and float(updated_at) >= cutoff:
                    continue
                # A root can be deleted while its child still runs (for example
                # a full todo replacement that drops it). The flow is then
                # unreferenced but NOT dead; liveness owns it once the child
                # settles, so this pass must not collect it here.
                if _has_live_child(flow):
                    continue
                if await taskflow_store.fail_flow_for_gc(flow, reason="orphan_unreferenced"):
                    swept_total += 1
        except Exception as exc:  # noqa: BLE001 - per-session fail-open
            logger.warning("Unreferenced-flow sweep skipped session {}: {}", session_id, exc)
    return {"sessions": len(sessions), "roots": roots_total, "swept": swept_total}


async def _liveness_sweep(
    *,
    now: float | None = None,
    active_session_ids: set[str] | None = None,
    stale_action_hours: float | None = None,
) -> dict[str, int]:
    """Collect stuck-but-referenced flows and their zombie todos.

    Session-level liveness is deliberately CONSERVATIVE: a flow is only failed
    when it is ALSO past the inactivity cutoff. This cannot mass-fail every
    flow at boot (no sockets exist yet); a recently-created or recently-used
    flow always survives. ``active_session_ids`` is injectable for tests; the
    production path derives it from live sockets, turns and subagent runs.
    """
    from config.features import TASKFLOW_INFRA
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.todolist.service import TodoService

    current = time.time() if now is None else float(now)
    hours = (
        float(TASKFLOW_INFRA["stale_action_hours"])
        if stale_action_hours is None
        else float(stale_action_hours)
    )
    child_grace = float(TASKFLOW_INFRA["unreferenced_flow_grace_seconds"])
    try:
        flows = await taskflow_store.get_non_terminal_flows()
        sessions = {str(flow.get("session_id") or "") for flow in flows}
        sessions.update(await taskflow_store.get_failed_flow_session_ids())
        sessions.discard("")
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("Liveness sweep could not read TaskFlow state: {}", exc)
        return {"session_dead": 0, "stale_swept": 0, "todo_cancelled": 0}

    active = (
        {sid for sid in sessions if _session_has_live_presence(sid)}
        if active_session_ids is None
        else set(active_session_ids)
    )
    session_dead = 0
    stale_swept = 0
    for flow in flows:
        session_id = str(flow.get("session_id") or "")
        if not session_id or _has_live_child(flow):
            continue
        updated_at = flow.get("updated_at")
        if updated_at is None:
            updated_at = 0.0
        age = current - float(updated_at)
        if _is_child_session(session_id):
            # A child session has no independent life after its run ends. It
            # gets the short orphan grace (not the 12h inactivity window),
            # so a killed child's flow is collected promptly — but a live run
            # still vetoes through the active set / live-run check.
            child_live = (
                session_id in active
                if active_session_ids is not None
                else _session_has_live_presence(session_id)
            )
            if child_live or age < child_grace:
                continue
            reason = "session_dead"
        else:
            if age < hours * 3600:
                continue
            reason = "stale_swept" if session_id in active else "session_dead"
        try:
            if await taskflow_store.fail_stale_flow(flow, reason=reason):
                if reason == "session_dead":
                    session_dead += 1
                else:
                    stale_swept += 1
        except Exception as exc:  # noqa: BLE001
            logger.debug("Liveness finalize skipped for {}: {}", flow.get("flow_id"), exc)

    todo_cancelled = 0
    for session_id in sessions:
        try:
            zombie_flows = set(await taskflow_store.get_zombie_flow_ids(session_id))
            if not zombie_flows:
                continue
            roots = await TodoService.get_active_flow_ids(session_id)
            referenced = sorted(zombie_flows & roots)
            if referenced:
                todo_cancelled += await TodoService.cancel_todos_for_flows(session_id, referenced)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Zombie-todo sweep skipped for {}: {}", session_id, exc)
    return {
        "session_dead": session_dead,
        "stale_swept": stale_swept,
        "todo_cancelled": todo_cancelled,
    }


#: Annonce attempts per sweep: a sweep must stay bounded even when a restored
#: registry holds hundreds of undelivered terminal runs.
_MAX_UNDELIVERED_ANNOUNCES_PER_SWEEP = 20


async def _scan_undelivered_terminal_runs() -> int:
    """Announce TERMINAL runs whose completion never reached the owner.

    A restart (or a crash between ``complete_subagent_run`` and delivery) leaves
    the run terminal while its delivery stays PENDING; nothing else re-announces
    it, so the result is lost and the owning TaskFlow step stays DISPATCHED
    forever. The announce flow is idempotent (delivered rows are skipped, the
    idempotency key dedupes), so a retry is safe; the retry is throttled to one
    sweep interval so a deferral cannot turn into a hot loop.

    FAILED / SUSPENDED deliveries are NOT touched here — they have their own
    budgeted retries (``finalize_failed_deliveries`` /
    ``finalize_suspended_deliveries``). Runs finalized as ``pending_orphaned``
    are skipped on purpose: they never started, so announcing them is the boot
    flood the restore-time finalize exists to prevent. The attempt is CAPPED per
    sweep: one slow announce must not turn a large restored registry into a
    sweep that never finishes.
    """
    from . import memory
    from ..types.registry import DeliveryStatus, ExecutionStatus

    now = time.monotonic()
    interval = get_config().sweeper_interval_seconds
    retried = 0
    for run in list(memory.snapshot().values()):
        if retried >= _MAX_UNDELIVERED_ANNOUNCES_PER_SWEEP:
            break
        if run.execution.status != ExecutionStatus.TERMINAL:
            continue
        if not run.completion.required:
            continue
        if run.suppress_announce_reason or run.suppress_completion_delivery:
            continue
        if run.ended_reason == "pending_orphaned":
            continue
        if run.delivery.status != DeliveryStatus.PENDING:
            continue
        last = run.delivery.last_attempt_at
        if last is not None and now - last < interval:
            continue
        from ..announce.core import run_subagent_announce_flow

        try:
            await run_subagent_announce_flow(run)
            retried += 1
        except Exception as exc:  # noqa: BLE001 - one run must not stop the sweep
            logger.debug("Sweeper: undelivered announce retry failed for {}: {}", run.run_id, exc)
    return retried


async def _scan_stale_waiting_taskflows() -> int:
    """Scan TaskFlows in WAITING state whose ``wait.set_at`` exceeds the timeout.

    For each stale flow, check whether the associated child session is still
    live. A dead (or unknown) child gets a ``stale_detected_at`` marker stamped
    into the wait payload so ``taskflow_summary`` can surface it. The flow is
    never auto-failed: the marker is advisory, and a later sweeper cycle simply
    refreshes it. Fails open (returns 0) so a TaskFlow hiccup never takes the
    subagent sweeper down.
    """
    from config.features import TASKFLOW_INFRA
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    try:
        await taskflow_store.ensure_db()
        waiting_flows = await taskflow_store.get_waiting_flows()
        if not waiting_flows:
            return 0

        now = time.time()
        timeout_secs = TASKFLOW_INFRA["waiting_timeout_hours"] * 3600
        stale_count = 0

        for flow in waiting_flows:
            wait = flow.get("wait") or {}
            set_at = wait.get("set_at")
            if not set_at:
                continue

            waiting_secs = now - float(set_at)
            if waiting_secs <= timeout_secs:
                continue

            child_key = flow.get("child_session_key")
            child_live = False
            if child_key:
                try:
                    from agent.tools.subagent.registry.queries import get_run_by_child_session_key
                    from agent.tools.subagent.registry.helpers import is_live_unended_run

                    run = get_run_by_child_session_key(child_key)
                    child_live = run is not None and is_live_unended_run(run)
                except Exception as exc:
                    logger.error(
                        "child liveness lookup failed for {}; treating as DEAD (GC risk): {}",
                        child_key,
                        exc,
                    )
                    # Liveness cannot be verified -> treat the child as dead.
                    child_live = False

            if child_live:
                logger.debug(
                    "TaskFlow '{}' waiting {:.1f}h but child session is still live",
                    flow["flow_id"],
                    waiting_secs / 3600,
                )
                continue

            stale_count += 1
            logger.warning(
                "TaskFlow '{}' in stale WAITING ({:.1f}h, child={}): "
                "child session appears inactive; consider resume or re-dispatch",
                flow["flow_id"],
                waiting_secs / 3600,
                child_key,
            )

            # Non-destructive marker: refresh the wait payload in place. The
            # write must NOT touch ``updated_at`` — that column is the liveness
            # clock this sweep and the inactivity timeout read, so stamping it
            # here would keep the flow we just called stale perpetually fresh.
            try:
                wait["stale_detected_at"] = now
                wait["stale_child_session_key"] = child_key
                await taskflow_store.update_flow(
                    flow["flow_id"],
                    flow["expected_revision"],
                    session_id=flow["session_id"],
                    wait=wait,
                    touch_updated_at=False,
                )
            except Exception as e:
                logger.debug("Could not mark TaskFlow '{}' as stale: {}", flow["flow_id"], e)

        return stale_count
    except Exception as e:
        logger.warning("TaskFlow WAITING sweep failed: {}", e)
        return 0


async def _expire_suspended_by_requester_type() -> int:
    """Expire suspended deliveries based on requester type (cron/subagent/interactive) with different TTLs."""
    from . import memory, mark_delivery_discarded, set_run

    _REQUESTER_TYPE_EXPIRY_MS = {  # noqa: N806
        "cron": 2 * 3600 * 1000,  # 2 hours for cron
        "subagent": 6 * 3600 * 1000,  # 6 hours for sub-agent
        "interactive": 24 * 3600 * 1000,  # 24 hours for interactive
    }

    now = time.monotonic()
    expired = 0

    for run in memory.values():
        if run.delivery.status.value != "suspended":
            continue
        if not run.delivery.suspended_at:
            continue

        elapsed_ms = (now - run.delivery.suspended_at) * 1000

        requester_key = run.requester_session_key or ""
        if ":cron:" in requester_key:
            expiry_ms = _REQUESTER_TYPE_EXPIRY_MS["cron"]
        elif ":subagent:" in requester_key:
            expiry_ms = _REQUESTER_TYPE_EXPIRY_MS["subagent"]
        else:
            expiry_ms = _REQUESTER_TYPE_EXPIRY_MS["interactive"]

        if elapsed_ms > expiry_ms:
            updated = mark_delivery_discarded(run, reason="requester_type_expiry")
            set_run(updated)
            expired += 1

    return expired


async def _persist_async() -> None:
    """Trigger an asynchronous persist of in-memory state to disk."""
    from .state import persist_runs_to_disk

    await persist_runs_to_disk()


async def _finalize_killed_unterminated() -> int:
    """Finalize cleanup for killed runs that are terminal but not yet cleaned up."""
    from . import memory

    count = 0
    for run in memory.values():
        if run.execution.status != ExecutionStatus.TERMINAL:
            continue
        if run.ended_reason != "killed":
            continue
        if run.cleanup_completed_at is not None:
            continue

        from .lifecycle import _finalize_cleanup

        # Per-run identity for the finalize logs (the loop-level ``component``
        # scope is still active, so both fields are present).
        with logger.contextualize(session_id=run.child_session_key):
            await _finalize_cleanup(run, "killed_finalization")
        count += 1

    return count


async def start_sweeper() -> None:
    """Start the sweeper background task if not already running.

    The first registry cycle waits one interval; the stale-workspace scan is
    cheap and boot is exactly when a crash's leftovers are still around, so it
    runs immediately here (best-effort, in a worker thread: the scan does disk
    and git I/O and must not block startup).
    """
    global _sweeper_task, _sweeper_loop
    if _sweeper_task is not None and not _sweeper_task.done():
        return

    try:
        from ..isolation.sweep import sweep_stale_isolated_workspaces

        cleaned = await asyncio.to_thread(sweep_stale_isolated_workspaces)
        if cleaned:
            logger.info("Boot: cleaned {} stale isolated workspace(s)", cleaned)
    except Exception:
        logger.debug("boot stale-workspace sweep skipped", exc_info=True)

    # Boot is exactly when a crash's TaskFlow leftovers are around. Run the
    # unreferenced-flow and liveness passes NOW instead of waiting one interval;
    # both are conservative (grace + inactivity), so a flow from a
    # closed-but-valid session is not collected just because no socket exists yet.
    try:
        unreferenced = await _unreferenced_flow_sweep()
        live = await _liveness_sweep()
        if unreferenced.get("swept") or live.get("session_dead") or live.get("stale_swept"):
            logger.warning("Boot TaskFlow GC: unreferenced-flow={} liveness={}", unreferenced, live)
    except Exception:  # noqa: BLE001 - boot must not fail over a cleanup scan
        logger.debug("boot TaskFlow GC skipped", exc_info=True)

    _sweeper_loop = asyncio.get_running_loop()
    _sweeper_task = asyncio.create_task(_sweep_loop())


async def stop_sweeper() -> None:
    """Stop the sweeper background task, wait for cancellation, and cancel pending deferred-cleanup timers."""
    global _running, _sweeper_task, _sweeper_loop, _backoff
    _running = False
    if _sweeper_task is not None:
        _sweeper_task.cancel()
        try:
            await _sweeper_task
        except asyncio.CancelledError:  # noqa: S110
            pass
        _sweeper_task = None
    _sweeper_loop = None
    # Deferred-cleanup timers are driven by the sweeper's lifecycle: cancel
    # them together with it so no timer outlives the stopped subsystem.
    from .lifecycle import shutdown_deferred_cleanup

    await shutdown_deferred_cleanup()
    # Fresh backoff state on next start (conservative direction).
    _backoff = None


def shutdown_sweeper_blocking(timeout: float = 0.5) -> bool:
    """Bounded sync seam to stop the sweeper from a non-loop shutdown thread.

    Runs the existing async :func:`stop_sweeper` on the owning loop via
    ``run_coroutine_threadsafe`` so both the sweeper task cancellation and the
    deferred-cleanup timer drain execute on the loop that created them.
    Fail-open: returns False when no loop owns the sweeper or the budget expires.
    """
    global _sweeper_task, _sweeper_loop, _backoff, _running
    task, loop = _sweeper_task, _sweeper_loop
    if task is None or loop is None or loop.is_closed():
        return False
    try:
        future = asyncio.run_coroutine_threadsafe(stop_sweeper(), loop)
        future.result(timeout=max(0.0, timeout))
        return True
    except Exception:  # noqa: BLE001 - shutdown must never block the exit
        logger.debug("sweeper shutdown did not settle within budget", exc_info=True)
        return False


_sweeper_task: asyncio.Task | None = None
_sweeper_loop: asyncio.AbstractEventLoop | None = None
_running = False
