"""Delivery implementation for sub-agent results.

Supports dual-path delivery: sub→sub internal injection vs sub→user completion
message. Classifies errors as transient/permanent and applies appropriate retry
schedules including compaction-retry for nested sub-agent scenarios. Adds a
third, additive path: when a run announces to a main-agent session, the
completion is also routed into the requester's turn pipeline. A busy session
(including a headless/in-process turn without a WebSocket) goes to the
persistent steering queue, where ``SubagentCompletionDrainMiddleware`` injects
it before the next model call; an idle WebSocket session triggers auto-turn.
An idle no-WebSocket session keeps the notification-bell status quo. Consumed
injections are never re-enqueued; failed runs follow the same routing. The
third path is best-effort and log-only — it never awaits a turn/model call and
never alters the dual-path result. While another step in the same TaskFlow is
still DISPATCHED (SUBAGENT_INFRA["completion_coalesce_enabled"], default on),
the announcement skips the EventBus dual-path and auto-turn and only enters the
steering queue; the flow's last completion runs the normal channels and wakes
main once.
"""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, cast

from loguru import logger
from langchain_core.messages import HumanMessage

from config.features import SUBAGENT_INFRA
from runtime import hooks
from ..output_caps import resolve_subagent_output_caps
from ..types.registry import SubagentRunRecord, RunOutcome, RunOutcomeStatus
from ..types.delivery import DeliveryContext
from ..config import get_config
from .idempotency import build_idempotency_key
from .dispatch import AnnounceDeliveryResult, run_announce_dispatch
from .completion_message import (
    STATUS_BLOCKED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    build_completion_message,
)

_delivered_keys: set[str] = set()  # In-memory idempotency tracking
_delivery_mirror: dict[str, str] = {}  # Content-based deduplication mirror
# Max entries in the delivery mirror before eviction
_MIRROR_MAX = SUBAGENT_INFRA["delivery_mirror_max"]
_DELIVERED_KEYS_MAX = 10000
_DELIVERED_KEYS_EVICT_HALF = 5000

#: Per-run blocked verdicts learned from the TaskFlow auto-resume.
#:
#: The resume runs BEFORE the human-facing delivery, so its post-resume step
#: state is the only place the delivery layer can learn that an otherwise-OK
#: child's step was BLOCKED (CompletionJudge FAILED / caller-declared blocked). The
#: notice, the third-path marker and the internal injection all read it, so the
#: three channels agree instead of one saying "completed successfully".
#: Process-local and bounded; an entry is dropped once delivery settles.
_RESUME_BLOCKED: dict[str, str] = {}
_RESUME_NOTES_MAX = 256


def _remember_blocked_resume(run_id: str, reason: str) -> None:
    if len(_RESUME_BLOCKED) >= _RESUME_NOTES_MAX:
        _RESUME_BLOCKED.pop(next(iter(_RESUME_BLOCKED)), None)
    _RESUME_BLOCKED[run_id] = reason or "blocked by its TaskFlow step"


def _blocked_resume_reason(run_id: str) -> str | None:
    return _RESUME_BLOCKED.get(run_id)


def _format_result_for_parent(result_text: str | None, max_chars: int) -> str:
    """Render a child result for the parent: JSON summary or bounded legacy text."""
    text = result_text or ""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        data = None
    if isinstance(data, dict) and "summary" in data:
        status = str(data.get("status") or "completed")
        summary = str(data.get("summary") or "")
        lines = [f"Status: {status}"]
        if summary:
            lines.append(f"Summary: {summary}")
        details = data.get("details")
        if isinstance(details, list) and details:
            actions = "; ".join(str(item)[:200] for item in details[:5])
            if actions:
                lines.append(f"Key actions: {actions}")
        rendered = "\n".join(lines)
        if max_chars > 0 and len(rendered) > max_chars:
            rendered = rendered[:max_chars] + "\n... [truncated]"
        return rendered
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars] + "\n... [truncated]"
    return text


_TRANSIENT_PATTERNS = [
    re.compile(r"timeout", re.IGNORECASE),
    re.compile(r"connection\s*(reset|refused|aborted)", re.IGNORECASE),
    re.compile(r"temporarily\s*unavailable", re.IGNORECASE),
    re.compile(r"rate\s*limit", re.IGNORECASE),
    re.compile(r"queue\s*full", re.IGNORECASE),
    re.compile(r"retry", re.IGNORECASE),
    re.compile(r"ECONNRESET", re.IGNORECASE),
    re.compile(r"ECONNREFUSED", re.IGNORECASE),
    re.compile(r"ETIMEDOUT", re.IGNORECASE),
]

