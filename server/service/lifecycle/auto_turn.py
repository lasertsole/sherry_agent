"""Idle auto-turn trigger for completion injections.

`maybe_trigger_auto_turn` is a fire-and-forget entry point: it snapshots
session idleness via `detect_state`, spawns the turn runner as a
background asyncio task, and returns immediately — it NEVER awaits the turn
lifecycle.  The turn itself consumes `server.service.stream.messages.async_generate`
(an async generator) chunk-by-chunk and mirrors the WS frame contract of
`_run_stream`.  Under the new queueing semantics user input arriving during
an auto turn is queued (/9): the auto turn is never cancelled by user
presence and runs to completion.

One busy case is NOT a refusal: an after_agent hook (the plan-continuation
enforcer) calls this while the turn's own stream is still draining, so
``ws_task``/``answering`` are live. The runner waits (bounded by
``TODOLIST_INFRA["continuation_self_idle_wait_s"]``) for the end that is
already under way; a session still busy at the cap is a real user takeover and
the injection is dropped — the next turn end decides again.

Hard rules honored here: no import of the WS trigger module (it hangs
standalone), no writes to `_active_tasks` / `answering` / `_pending_args` (all
owned by `async_generate`), no direct SQLite access ( store is the only
persistence door), loguru-only logging.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from contextvars import ContextVar

from langchain_core.messages import HumanMessage

if TYPE_CHECKING:
    from robyn import WebSocketAdapter
from loguru import logger

from server.utils.ws_helpers import send_ws_json
from server.service.stream.driver import StreamDriver
from server.service.stream.trajectory import turn_scope, turn_start_event
from runtime.session.team_scope import team_log_scope
from agent.tools.subagent.announce.steering_queue import enqueue_steering
from agent.tools.subagent.registry.session_keys import normalize_session_key
from agent.tools.subagent.registry.session_state import (
    REASON_ANSWERING,
    REASON_AUTO_TURN_INFLIGHT,
    REASON_WS_TASK,
    detect_state,
    subscribe_busy_change,
    unsubscribe_busy_change,
)
from config.features import TODOLIST_INFRA
from runtime.session.relation_register import relation_register
from runtime.session.ws_push import broadcast_to_session
from server.service import get_pending_interrupt
from server.service.stream.messages import async_generate
from server.service.stream.turn_runner import on_turn_finished
from pub.types.message import MultiModalMessage


class AutoTurnOutcome(StrEnum):
    TRIGGERED = "triggered"
    ALREADY_PENDING = "already_pending"
    BUSY = "busy"


@dataclass(frozen=True)
class AutoTurnResult:
    outcome: AutoTurnOutcome
    session_key: str  # normalized BARE id
    reason: str | None = None  # SessionState.reason when BUSY


_INFLIGHT: dict[str, asyncio.Task[None]] = {}  # bare id -> auto-turn runner task
_INFLIGHT_LOCK = threading.Lock()  # NEVER held across await
#: Sessions whose auto-turn runner spawned the CURRENT task (the consumer
#: `_drive_turn` task inherits the context). A continuation hook fired from
#: inside that turn must chain a follow-up instead of seeing ALREADY_PENDING.
_AUTO_TURN_CTX: ContextVar[frozenset[str]] = ContextVar("sherry_auto_turn_ctx", default=frozenset())


def get_websocket_by_session_id(session_id: str) -> WebSocketAdapter | None:
    """Module-level seam over the RelationManager singleton (tests monkeypatch this)."""
    return relation_register.get_websocket_by_session_id(session_id)


async def _send_ws(websocket: WebSocketAdapter | None, payload: dict[str, Any]) -> None:
    """Best-effort WS delivery; the socket may be gone at any moment.

    Delegates to the shared :func:`server.utils.ws_helpers.send_ws_json`
    (the auto-turn path historically serialized with ``ensure_ascii=False``).
    """
    await send_ws_json(
        websocket,
        payload,
        ensure_ascii=False,
        warn_prefix="auto_turn: websocket send failed",
    )


async def maybe_trigger_auto_turn(
    session_key: str, injection: HumanMessage, *, _from_effects: bool = False
) -> AutoTurnResult:
    """Snapshot idleness and spawn the fire-and-forget auto turn (zero awaits here).

    A session that is busy ONLY because the turn it just finished is still
    draining its stream (``ws_task`` / ``answering``) is not a refusal: the
    caller *is* that turn's graph hook, so the runner waits (bounded) for the
    end that is already under way before it fires. Every other busy reason —
    a HITL wait, another auto turn — is a real refusal, returned unchanged.

    With the effect-queue execution flags on, a new turn is ENQUEUED and
    answered as ``triggered``; the worker later calls the implementation with
    ``_from_effects=True``, so the busy/wait semantics above still run there.
    Shadow mode records the intent and runs this function unchanged.
    """
    bare = normalize_session_key(session_key)
    if not bare:
        # Not our problem ( addresses real sessions): zero side effects.
        return AutoTurnResult(AutoTurnOutcome.BUSY, bare, "unknown_session")

    from runtime.effects import intent_log

    shadow_id: int | None = None
    shadow_generation: int | None = None
    if not _from_effects:
        from runtime.effects.config import (
            effects_execution_enabled,
            effects_shadow_enabled,
        )

        content = str(injection.content)
        digest = hashlib.sha256(content.encode("utf-8", "surrogateescape")).hexdigest()[:16]
        payload = {
            "session_key": session_key,
            # Effects worker runs outside any turn scope; this is how it binds
            # ``session_id`` on every handler log (structural trace, not text).
            "session_id": bare,
            "content": content,
            "metadata": getattr(injection, "metadata", None),
        }
        if effects_execution_enabled():
            intent_log.enqueue(kind="auto_turn", key=f"turn:{bare}:{digest}", payload=payload)
            return AutoTurnResult(AutoTurnOutcome.TRIGGERED, bare, "effects_queue")
        if effects_shadow_enabled():
            shadow_id, shadow_generation = intent_log.enqueue(
                kind="auto_turn", key=f"turn:{bare}:{digest}", payload=payload
            )

    try:
        result = await _maybe_trigger_auto_turn_impl(bare, injection)
    except Exception:
        if shadow_id is not None and shadow_generation is not None:
            try:
                intent_log.mark_retry(shadow_id, shadow_generation, time.time() + 5.0)
            except Exception:  # noqa: BLE001 - observation never breaks the path
                logger.exception("auto_turn: shadow retry mark failed")
        raise

    if shadow_id is not None and shadow_generation is not None:
        if result.outcome == AutoTurnOutcome.TRIGGERED:
            intent_log.mark_done(shadow_id, shadow_generation)
        else:
            intent_log.mark_retry(shadow_id, shadow_generation, time.time() + 5.0)
    return result


async def _maybe_trigger_auto_turn_impl(bare: str, injection: HumanMessage) -> AutoTurnResult:
    st = detect_state(bare)
    if st.busy and st.reason not in _SELF_BUSY_REASONS:
        return AutoTurnResult(AutoTurnOutcome.BUSY, bare, st.reason)
    with _INFLIGHT_LOCK:
        existing = _INFLIGHT.get(bare)
        if existing is not None and not existing.done():
            if bare in _AUTO_TURN_CTX.get():
                # The trigger came from INSIDE the running auto turn (the plan
                # continuation hook at that turn's after_agent). Refusing with
                # ALREADY_PENDING here stops the continuation chain after the
                # first auto turn — measured 2026-12-14: a 13-todo plan ended
                # with "refused (already_pending)" and never resumed. Chain a
                # follow-up that starts once this task finishes.
                async def _chained() -> None:
                    try:
                        await asyncio.wait({existing})
                    except asyncio.CancelledError:
                        return
                    await _run_auto_turn(bare, injection, wait_for_idle=False)

                task = asyncio.create_task(_chained())
                _INFLIGHT[bare] = task
                return AutoTurnResult(AutoTurnOutcome.TRIGGERED, bare, None)
            return AutoTurnResult(AutoTurnOutcome.ALREADY_PENDING, bare, None)
        task = asyncio.create_task(_run_auto_turn(bare, injection, wait_for_idle=st.busy))
        _INFLIGHT[bare] = task
    return AutoTurnResult(AutoTurnOutcome.TRIGGERED, bare, None)


#: Busy reasons that mean "the ending turn is still unwinding", not "somebody
#: else owns the session": the client's stream task is still live (and
#: ``answering`` still set) at the moment an after_agent hook runs.
_SELF_BUSY_REASONS = (REASON_WS_TASK, REASON_ANSWERING)


async def _wait_for_self_idle(bare: str) -> bool:
    """Wait (bounded) for the ending turn to release its own busy signals.

    Event-driven: a session-scoped subscription wakes the wait the moment a
    busy signal may have changed (turn end / WS task release / HITL clear), so
    a deferred directive fires immediately instead of at the next poll tick.
    ``continuation_self_idle_poll_s`` is kept as the BOUNDED FALLBACK — a
    missed notification cannot hang the directive, and the cap
    (``continuation_self_idle_wait_s``) is unchanged.

    :returns: True when the session reads idle (or only our own in-flight
        auto turn), False when it stayed busy past the cap — a real user turn
        took over, so the directive is dropped and the next turn end decides.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TODOLIST_INFRA["continuation_self_idle_wait_s"]
    fallback_wait = TODOLIST_INFRA["continuation_self_idle_poll_s"]
    try:
        subscription = subscribe_busy_change(bare)
    except Exception:  # noqa: BLE001 - fail-open: pure fallback polling
        subscription = None
    try:
        while True:
            # Re-arm BEFORE the (synchronous) state check: a signal change
            # between the check and the wait leaves the event set, so the wait
            # returns immediately — no lost wakeup.
            if subscription is not None:
                subscription.rearm()
            st = detect_state(bare)
            # REASON_AUTO_TURN_INFLIGHT is our own registration (the runner task
            # is in _INFLIGHT before its body starts) — not somebody else's
            # turn.
            if not st.busy or st.reason == REASON_AUTO_TURN_INFLIGHT:
                return True
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            wait_seconds = min(fallback_wait, remaining)
            if subscription is not None:
                await subscription.wait(wait_seconds)
            else:
                await asyncio.sleep(wait_seconds)
    finally:
        if subscription is not None:
            try:
                unsubscribe_busy_change(subscription)
            except Exception:  # noqa: S110 - a leaked subscription is only a hint
                pass


