"""taskflow_wait_all: whole-flow event-driven wait for the TaskFlow.

Waits until THIS flow reaches a stopping point: no dispatched steps remain
(including downstream steps auto-dispatched by resume waves and retry
replacements), the flow becomes terminal, or the deadline elapses. It then
reports the flow status and the remaining non-done steps. It deliberately does
NOT reuse the session-wide yield event (``register_yield_event`` /
``sessions_yield``): that fires only when ALL of a requester session's children
settle, so it would block behind unrelated background work and collide with the
parent's own yield.

Waking is event-driven: the tool subscribes to the keyed terminal-transition
hub (``agent.tools.subagent.registry.completion_events``) for the child session
keys currently recorded on this flow's dispatched steps, re-subscribing when an
auto-dispatch wave or retry replacement adds new keys. A child reaching
TERMINAL wakes the waiter immediately instead of waiting for the next poll
tick. The caller's ``poll_interval_seconds`` is kept as the BOUNDED FALLBACK:
a missed notification (or a run that settles through a path that never
publishes) still returns within one interval, and the timeout is unchanged.

The subagent registry is imported lazily and held as module-level injectable
references, so the taskflow family stays importable without the spawn pipeline
and tests can substitute the liveness source without touching the real registry.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any

from langchain_core.tools import tool
from loguru import logger

from config.features import TASKFLOW_INFRA
from ..config import TERMINAL_STATUSES, StepStatus
from ..registry import store_sqlite
from ._retry import (
    plan_settled_retries,
    persist_retry_actions,
    requester_key_for_retry,
    spawn_step_replacement,
    wait_before_retry,
)
from ._shared import (
    deps_satisfied,
    is_auto_dispatch_step,
    manual_dispatch_checkpoint_hint,
    not_found_error,
    resolve_wait_all_timeout,
    step_status,
    steps_summary,
)
from agent.tools.pub_base import SessionId


# Never busy-spin: the caller's interval is clamped up to this floor.
_MIN_POLL_INTERVAL_SECONDS = TASKFLOW_INFRA["wait_all_min_poll_interval_seconds"]

# Injectable registry seam (bound once by ``_ensure_registry``).
get_run_by_child_session_key: Callable[[str], Any] | None = None
is_live_unended_run: Callable[[Any], bool] | None = None
_REGISTRY_ERROR: str | None = None


def _ensure_registry() -> bool:
    """Bind the registry seam on first use; False when it cannot be imported.

    A failed import is NOT cached: every call re-attempts it, so a transient
    registry-import failure is recoverable on a later invocation.
    """
    global get_run_by_child_session_key, is_live_unended_run, _REGISTRY_ERROR
    if get_run_by_child_session_key is not None and is_live_unended_run is not None:
        return True
    try:
        from agent.tools.subagent.registry.helpers import (
            is_live_unended_run as _real_is_live,
        )
        from agent.tools.subagent.registry.queries import (
            get_run_by_child_session_key as _real_get_run,
        )
    except Exception as exc:
        # A missing/optional registry must degrade to an Error string, never raise.
        _REGISTRY_ERROR = str(exc)
        return False
    get_run_by_child_session_key = _real_get_run
    is_live_unended_run = _real_is_live
    _REGISTRY_ERROR = None
    return True


def _settled(child_session_key: str) -> bool:
    """True when the child run is absent (unknown), ended, and delivered.

    ``None`` is explicitly settled: an unknown/cleaned-up run must never be
    treated as live (which would hang the wait), and its absence is never
    dereferenced. A run whose execution is terminal but whose completion
    delivery is still PENDING/IN_PROGRESS is NOT settled: delivery owns the
    TaskFlow auto-resume, so returning early would race the parent's manual
    resume against it.
    """
    if get_run_by_child_session_key is None or is_live_unended_run is None:
        raise RuntimeError("subagent registry unavailable")
    run = get_run_by_child_session_key(child_session_key)
    if run is None:
        return True
    if is_live_unended_run(run):
        return False
    delivery = getattr(run, "delivery", None)
    status = getattr(delivery, "status", None)
    if status is not None:
        value = str(getattr(status, "value", status) or "")
        if value in ("pending", "in_progress"):
            return False
    return True


def _dispatched_targets(steps: list[dict]) -> list[tuple[str, str]]:
    """The flow's currently dispatched steps as ``(step_id, child_session_key)``."""
    return [
        (str(step.get("step_id") or ""), str(step.get("child_session_key") or ""))
        for step in steps
        if isinstance(step, dict) and step_status(step) == StepStatus.DISPATCHED
    ]