_PERMANENT_PATTERNS = [
    re.compile(r"not\s*found", re.IGNORECASE),
    re.compile(r"permission\s*denied", re.IGNORECASE),
    re.compile(r"unauthorized", re.IGNORECASE),
    re.compile(r"forbidden", re.IGNORECASE),
    re.compile(r"invalid\s*session", re.IGNORECASE),
    re.compile(r"session\s*expired", re.IGNORECASE),
    re.compile(r"channel\s*not\s*found", re.IGNORECASE),
    re.compile(r"ENOENT", re.IGNORECASE),
]

# Exponential backoff for transient errors
_TRANSIENT_RETRY_DELAYS_MS = SUBAGENT_INFRA["delivery_transient_retry_delays_ms"]
# Backoff for nested sub-agent compaction retries
_COMPACTION_RETRY_DELAYS_MS = SUBAGENT_INFRA["delivery_compaction_retry_delays_ms"]


def _is_already_delivered(run: SubagentRunRecord) -> bool:
    """Check idempotency set to prevent duplicate delivery."""
    key = build_idempotency_key(run.run_id, run.generation)
    return key in _delivered_keys


def _mark_delivered(run: SubagentRunRecord) -> None:
    """Record delivery in the idempotency set, evicting oldest entries when full."""
    key = build_idempotency_key(run.run_id, run.generation)
    _delivered_keys.add(key)
    if len(_delivered_keys) > _DELIVERED_KEYS_MAX:  # Evict oldest half when capacity exceeded
        oldest = list(_delivered_keys)[:_DELIVERED_KEYS_EVICT_HALF]
        for k in oldest:
            _delivered_keys.discard(k)