async def _run_auto_turn(
    bare: str, injection: HumanMessage, *, wait_for_idle: bool = False
) -> None:
    """Fire-and-forget runner: drive the turn to completion, abandon safely."""
    abandoned = False

    async def _abandon_once() -> None:
        # Never-started / shutdown: persist the injection as PENDING so the
        # next turn consumes it (the turn itself is never abandoned mid-run —
        # user input queues under the new semantics).
        nonlocal abandoned
        if abandoned:
            return
        abandoned = True
        try:
            _item = await enqueue_steering(bare, injection)
        except Exception as exc:  # noqa: BLE001 - abandon must never crash the runner
            logger.exception("auto_turn: abandon enqueue failed for {}: {}", bare, exc)

    consumer: asyncio.Task[None] | None = None
    ctx_token = _AUTO_TURN_CTX.set(_AUTO_TURN_CTX.get() | {bare})
    try:
        await asyncio.sleep(0)  # one yield: an already-received user frame can register first
        if wait_for_idle and not await _wait_for_self_idle(bare):
            # The session never went idle inside the cap: a real user turn took
            # over (or the stream is wedged). Drop it rather than inject into
            # somebody's turn — the next turn end decides again.
            logger.info(
                "auto_turn: session {} stayed busy past the self-idle cap; "
                "dropping the deferred injection",
                bare,
            )
            return
        st = detect_state(bare)
        # WHY exclude auto_turn_inflight: at gate time _INFLIGHT[bare] IS this
        # runner itself — maybe_trigger_auto_turn registered the task BEFORE the
        # task body ran, and its entry gate (above) already returned BUSY /
        # ALREADY_PENDING for genuinely busy or already-running sessions, while
        # _INFLIGHT + _INFLIGHT_LOCK guarantee at most one runner per session.
        # detect_state's frozen precedence (ws_task > answering > hitl_pending >
        # auto_turn_inflight) means a real user race still surfaces as a
        # higher-ranked reason and aborts here. Without the exclusion this gate
        # always self-trips (55d4457 added the signal; the gate predates it).
        if st.busy and st.reason != REASON_AUTO_TURN_INFLIGHT:
            logger.info(
                "auto_turn: session {} went busy before start ({}), abandoning", bare, st.reason
            )
            await _abandon_once()
            return
        consumer = asyncio.ensure_future(_drive_turn(bare, injection))
        try:
            _done, _pending = await asyncio.wait({consumer})
        except asyncio.CancelledError:
            # The runner itself was cancelled (shutdown): tear down and persist PENDING.
            if not consumer.done():
                consumer.cancel()
            # Join the consumer's unwind before abandoning: its finally runs
            # on_turn_finished (queue I/O). Orphaning it here lets event-loop
            # teardown cancel it mid-statement — a first-use _ensure_db cut
            # mid-init poisons the UserInputQueue singleton for every later
            # event loop (order-dependent 10 s stall).
            # return_exceptions=True: a cancelled/failed child surfaces as a
            # result, so only OUR re-cancellation raises here.
            try:
                await asyncio.gather(consumer, return_exceptions=True)
            except asyncio.CancelledError:
                pass  # re-cancelled mid-teardown: abandon stays best-effort
            if not consumer.done() or consumer.cancelled():
                try:
                    await asyncio.shield(_abandon_once())
                except asyncio.CancelledError:  # noqa: S110
                    pass
            raise
        if consumer.cancelled():
            await _abandon_once()
        elif (exc := consumer.exception()) is not None:
            logger.error("auto_turn: turn task crashed for {}: {!r}", bare, exc)
            # A MAIN-lane refusal (drain/shutdown) raises before the turn body
            # consumes the injection. Return it to the steering queue instead of
            # dropping it, so the next turn still sees it. Safe even if the body
            # had already run: enqueue_steering is idempotent on run_id and a
            # consumed row is never revived.
            await _abandon_once()
    finally:
        _AUTO_TURN_CTX.reset(ctx_token)
        with _INFLIGHT_LOCK:
            if _INFLIGHT.get(bare) is asyncio.current_task():
                _INFLIGHT.pop(bare, None)