def _next_actions(steps: list[dict], flow_status: str = "", pause_reason: str = "") -> list[str]:
    """Actionable next steps for a flow with no dispatched work left."""
    counts = steps_summary(steps)
    ready_ids = [
        str(step.get("step_id"))
        for step in steps
        if isinstance(step, dict)
        and step_status(step) == StepStatus.READY
        and is_auto_dispatch_step(step)
    ]
    retry_ids = [
        str(step.get("step_id"))
        for step in steps
        if step_status(step) == StepStatus.BLOCKED and deps_satisfied(step, steps)
    ]
    waiting_ids = [
        str(step.get("step_id"))
        for step in steps
        if step_status(step) == StepStatus.BLOCKED
        and step.get("depends_on")
        and not deps_satisfied(step, steps)
    ]
    failed_ids = [
        str(step.get("step_id")) for step in steps if step_status(step) == StepStatus.FAILED
    ]

    actions: list[str] = []
    if pause_reason:
        actions.append(
            f"flow is paused: {pause_reason} — decide taskflow(action='replan') "
            "or taskflow(action='cancel')"
        )
    if ready_ids:
        actions.append(
            f"ready step(s) {ready_ids} remain (auto-dispatch failed/disabled) — "
            "retry with taskflow(action='dispatch')"
        )
    if retry_ids:
        actions.append(
            f"retry blocked step(s) {retry_ids} with taskflow(action='dispatch') "
            "(their dependencies are satisfied) or rewrite them via taskflow(action='replan')"
        )
    if waiting_ids:
        actions.append(
            f"step(s) {waiting_ids} wait on non-done upstream work — fix or retry the "
            "upstream step(s) first (replan or dispatch a failed spawn)"
        )
    if failed_ids:
        actions.append(f"failed step(s) {failed_ids} need replan/retry or taskflow(action='fail')")
    if not steps:
        actions.append("this flow has no steps; register them with taskflow(action='update_steps')")
    elif flow_status not in {"done", "failed", "cancelled"} and not (
        counts.get(StepStatus.READY.value, 0)
        or counts.get(StepStatus.BLOCKED.value, 0)
        or counts.get(StepStatus.DISPATCHED.value, 0)
    ):
        actions.append("every step is terminal; close the flow with taskflow(action='finish')")
    return actions


def _no_targets_report(
    flow_id: str,
    steps: list[dict],
    flow_status: str = "",
    pause_reason: str = "",
) -> str:
    """Diagnose an immediate empty wait instead of answering with a bare no-op.

    A flow can legitimately sit with nothing in flight — typically every step
    ``blocked`` because a decision-blocked root (judge / ``budget_exhausted``
    child) parked its dependents. Report the status counts and every actionable
    next step, never a bare no-op.
    """
    counts = steps_summary(steps)
    # Same ordering/format as taskflow_resume's ``step_statuses`` line, so a
    # model reading both tools sees one vocabulary.
    counts_text = ",".join(f"{status}={counts[status]}" for status in counts)
    actions = _next_actions(steps, flow_status, pause_reason)

    lines = [
        f"TaskFlow wait_all: flow_id={flow_id}, no dispatched steps to wait for.",
        f"  step_statuses: {counts_text}",
    ]
    if actions:
        lines.append("  next: " + "; ".join(actions))
    checkpoint_hint = manual_dispatch_checkpoint_hint(steps)
    if checkpoint_hint:
        lines.append(f"  {checkpoint_hint}")
    return "\n".join(lines)