def _check_delivery_mirror(run: SubagentRunRecord) -> bool:
    """Content-based deduplication: skip if an identical result was already delivered."""
    content_key = f"{run.run_id}:{(run.completion.result_text or '')[:200]}"
    if content_key in _delivery_mirror:
        logger.debug("Delivery mirror hit for run {}, skipping duplicate", run.run_id)
        return True
    _delivery_mirror[content_key] = run.run_id
    if len(_delivery_mirror) > _MIRROR_MAX:  # Evict oldest half when capacity exceeded
        oldest = list(_delivery_mirror.items())[: _MIRROR_MAX // 2]
        for k, _ in oldest:
            _delivery_mirror.pop(k, None)
    return False


def classify_delivery_error(error: str) -> str:
    """Classify a delivery error as 'permanent', 'transient', or 'unknown'."""
    for pattern in _PERMANENT_PATTERNS:
        if pattern.search(error):
            return "permanent"
    for pattern in _TRANSIENT_PATTERNS:
        if pattern.search(error):
            return "transient"
    return "unknown"


def resolve_transient_retry_delay_ms(attempt: int) -> float:
    """Return the retry delay in seconds for the given transient error attempt index."""
    if attempt < len(_TRANSIENT_RETRY_DELAYS_MS):
        return _TRANSIENT_RETRY_DELAYS_MS[attempt] / 1000.0
    return _TRANSIENT_RETRY_DELAYS_MS[-1] / 1000.0


def resolve_compaction_retry_delay_ms(attempt: int) -> float:
    """Return the retry delay in seconds for the given compaction attempt index."""
    if attempt < len(_COMPACTION_RETRY_DELAYS_MS):
        return _COMPACTION_RETRY_DELAYS_MS[attempt] / 1000.0
    return _COMPACTION_RETRY_DELAYS_MS[-1] / 1000.0


# ── third delivery path (WS turn-input injection) ───────────────────
# Additive to the dual-path dispatch: completed runs announcing to a main-agent
# WS session also get their completion routed into the requester's turn
# pipeline. Third-party touches below stay lazy seams: module-level imports of
# the registry package would break the announce import order
# (registry/__init__ ↔ announce cycle), and the server-owned auto-turn trigger
# is resolved through runtime.hooks at call time so the agent layer never
# reaches up into server. Every seam is monkeypatchable for tests.
_AUTO_TURN_TRIGGERED = "triggered"  # AutoTurnOutcome value (str Enum); string compare keeps the server enum out of the agent layer

_injection_store = None  # lazy PendingInjectionStore singleton (default registry db path)


def _get_injection_store():
    """pending-injection store seam (lazy singleton; monkeypatched in tests)."""
    global _injection_store
    if _injection_store is None:
        from ..registry.pending_injections import PendingInjectionStore

        _injection_store = PendingInjectionStore()
    return _injection_store


def _detect_session_state(session_key: str):
    """busy/idle detector seam (sync; lazy import, monkeypatched in tests)."""
    from ..registry.session_state import detect_state

    return detect_state(session_key)


def _get_bound_websocket(session_id: str):
    """WS-binding seam (lazy): a live socket means a WS session; None means channel/unbound."""
    from runtime.session.relation_register import relation_register

    return relation_register.get_websocket_by_session_id(session_id)


def _enqueue_steering(session_key: str, injection: HumanMessage, *, flow_id: str | None = None):
    """steering-queue seam (lazy): memory append + SQLite persist in one step."""
    from .steering_queue import enqueue_steering

    return enqueue_steering(session_key, injection, flow_id=flow_id)


def _coalesce_enabled() -> bool:
    """Whether same-flow completion coalescing is enabled (config default on)."""
    return bool(SUBAGENT_INFRA.get("completion_coalesce_enabled", True))


def _is_main_session_requester(run: SubagentRunRecord) -> bool:
    """Only main-session requesters have the third path to carry a coalesced result."""
    raw = (run.requester_session_key or "").strip()
    if not raw:
        return False
    from ..registry.session_keys import normalize_session_key

    bare = normalize_session_key(raw)
    return bool(bare and bare != raw)


async def _remaining_dispatched_steps(run: SubagentRunRecord) -> int:
    """Count other steps still DISPATCHED in this run's flow (fail-open to 0)."""
    flow_id = str(getattr(run, "flow_id", "") or "").strip()
    if not flow_id or not _coalesce_enabled() or not _is_main_session_requester(run):
        return 0
    try:
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store

        return int(await taskflow_store.count_dispatched_steps(flow_id))
    except Exception as exc:  # noqa: BLE001 - a read failure must never block delivery
        logger.debug("Completion coalesce check skipped for run {}: {}", run.run_id, exc)
        return 0


_hook_misses_logged: set[str] = set()


def _resolve_hook(name: str) -> Callable[..., Any] | None:
    """Resolve a runtime hook, logging the first miss per name (once)."""
    fn = hooks.resolve(name)
    if fn is None and name not in _hook_misses_logged:
        _hook_misses_logged.add(name)
        logger.debug(
            "announce/delivery: runtime hook {!r} is not registered; "
            "the caller falls back to the steering queue",
            name,
        )
    return fn


def _trigger_auto_turn(session_key: str, injection: HumanMessage) -> Awaitable[Any] | None:
    """auto-turn trigger seam (fire-and-forget, never awaits the turn).

    Resolved through ``runtime.hooks`` so the announce layer never reaches up
    into the server stack. Unregistered (evals / unit tests / no server
    assembled) -> ``None`` ("not triggered"), which the caller turns into the
    steering-queue fallback (never drop).
    """
    trigger = _resolve_hook(hooks.MAYBE_TRIGGER_AUTO_TURN)
    if trigger is None:
        return None
    # the hook registry is a dynamic seam: the registered trigger is async by contract
    return cast(Awaitable[Any], trigger(session_key, injection))


def _resolve_builder_status(run: SubagentRunRecord) -> str:
    """Map a registry outcome to the completion-message vocabulary.

    ``ok → completed`` and ``killed by user_stop → interrupted`` are the two
    distinct terminal stories the parent must see. A run whose result reached
    its TaskFlow step but the step ended BLOCKED (budget-exhausted goal loop or
    a CompletionJudge FAILED verdict) is ``blocked`` — not completed and not
    failed: the work
    is preserved but its completion was never proven.
    """
    outcome = run.execution.outcome
    status = outcome.status if outcome is not None else RunOutcomeStatus.UNKNOWN
    if status == RunOutcomeStatus.BUDGET_EXHAUSTED:
        return STATUS_BLOCKED
    if status == RunOutcomeStatus.OK:
        run_id = str(getattr(run, "run_id", "") or "")
        if run_id and _blocked_resume_reason(run_id) is not None:
            return STATUS_BLOCKED
        return STATUS_COMPLETED
    error_text = (outcome.error if outcome is not None else "") or ""
    if status == RunOutcomeStatus.KILLED and "user_stop" in error_text.lower():
        return STATUS_INTERRUPTED
    return STATUS_FAILED


async def _route_completion_injection(run: SubagentRunRecord) -> None:
    """Route one completion injection into the requester's turn pipeline (the third path).

    Guards (any miss short-circuits to the status quo): main-session key prefix;
    run not already consumed (one query + one if). A bound WebSocket is required
    only for the IDLE auto-turn path: a busy session without a WebSocket (for
    example the in-process eval harness) still queues the completion in the
    persistent steering queue, which ``SubagentCompletionDrainMiddleware``
    drains before the next model call in that same turn. An idle session with no
    WebSocket keeps the old notification-bell status quo (no auto-turn).
    Never awaits a turn/model call.
    """
    raw = (run.requester_session_key or "").strip()
    if not raw:
        return
    from ..registry.session_keys import normalize_session_key

    bare = normalize_session_key(raw)
    if not bare or bare == raw:
        return  # child/swarm/unknown keys carry no main-session prefix — status quo
    websocket = _get_bound_websocket(bare)

    from ..registry.pending_injections import PendingInjectionStatus

    existing = await _get_injection_store().get(run.run_id)  # one query for the consumed marker
    if existing is not None and existing.status == PendingInjectionStatus.CONSUMED:
        logger.debug("Third path skipped for run {}: injection already consumed", run.run_id)
        return  # the parent turn already consumed it — no double-inject

    delivery_chars = resolve_subagent_output_caps(run.max_output_tokens).delivery_chars
    content = _format_result_for_parent(run.completion.result_text, delivery_chars)
    builder_status = _resolve_builder_status(run)
    injection = build_completion_message(run, content, builder_status)

    try:
        if await _remaining_dispatched_steps(run) > 0:
            # Another step in the same flow is still running: only park this
            # completion in the steering queue. The last completion wakes the
            # main agent once and its turn drains every queued result.
            await _enqueue_steering(bare, injection, flow_id=run.flow_id)
            logger.info(
                "Third path coalesced for run {}: another step in flow {} is still dispatched",
                run.run_id,
                run.flow_id,
            )
            return
        # A user-stopped child is information for the NEXT turn, never a reason
        # to start one automatically (the user just pressed stop).
        if builder_status == STATUS_INTERRUPTED:
            await _enqueue_steering(bare, injection, flow_id=run.flow_id)
            return
        state = _detect_session_state(bare)
        if state.busy:
            await _enqueue_steering(bare, injection, flow_id=run.flow_id)
            return
        if websocket is None:
            # No WS and idle: do not auto-start a turn without a turn pipeline.
            logger.debug(
                "Third path skipped for run {}: no websocket and session is idle",
                run.run_id,
            )
            return
        pending = _trigger_auto_turn(bare, injection)
        if pending is None:
            # no auto-turn trigger registered (evals, unit tests, no server)
            await _enqueue_steering(bare, injection, flow_id=run.flow_id)
            return
        result = await pending
        if getattr(result, "outcome", None) == _AUTO_TURN_TRIGGERED:
            return
    except Exception as exc:  # noqa: BLE001 - routing failure falls through to the persist fallback
        logger.warning("Third-path routing failed for run {}: {}", run.run_id, exc)
    try:
        # persist so the next turn consumes it
        await _enqueue_steering(bare, injection, flow_id=run.flow_id)
    except Exception as exc:  # noqa: BLE001 - log-only by contract
        logger.exception("Third-path fallback enqueue failed for run {}: {}", run.run_id, exc)


async def route_subagent_failure_notification(run: SubagentRunRecord) -> None:
    """Failure trigger for runs that never enter the standard announce flow.

    Runs with completion not required skip the announce gate in
    registry/lifecycle.py entirely; this routes their failure outcome through
    the same third path so the requester's WS session still receives
    ``[subagent:{name} failed]``. Best-effort: exceptions are log-only.
    """
    try:
        await _route_completion_injection(run)
    except Exception as exc:  # noqa: BLE001 - log-only by contract
        logger.warning("Failure notification skipped for run {}: {}", run.run_id, exc)


async def _maybe_route_third_path(run: SubagentRunRecord, result: AnnounceDeliveryResult) -> None:
    """Gate the third path behind a successful dual-path dispatch.

    Thin wrapper called after the dual-path dispatch in deliver_subagent_announcement;
    best-effort and log-only — it never alters the existing announce result.
    """
    if not getattr(result, "success", False):
        return
    try:
        await _route_completion_injection(run)
    except Exception as exc:  # noqa: BLE001 - third path must not break delivery
        logger.warning("Third-path injection skipped for run {}: {}", run.run_id, exc)


async def _deliver_subagent_announcement_impl(
    run: SubagentRunRecord,
) -> AnnounceDeliveryResult:
    """Deliver a sub-agent's completion announcement with idempotency, suspension, and retry logic."""
    config = get_config()

    if _is_already_delivered(run):
        return AnnounceDeliveryResult(success=True)

    if _check_delivery_mirror(run):
        return AnnounceDeliveryResult(success=True)

    if not run.completion.required:
        from ..registry import mark_delivery_delivered, set_run_durable

        updated = mark_delivery_delivered(run)
        set_run_durable(updated)
        return AnnounceDeliveryResult(success=True)

    from ..registry import (
        mark_delivery_in_progress,
        mark_delivery_delivered,
        mark_delivery_suspended,
        count_pending_descendant_runs,
        set_run,
        set_run_durable,
    )

    pending_count = count_pending_descendant_runs(run.requester_session_key)
    if pending_count >= config.delivery_suspend_hard_cap:
        updated = mark_delivery_suspended(run)
        set_run_durable(updated)
        return AnnounceDeliveryResult(success=False, suspended=True, error="Hard cap exceeded")

    updated = mark_delivery_in_progress(run)
    set_run_durable(updated)
    run = updated

    target_key = run.requester_session_key
    try:
        from ..hooks.progress import fire_delivery_target_hook

        redirect = await fire_delivery_target_hook(run, target_key)
        if redirect is not None:
            logger.info(
                "Delivery target hook redirected run {} from {} to {}",
                run.run_id,
                target_key,
                redirect,
            )
            run = run.model_copy(update={"requester_session_key": redirect})
            set_run(run)
    except Exception as e:
        logger.debug("fire_delivery_target_hook error: {}", e)

    # The flow's own record moves first: a TaskFlow-dispatched child resumes its
    # flow (which auto-dispatches the next wave) BEFORE the human-facing
    # announcement goes out, so the answer the AI reads already reflects the
    # advanced flow instead of asking it to resume.
    await _try_auto_resume_taskflow(run)

    remaining = await _remaining_dispatched_steps(run)
    if remaining > 0:
        logger.info(
            "Completion coalesced for run {}: {} other step(s) still dispatched in flow {}",
            run.run_id,
            remaining,
            run.flow_id,
        )
        result = AnnounceDeliveryResult(success=True, dispatch_path=["coalesced"])
    else:
        result = await run_announce_dispatch(run, _deliver_with_retry)

    if result.success:
        # third path (additive): also route the completion injection into a
        # main-agent WS session's turn pipeline. Best-effort and log-only — the
        # dual-path result and bookkeeping below are never altered.
        await _maybe_route_third_path(run, result)
        _mark_delivered(run)
        updated = mark_delivery_delivered(run)
        set_run_durable(updated)
        _RESUME_BLOCKED.pop(run.run_id, None)
    elif not result.suspended:
        now = time.monotonic()
        from ..registry.delivery_state import should_discard_delivery

        if should_discard_delivery(
            run, config.max_announce_retry_count, config.announce_hard_expiry_ms, now
        ):
            from ..registry import mark_delivery_discarded

            updated = mark_delivery_discarded(run, reason="max_retries_or_expiry")
            set_run_durable(updated)
            result.terminal = True
            _RESUME_BLOCKED.pop(run.run_id, None)
        elif pending_count >= config.delivery_suspend_soft_cap:
            updated = mark_delivery_suspended(run)
            set_run_durable(updated)
            result.suspended = True

    return result


async def deliver_subagent_announcement(
    run: SubagentRunRecord, *, _from_effects: bool = False
) -> AnnounceDeliveryResult:
    """Public entry point; optionally hands delivery to the effect worker.

    With the execution flags on, a call is ENQUEUED and answered as accepted;
    the worker later calls this function again with ``_from_effects=True`` so
    the existing delivery body runs (its registry idempotency still guarantees
    exactly-once visible delivery). Shadow mode records the intent and runs the
    original body unchanged.
    """
    shadow_id: int | None = None
    shadow_generation: int | None = None
    intent_log: Any | None = None
    if not _from_effects:
        from runtime.effects import intent_log
        from runtime.effects.config import (
            effects_execution_enabled,
            effects_shadow_enabled,
        )

        # Effects worker runs outside any turn scope; stamp the requester
        # session so its handler logs are attributable (structural, not text).
        from ..registry.session_keys import normalize_session_key

        payload = {
            "run_id": run.run_id,
            "session_key": run.requester_session_key,
            "session_id": normalize_session_key(run.requester_session_key),
            "result_text": (run.completion.result_text or "")[:24000],
        }
        if effects_execution_enabled():
            intent_log.enqueue(
                kind="completion_notice",
                key=f"run:{run.run_id}",
                payload=payload,
            )
            return AnnounceDeliveryResult(success=True)
        if effects_shadow_enabled():
            shadow_id, shadow_generation = intent_log.enqueue(
                kind="completion_notice",
                key=f"run:{run.run_id}",
                payload=payload,
            )

    try:
        result = await _deliver_subagent_announcement_impl(run)
    except Exception:
        if intent_log is not None and shadow_id is not None and shadow_generation is not None:
            try:
                intent_log.mark_retry(shadow_id, shadow_generation, time.time() + 5.0)
            except Exception:  # noqa: BLE001 - observation must never break delivery
                logger.exception("completion delivery: shadow retry mark failed")
        raise

    if intent_log is not None and shadow_id is not None and shadow_generation is not None:
        if result.success:
            intent_log.mark_done(shadow_id, shadow_generation)
        elif getattr(result, "terminal", False):
            intent_log.mark_abandoned(shadow_id, shadow_generation)
        else:
            intent_log.mark_retry(shadow_id, shadow_generation, time.time() + 5.0)
    return result


async def _try_auto_resume_taskflow(run: SubagentRunRecord) -> bool:
    """Inject this child's result into its TaskFlow, if a flow dispatched it.

    The loop-closure half of the announce pipeline: without it the AI has to
    read the delivered result and call ``taskflow_resume`` itself before the
    next wave moves — two extra AI turns per step. ``taskflow_resume``'s own
    ``auto_dispatch`` then starts the wave it unlocked, so a flow advances with
    the AI supervising the exceptions (judge BLOCK / failures / finish) rather
    than driving every step.

    Fail-open in both directions: no flow owns this child, or the resume raised
    -> ``False`` and the caller keeps the historical behaviour (the result is
    delivered to the session, the AI resumes manually).
    """
    try:
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store

        # Chain steps share one child_session_key: route by the run's own
        # flow_id/step_id instead of scanning active flows for a first match.
        flow = None
        if getattr(run, "flow_id", None):
            flow = await taskflow_store.get_flow_by_id(str(run.flow_id))
        if flow is None:
            flow = await taskflow_store.get_flow_for_child_session(run.child_session_key)
        if flow is None:
            return False
        flow_id = str(flow.get("flow_id") or "")
        if not flow_id:
            return False
        from agent.tools.taskflow.tools.taskflow_resume import taskflow_resume

        result_text = (run.completion.result_text or "").strip()
        # Resume is scoped to the flow's OWNER session. Passing the child key
        # here made the session-scoped lookup miss every real flow, so the
        # auto-resume silently failed and the flow waited for a manual turn.
        owner_session_id = str(flow.get("session_id") or "").strip()
        if not owner_session_id:
            return False
        # A run that timed out or was killed did NOT do the step's work, so the
        # step must fail rather than be marked done with an empty/short result:
        # a DONE step unlocks its dependents, and they would build on nothing.
        # A budget-exhausted goal loop DID do work but never proved it complete:
        # block the step (partial result preserved, dependents stay blocked) so
        # the agent can read the partial output, retry, or replan.
        outcome_status = getattr(getattr(run, "execution", None), "outcome", None)
        outcome_status = getattr(outcome_status, "status", None)
        if outcome_status in (
            RunOutcomeStatus.TIMEOUT,
            RunOutcomeStatus.KILLED,
            RunOutcomeStatus.ERROR,
        ):
            declared_outcome = "failure"
        elif outcome_status == RunOutcomeStatus.BUDGET_EXHAUSTED:
            declared_outcome = "blocked"
        else:
            declared_outcome = None
        answer = await taskflow_resume.coroutine(  # type: ignore[attr-defined]  # dynamic BaseTool
            flow_id=flow_id,
            child_session_key=run.child_session_key,
            result=result_text,
            session_id=owner_session_id,
            step_outcome=declared_outcome,
            step_id=getattr(run, "step_id", None) or "",
        )
        first_line = answer.splitlines()[0] if answer else ""
        if isinstance(answer, str) and answer.startswith("Error:"):
            # The flow refused the resume (conflict exhausted, not found, ...).
            # The result is still delivered to the session; the caller is told
            # the auto-resume did NOT land, so the answer is not silently gone.
            logger.warning(
                "TaskFlow auto-resume failed for run {}: flow={} -> {}",
                run.run_id,
                flow_id,
                first_line,
            )
            return False
        logger.info(
            "TaskFlow auto-resume for run {}: flow={} -> {}",
            run.run_id,
            flow_id,
            first_line,
        )
        await _remember_blocked_step(run, flow_id, owner_session_id)
        return True
    except Exception:
        logger.debug("TaskFlow auto-resume skipped for run {}", run.run_id, exc_info=True)
        return False


async def _remember_blocked_step(
    run: SubagentRunRecord, flow_id: str, owner_session_id: str
) -> None:
    """Record a post-resume BLOCKED step so every notification channel agrees.

    The resume answer's first line never says "blocked", so the step's own
    post-resume state is the authority. Read once, best-effort: a read failure
    leaves the delivery on the outcome-derived status (fail-open).
    """
    try:
        from agent.tools.taskflow.registry import store_sqlite as taskflow_store

        flow = await taskflow_store.get_flow(flow_id, owner_session_id)
        steps = list(((flow or {}).get("state") or {}).get("steps") or [])
        run_step_id = str(getattr(run, "step_id", None) or "")
        step = None
        if run_step_id:
            step = next((s for s in steps if str(s.get("step_id") or "") == run_step_id), None)
        if step is None:
            step = next(
                (s for s in steps if s.get("child_session_key") == run.child_session_key), None
            )
        if step is None or str(step.get("status") or "") != "blocked":
            return
        reason = " ".join(str(step.get("block_reason") or "").split())
        _remember_blocked_resume(run.run_id, reason)
        logger.info(
            "TaskFlow auto-resume for run {} blocked step {}: {}",
            run.run_id,
            step.get("step_id"),
            reason or "(no reason recorded)",
        )
    except Exception:
        logger.debug("post-resume blocked-step read skipped for run {}", run.run_id)


async def _deliver_with_retry(run: SubagentRunRecord, **kwargs) -> AnnounceDeliveryResult:
    """Attempt delivery with retries, classifying errors and applying appropriate backoff."""
    config = get_config()
    compaction_attempt = 0

    for attempt in range(config.announce_retry_max):
        try:
            ctx = _build_delivery_context(run)
            if ctx.is_requester_subagent:
                await _deliver_internal_injection(ctx)
            else:
                await _deliver_completion_message(ctx)
            return AnnounceDeliveryResult(success=True)
        except Exception as e:
            error_str = str(e)
            error_class = classify_delivery_error(error_str)
            logger.warning(
                "Announce delivery attempt {}/{} failed for run {} [{}]: {}",
                attempt + 1,
                config.announce_retry_max,
                run.run_id,
                error_class,
                error_str,
            )

            if error_class == "permanent":
                logger.exception(
                    "Permanent delivery error for run {}, aborting: {}", run.run_id, error_str
                )
                return AnnounceDeliveryResult(success=False, error=f"permanent: {error_str}")

            from ..registry import mark_delivery_failed, set_run_durable

            updated = mark_delivery_failed(run, error_str)
            set_run_durable(updated)
            run = updated

            if error_class == "transient":
                delay = resolve_transient_retry_delay_ms(attempt)
            elif error_class == "unknown" and ":subagent:" in (run.requester_session_key or ""):
                # Nested sub-agent requester may need compaction retry instead of standard backoff
                compaction_attempt += 1
                delay = resolve_compaction_retry_delay_ms(compaction_attempt - 1)
            else:
                from ..registry.helpers import resolve_announce_retry_delay_seconds

                delay = resolve_announce_retry_delay_seconds(
                    attempt, config.announce_retry_delay_base_ms
                )

            await asyncio.sleep(delay)

    return AnnounceDeliveryResult(success=False, error="Max retries exceeded")


def _build_delivery_context(run: SubagentRunRecord) -> DeliveryContext:
    """Build a DeliveryContext from a run record, resolving the announce origin."""
    from .origin import resolve_announce_origin

    origin = resolve_announce_origin(run)

    return DeliveryContext(
        requester_session_key=run.requester_session_key,
        child_session_key=run.child_session_key,
        child_label=run.label,
        task=run.task,
        result_text=run.completion.result_text,
        outcome=run.execution.outcome or RunOutcome(),
        run_id=run.run_id,
        depth=run.depth,
        is_requester_subagent=origin.is_requester_subagent,
        max_output_tokens=run.max_output_tokens,
    )


async def _deliver_internal_injection(ctx: DeliveryContext) -> None:
    """Deliver result as an internal injection to a sub-agent requester session."""
    from ..events import InboundMessage, get_event_bus

    if ctx.outcome.status == RunOutcomeStatus.BUDGET_EXHAUSTED or (
        _blocked_resume_reason(ctx.run_id) is not None
    ):
        status = STATUS_BLOCKED
    else:
        status = "ok" if ctx.outcome.status == "ok" else ctx.outcome.status.value
    content = f"[Subagent Internal] {ctx.child_label or ctx.task[:30]}: {status}"
    if ctx.result_text:
        summary = _format_result_for_parent(ctx.result_text, 500)
        content += f"\n{summary}"

    msg = InboundMessage(
        channel="system",
        sender_id="subagent_internal",
        chat_id="direct",
        content=content,
        session_id=ctx.requester_session_key,
        metadata={
            "injected_event": "subagent_internal_update",
            "subagent_run_id": ctx.run_id,
            "subagent_child_session_key": ctx.child_session_key,
            "internal": True,
        },
    )

    bus = get_event_bus()
    await bus.publish_internal(msg)


async def _deliver_completion_message(ctx: DeliveryContext) -> None:
    """Deliver result as a user-facing completion message to the requester session."""
    from ..events import InboundMessage, get_event_bus

    status_text = "completed successfully"
    blocked_reason = _blocked_resume_reason(ctx.run_id)
    if blocked_reason:
        status_text = f"blocked ({blocked_reason[:300]})"
    elif ctx.outcome.status == RunOutcomeStatus.BUDGET_EXHAUSTED:
        status_text = "blocked (budget exhausted — partial result, completion not proven)"
    elif ctx.outcome.status == "killed":
        status_text = (
            "interrupted by the user"
            if "user_stop" in (ctx.outcome.error or "").lower()
            else "killed"
        )
    elif ctx.outcome.status == "error":
        status_text = f"failed: {ctx.outcome.error or 'unknown error'}"
    elif ctx.outcome.status == "timeout":
        status_text = "timed out"

    content_parts = [f"**[Subagent Task]** [{ctx.child_label or ctx.task[:30]}]"]
    content_parts.append(f"Status: {status_text}")
    content_parts.append(f"Task: {ctx.task}")
    if ctx.result_text:
        delivery_chars = resolve_subagent_output_caps(ctx.max_output_tokens).delivery_chars
        text = _format_result_for_parent(ctx.result_text, delivery_chars)
        content_parts.append(f"Result:\n{text}")
    elif ctx.outcome.status == "timeout":
        # No partial result to show: the first turn timed out before any text
        # was extracted. The child's checkpoint still holds its iterations, so
        # point the caller at the reader instead of leaving it with nothing.
        content_parts.append(
            "Partial work may be available — use sessions_messages"
            f'(target_session_key="{ctx.child_session_key}") to review what was '
            "accomplished before the timeout."
        )
    content_parts.append(
        "\nPlease review the sub-agent execution results above. Provide further instructions if needed."
    )

    msg = InboundMessage(
        channel="system",
        sender_id="subagent",
        chat_id="direct",
        content="\n\n".join(content_parts),
        session_id=ctx.requester_session_key,
        metadata={
            "injected_event": "subagent_result",
            "subagent_run_id": ctx.run_id,
            "subagent_child_session_key": ctx.child_session_key,
        },
    )

    bus = get_event_bus()
    await bus.publish_internal(msg)