async def _drive_turn(bare: str, injection: HumanMessage) -> None:
    """Consume the async_generate generator and forward the shared StreamDriver frames.

    The loop itself is the shared :class:`StreamDriver` template;
    ``_AutoTurnStreamDriver`` carries this site's knobs.
    """
    # (subagent-origin-tagging): extract the carrier metadata BEFORE the
    # MultiModalMessage flatten — the flatten to MultiModalMessage drops it, and
    # this is the only place the {internal, provenance, run_id, status} tag can
    # be forwarded into the graph input. Passed VERBATIM to async_generate as
    # origin (getattr-defensive: duck-typed non-BaseMessage injections carry no
    # metadata; None is legal and means "real user" downstream).
    inj_meta = getattr(injection, "metadata", None)
    # Duck-typed on purpose: BaseMessage .text (property, core 1.4.7) preferred,
    # str(content) fallback keeps non-BaseMessage injections from usable.
    raw_text = getattr(injection, "text", None)
    text = raw_text if isinstance(raw_text, str) else str(getattr(injection, "content", injection))
    message = MultiModalMessage(text=text)
    websocket = get_websocket_by_session_id(bare)
    # The auto-turn has no queue row to carry a turn identity, but every frame
    # and the active snapshot still need one: open the same turn scope the
    # queue/resume paths use and pass the id to the driver.
    # MAIN lane: auto-turn is a fire-and-forget task that would otherwise escape
    # the global cap queued user turns obey; under subagent-completion storms it
    # can burst. The runner is started via ensure_future from the trigger (no
    # slot held) and on_turn_finished does not re-acquire, so this cannot
    # self-lock. A lane refusal (drain/shutdown) surfaces as a consumer
    # exception, which _run_auto_turn abandons via enqueue_steering below.
    from runtime.lane import LaneType, lane_slot

    turn_id = uuid.uuid4().hex
    async with lane_slot(LaneType.MAIN):
        with turn_scope(turn_id, bare), team_log_scope(bare):
            turn_start_event(bare, source="auto", message_ids=[])
            await _AutoTurnStreamDriver(bare, websocket, turn_id=turn_id).drive(
                async_generate(bare, message, is_stream=True, origin=inj_meta)
            )