def _format_complete_report(flow_id: str, flow: dict, *, retry_notes: str = "") -> str:
    """Render the whole-flow stopped report (done/blocked/failed/terminal)."""
    state = flow.get("state") or {}
    steps = list(state.get("steps") or [])
    counts = steps_summary(steps)
    counts_text = ",".join(f"{status}={counts[status]}" for status in counts)
    flow_status = str(flow.get("status") or "?")
    pause_reason = str(state.get("pause_reason") or "").strip()
    lines = [f"TaskFlow wait_all: flow_id={flow_id}"]
    if flow_status in {"done", "failed", "cancelled"}:
        lines.append(
            f"TaskFlow wait_all complete: flow status={flow_status}, step_statuses: {counts_text}"
        )
    else:
        lines.append(
            "TaskFlow wait_all complete: no dispatched steps left, "
            f"status={flow_status}, step_statuses: {counts_text}"
        )
    if pause_reason:
        lines.append(f"  pause_reason: {pause_reason}")
    for step in steps:
        if not isinstance(step, dict):
            continue
        status = step_status(step)
        if status == StepStatus.DONE.value:
            continue
        sid = str(step.get("step_id") or "")
        detail = f"  - step_id={sid}, step_status={status}"
        child = str(step.get("child_session_key") or "")
        if child:
            detail += f", child_session_key={child}"
        reason = step.get("fail_reason") or step.get("block_reason") or step.get("skip_reason")
        if reason:
            detail += f", reason={str(reason)[:160]}"
        lines.append(detail)
    actions = _next_actions(steps, flow_status, pause_reason)
    if actions:
        lines.append("  next: " + "; ".join(actions))
    checkpoint_hint = manual_dispatch_checkpoint_hint(steps)
    if checkpoint_hint:
        lines.append(f"  {checkpoint_hint}")
    if retry_notes:
        lines.append(retry_notes.strip())
    return "\n".join(lines)


def _join_retry_notes(notes: list[str]) -> str:
    """Join accumulated retry notes with one leading newline per note."""
    chunks: list[str] = []
    for note in notes:
        text = str(note or "").strip("\n")
        if text:
            chunks.append(text)
    return ("\n" + "\n".join(chunks)) if chunks else ""


def _subscribe_settle_events(child_keys: list[str]) -> Any | None:
    """Subscribe to the keyed terminal-transition hub; None degrades to polling.

    The import is lazy for the same reason as the registry seam: the taskflow
    family must stay importable without the spawn pipeline. Any failure is
    fail-open — the bounded fallback poll still observes settlement.
    """
    if not child_keys:
        return None
    try:
        from agent.tools.subagent.registry.completion_events import (
            subscribe_run_terminal,
        )

        return subscribe_run_terminal(child_keys)
    except Exception:  # noqa: BLE001 - fallback polling is the safety net
        return None


def _unsubscribe_settle_events(subscription: Any | None) -> None:
    """Drop a settle subscription (fail-open; never breaks the tool result)."""
    if subscription is None:
        return
    try:
        from agent.tools.subagent.registry.completion_events import (
            unsubscribe_run_terminal,
        )

        unsubscribe_run_terminal(subscription)
    except Exception as exc:  # noqa: S110 - a leaked subscription is only a wake hint
        logger.debug("taskflow subscription cleanup failed: {}", exc)


def _format_report(
    flow_id: str,
    report: list[tuple[str, str, bool]],
    *,
    timed_out: bool,
    steps: list[dict] | None = None,
) -> str:
    """Render the per-step settled report (full when done, partial on timeout)."""
    settled_count = sum(1 for _, _, settled in report if settled)
    total = len(report)
    by_id = {str(step.get("step_id")): step for step in (steps or []) if isinstance(step, dict)}
    lines = [f"TaskFlow wait_all: flow_id={flow_id}"]
    if timed_out:
        lines.append(
            f"TaskFlow wait_all timeout: {settled_count} of {total} dispatched "
            "step(s) settled before the deadline"
        )
    else:
        lines.append(
            f"TaskFlow wait_all stopped: all {total} currently dispatched child session(s) settled"
        )
    still_dispatched: list[str] = []
    for step_id, child_key, settled in report:
        key = child_key or "<none>"
        step = by_id.get(str(step_id))
        status = step_status(step) if step is not None else ""
        detail = ""
        if step is not None:
            reason = step.get("fail_reason") or step.get("block_reason") or ""
            if reason:
                detail = f", reason={str(reason)[:160]}"
        status_text = f", step_status={status}" if status else ""
        lines.append(
            f"  - step_id={step_id}, child_session_key={key}, settled={settled}"
            f"{status_text}{detail}"
        )
        if status == StepStatus.DISPATCHED.value:
            still_dispatched.append(str(step_id))
    if timed_out:
        lines.append(
            "Partial report only: call taskflow(action='wait_all') again to continue waiting; "
            "if a settled child still shows step_status=dispatched, call "
            "taskflow(action='resume') for it."
        )
    elif still_dispatched:
        lines.append(
            "Auto-resume did not advance step(s) "
            f"{still_dispatched}; call taskflow(action='resume') for each child to inject its result."
        )
    else:
        lines.append(
            "Delivery auto-resume already advanced the settled step(s); inspect step_status "
            "and continue with the next action."
        )
    checkpoint_hint = manual_dispatch_checkpoint_hint(steps or [])
    if checkpoint_hint:
        lines.append(f"  {checkpoint_hint}")
    return "\n".join(lines)


async def _retry_settled_steps(
    flow_id: str,
    report: list[tuple[str, str, bool]],
    session_id: str,
) -> str:
    """Auto-retry settled steps with a policy; return appended report lines.

    Returns "" when no settled step carries a retry policy, so legacy flows
    keep their byte-identical wait_all output. One retry decision per settled
    step is executed per wave: the replacement child is spawned and recorded,
    and the caller's whole-flow wait loop keeps polling it within the same
    deadline until the retry budget is exhausted. No background retry loop
    lives in this tool.
    """
    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return ""
    state = flow.get("state") or {}
    steps = list(state.get("steps") or [])
    results = list(state.get("results") or [])
    actions = plan_settled_retries(
        steps,
        results,
        [(sid, key) for sid, key, _ in report],
        flow_id=flow_id,
        session_id=session_id,
    )
    if not actions:
        return ""

    requester_key = requester_key_for_retry(state, session_id)
    redispatches: list[tuple[dict, str]] = []
    exhausted: list[dict] = []
    lines: list[str] = []
    retryable = [action for action in actions if action["action"] != "exhausted"]

    # The whole wave re-dispatches CONCURRENTLY, bounded by
    # ``max_parallel_dispatch``: every backoff runs at the same time, so a wave
    # of five waits one retry delay instead of five, and one failed spawn never
    # aborts the others. The report keeps the caller's action order.
    semaphore = asyncio.Semaphore(max(1, int(TASKFLOW_INFRA["max_parallel_dispatch"])))

    retry_chain_updates: dict[str, str] = {}
    retry_retired_keys: list[str] = []

    async def _redispatch_one(
        action: dict,
    ) -> tuple[dict, str | None, Exception | None, dict[str, str], list[str]]:
        async with semaphore:
            try:
                await wait_before_retry(action["policy"])
                step_obj = next(
                    (s for s in steps if str(s.get("step_id") or "") == action["step_id"]),
                    None,
                )
                if step_obj is None:
                    return action, None, RuntimeError("step vanished"), {}, []
                # A settled-without-result retry means crash/timeout: fresh session.
                new_key, updates, retired = await spawn_step_replacement(
                    action["task"],
                    requester_key,
                    step_obj,
                    flow_id=flow_id,
                    state=state,
                    same_session=False,
                )
                return action, new_key, None, updates, retired
            except Exception as exc:  # tool boundary: report, never raise
                return action, None, exc, {}, []

    outcomes = await asyncio.gather(*(_redispatch_one(action) for action in retryable))
    for _action, _key, _exc, updates, retired in outcomes:
        retry_chain_updates.update(updates)
        for key in retired:
            if key not in retry_retired_keys:
                retry_retired_keys.append(key)
    by_action = {id(action): (new_key, exc) for action, new_key, exc, _, _ in outcomes}

    for action in actions:
        if action["action"] == "exhausted":
            exhausted.append(action)
            lines.append(
                f"retry: step_id={action['step_id']} exhausted "
                f"(retry_count={action['retry_count']}/{action['max_retries']}); "
                "marked done with a failure note"
            )
            continue
        policy = action["policy"]
        new_key, exc = by_action.get(id(action), (None, None))
        if exc is not None or new_key is None:
            failure = exc or RuntimeError("replacement spawn returned no child key")
            lines.append(
                f"retry: re-dispatch FAILED for step_id={action['step_id']} "
                f"({type(failure).__name__}: {failure})"
            )
            continue
        redispatches.append((action, new_key))
        lines.append(
            f"retry: re-dispatched step_id={action['step_id']} -> "
            f"child_session_key={new_key}, "
            f"retry_count={action['retry_count']}/{policy['max_retries']}, "
            f"retry_delay_seconds={policy['retry_delay_seconds']}"
        )

    if redispatches or exhausted:
        updated, error = await persist_retry_actions(
            flow_id,
            flow,
            {
                "redispatches": redispatches,
                "exhausted": exhausted,
                "chain_updates": retry_chain_updates,
                "retired_keys": retry_retired_keys,
            },
            session_id=session_id,
        )
        if updated is None:
            # Spawned replacements are already alive and named by the error.
            return "\n" + "\n".join([*lines, error or ""])
    if exhausted:
        lines.append(
            "Exhausted step(s) need an explicit decision: resume the failure note or fail the flow."
        )
    return "\n" + "\n".join(lines)