class _AutoTurnStreamDriver(StreamDriver):
    """Driver for the idle auto turn.

    Hard rules honored: never touches ``_active_tasks`` / ``answering`` /
    ``_pending_args`` (all owned by ``async_generate``). The done frame falls
    back to ``null`` (not ``""``/``0``) when no meta chunk arrived — the
    original wire shape of this path.

    It DOES set the HITL-pending flag now (``apply_hitl_pending`` below). It
    inherited the base class's no-op, which meant a headless auto turn that
    interrupted left the graph suspended while the session looked idle: the
    turn-end prune could then delete that very checkpoint and the drain could
    feed a new HumanMessage into the suspended graph.
    """

    done_model_name = None
    done_input_tokens = None
    done_output_tokens = None
    done_reasoning_tokens = None

    async def send_frame(self, payload: dict[str, Any]) -> None:
        await broadcast_to_session(self.session_id, payload, ensure_ascii=False)

    async def check_interrupt(self) -> dict[str, Any] | None:
        return await get_pending_interrupt(self.session_id)

    def apply_hitl_pending(self) -> None:
        """Flag the session HITL-pending — the base class's no-op lost it.

        Without this the interrupt was invisible to ``on_turn_finished`` (which
        then pruned checkpoints and kicked the drain) and to the drain loop
        itself, so a queued message could be injected into a suspended graph.
        """
        from agent.tools.subagent.registry.session_state import set_hitl_pending

        set_hitl_pending(self.session_id, True)

    def log_error(self, exc: Exception, elapsed: float) -> None:
        logger.error("auto_turn: turn failed for {}: {}", self.session_id, exc)

    def public_error(self, exc: Exception) -> str:
        from server.service.stream.diag import public_error_text

        return public_error_text(exc)

    async def on_finish(self) -> None:
        # the auto-turn owns no queue row (claim_row_id=None) — the
        # TurnRunner defers while a foreign CLAIMED row exists, so this only
        # kicks the drain for rows queued while the turn was running.
        await on_turn_finished(self.session_id)