@tool("taskflow_wait_all")
async def taskflow_wait_all(
    flow_id: str,
    timeout_seconds: float = 0.0,
    poll_interval_seconds: float = TASKFLOW_INFRA["wait_all_default_poll_interval_seconds"],
    session_id: SessionId = "",
) -> str:
    """Wait until the whole TaskFlow finishes or reaches a stopping point.

    Follows every auto-dispatched downstream wave (and retry replacement) of
    THIS flow until no dispatched steps remain, the flow becomes terminal, or
    the auto-computed DAG critical-path deadline elapses (default uses the
    configured maximum spawn depth and is also the upper bound). ``timeout_seconds``
    is retained for direct/internal callers and clamped between the
    depth-1-only critical path floor and that default ceiling;
    the merged model-facing ``taskflow`` schema hides and drops it so a caller
    cannot shorten the wait. Unrelated background children never block the
    return; an unknown already-cleaned run counts as settled. When the flow
    stops, the report lists the remaining non-done steps and the next action
    (finish / dispatch / resume / replan). A timeout returns a partial report
    and asks for another ``taskflow(action='wait_all')`` call.

    A settled (dead) child of a step carrying a retry_policy with budget left
    is re-dispatched automatically; the wait continues for its replacement
    within the same deadline. When the budget is exhausted the step is marked
    done with a failure-note result.

    With NOTHING dispatched the call returns at once with the per-status counts
    and the actionable next step (dispatch the ready / satisfied-blocked steps,
    resume upstream children, finish a terminal flow) — never a bare no-op.
    READY steps carrying ``auto: false`` are manual review checkpoints: they are
    never auto-dispatched, and the report names them so the main agent can
    inspect their upstream results and dispatch them explicitly.

    ``session_id`` is injected by the runtime and used only as the fallback
    requester for a replacement child when the flow has no creator key.
    """
    flow_id = (flow_id or "").strip()
    if not flow_id:
        return "Error: flow_id is required"

    if not _ensure_registry():
        return f"Error: subagent registry unavailable: {_REGISTRY_ERROR}"

    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return not_found_error(flow_id)

    state = flow.get("state") or {}
    steps = list(state.get("steps") or [])
    timeout_seconds = resolve_wait_all_timeout(steps, timeout_seconds)
    if not _dispatched_targets(steps):
        return _no_targets_report(
            flow_id,
            steps,
            str(flow.get("status") or ""),
            str(state.get("pause_reason") or ""),
        )

    interval = max(_MIN_POLL_INTERVAL_SECONDS, float(poll_interval_seconds))
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    settled_pairs: set[tuple[str, str]] = set()
    retry_notes: list[str] = []
    subscription: Any | None = None
    subscribed_keys: tuple[str, ...] = ()

    try:
        while True:
            flow = await store_sqlite.get_flow(flow_id, session_id) or flow
            state = flow.get("state") or {}
            steps = list(state.get("steps") or [])
            flow_status = str(flow.get("status") or "")
            if flow_status in TERMINAL_STATUSES:
                return _format_complete_report(
                    flow_id, flow, retry_notes=_join_retry_notes(retry_notes)
                )
            targets = _dispatched_targets(steps)
            if not targets:
                # A resume wave advanced the flow while we waited; report the
                # whole-flow stopping point rather than only the old snapshot.
                return _format_complete_report(
                    flow_id, flow, retry_notes=_join_retry_notes(retry_notes)
                )

            child_keys = tuple(child for _, child in targets if child)
            if child_keys != subscribed_keys:
                _unsubscribe_settle_events(subscription)
                subscription = _subscribe_settle_events(list(child_keys))
                subscribed_keys = child_keys
            elif subscription is not None:
                # Re-arm BEFORE the (synchronous) re-check. A notification that
                # lands after the check but before the wait leaves the event set,
                # so the wait returns immediately — no lost wakeup.
                subscription.rearm()

            try:
                report = [
                    (step_id, child_key, _settled(child_key)) for step_id, child_key in targets
                ]
            except Exception as exc:
                # The registry is an external seam: a lookup failure is an Error
                # string, never a raised exception at the tool boundary.
                return f"Error: subagent registry lookup failed: {exc}"

            if all(settled for _, _, settled in report):
                settled_pairs.update((sid, child) for sid, child, _ in report)
                retry_text = await _retry_settled_steps(flow_id, report, session_id)
                if retry_text.strip():
                    retry_notes.append(retry_text)
                latest = await store_sqlite.get_flow(flow_id, session_id) or flow
                latest_state = latest.get("state") or {}
                latest_steps = list(latest_state.get("steps") or [])
                latest_targets = _dispatched_targets(latest_steps)
                if not latest_targets:
                    return _format_complete_report(
                        flow_id, latest, retry_notes=_join_retry_notes(retry_notes)
                    )
                if any(pair not in settled_pairs for pair in latest_targets):
                    # Auto-resume started the next wave, or wait_all's retry
                    # spawned a replacement: keep waiting for the whole flow.
                    flow = latest
                    continue
                # The child sessions settled but the flow still shows the same
                # dispatched steps: auto-resume did not advance them, so return
                # the actionable manual-resume report instead of spinning.
                base = _format_report(flow_id, report, timed_out=False, steps=latest_steps)
                return base + _join_retry_notes(retry_notes)

            remaining = max(0.0, deadline - time.monotonic())
            if remaining <= 0:
                latest = await store_sqlite.get_flow(flow_id, session_id) or flow
                latest_steps = list(((latest or {}).get("state") or {}).get("steps") or [])
                return _format_report(
                    flow_id, report, timed_out=True, steps=latest_steps
                ) + _join_retry_notes(retry_notes)
            # Event first, fallback poll second: the caller's interval bounds
            # how long a MISSED notification can delay the return.
            wait_seconds = min(interval, remaining)
            if subscription is not None:
                await subscription.wait(wait_seconds)
            else:
                await asyncio.sleep(wait_seconds)
    finally:
        _unsubscribe_settle_events(subscription)


taskflow_wait_all.metadata = {"skip_heartbeat": True}
