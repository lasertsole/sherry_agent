"""Shared stream-dispatch engine for ``async_generate`` / ``resume_agent``.

``server/service/messages.py`` carried two nearly identical copies of the
``stream_mode=["messages", "updates"]`` dispatch loop — updates-mode tool
handling, messages-mode tool-call tracking + streamed-args accumulation, and
text/reasoning emission — plus the tool-args stash and the per-chunk helpers
they rely on. This module owns the shared loop as a Template Method
(:class:`StreamTurn`); the two turn flavors live in ``messages.py`` as
subclasses overriding only their genuinely different hooks:

- ``_create_source``    — generate: context-assembled astream / ainvoke;
                          resume: ``Command(resume=...)`` astream;
- ``_extra_messages_frames`` — resume's HITL-denial tool_result path
                          (middleware ``*.after_model`` ToolMessages); the
                          generate turn has no counterpart;
- ``_note_tool_start``  — generate appends the ``**Calling tool ...**`` note
                          to the transcript accumulator; resume does not;
- ``_invoke_frames``    — generate's non-stream (``ainvoke``) emission;
- ``_final_frames``     — generate's terminal ``meta`` chunk (resume yields
                          none);
- ``_on_cancelled`` / ``_on_heartbeat_timeout`` — generate's best-effort
                          interrupted-marker writes; resume has none;
- ``_cleanup``          — both reset the shared tool-tracking state; generate
                          additionally closes the stream generator.

The pending tool-args stash (``_pending_args`` / ``_pending_raw``) and the
``_reasoning_delta`` / ``_normalize_text`` helpers moved here from
``messages.py`` verbatim (which re-imports them so their import path and the
per-session module state stay stable for existing tests).
"""

import asyncio
import json
import time
from contextlib import aclosing
from typing import Any, Literal
from collections.abc import AsyncGenerator

from langchain.messages import AIMessageChunk
from langchain_core.messages import BaseMessage, ToolCall, ToolCallChunk, ToolMessage
from agent.security.think_scrub import StreamingReasoningScrubber
from loguru import logger
from runtime import state_register_mem
from runtime.session.state_keys import StateKey
from agent.middlewares.heartbeat_staleness.core import HeartbeatTimeoutError
from pub.func.message.llm_error_classifier import FailoverReason, classify_api_error
from server.service.stream.diag import reraise_with_diag, stream_diag_init, stream_diag_summary
from server.service.stream.trajectory import (
    current_turn_id,
    next_turn_seq,
    project_frame,
    record_event,
    turn_end_event,
)


# Stash of pending tool args, keyed by [bare session id][tool_call_id] (the
# bare-id convention matches the answering flag). Populated at tool_start time
# and consumed when the matching ToolMessage arrives in "updates" mode.
# Per-session so concurrent sessions on separate WS connections never see each
# other's pending tool state.
_pending_args: dict[str, dict[str, dict]] = {}
# Raw JSON-fragment buffer per [bare session id][tool_id], accumulated until
# it parses to a dict.
_pending_raw: dict[str, dict[str, list[str]]] = {}

# Tool execution start times per [bare session id][tool_id], in
# ``time.monotonic()`` seconds. Captured when the tool_start frame goes out and
# consumed when its ToolMessage arrives, so ``tool_result`` carries the
# execution segment only: approval waits and queue time happen outside this
# window by construction (the frame is emitted when the tool actually starts).
# Monotonic, never wall clock — a backward NTP step must not produce a negative
# duration — and per session, so two sessions on one process never cross-read.
_tool_started_at: dict[str, dict[str, float]] = {}


def _stamped_or_measured_duration(session_id: str, tm: ToolMessage) -> int | None:
    """The persisted stamp when present, else this path's own measurement.

    Either way the start entry is consumed (``_consume_tool_duration`` pops),
    so an interrupted tool cannot leave a timer behind.
    """
    measured = _consume_tool_duration(session_id, tm.tool_call_id)
    stamped = (getattr(tm, "additional_kwargs", None) or {}).get("tool_duration_ms")
    if stamped is None:
        return measured
    try:
        return max(0, int(stamped))
    except (TypeError, ValueError):
        return measured


def _now_monotonic() -> float:
    """Clock indirection: tests inject a fake here instead of patching ``time``
    (loguru reads the same global clock while logging, which would consume a
    scripted iterator)."""
    return time.monotonic()


def _note_tool_started(session_id: str, tool_id: str | None) -> None:
    """Record when a tool's execution started (no-op without an id)."""
    if not session_id or not tool_id:
        return
    _tool_started_at.setdefault(session_id, {})[tool_id] = _now_monotonic()


def _consume_tool_duration(session_id: str, tool_id: str | None) -> int | None:
    """Milliseconds since :func:`_note_tool_started`, or ``None`` when unknown.

    Consuming pops the entry: a repeated result for the same tool id (a retried
    frame) reports ``None`` instead of a growing number, and the per-session
    bucket is dropped once empty so a long-lived process does not accumulate.
    """
    if not session_id or not tool_id:
        return None
    bucket = _tool_started_at.get(session_id)
    if not bucket:
        return None
    started = bucket.pop(tool_id, None)
    if not bucket:
        _tool_started_at.pop(session_id, None)
    if started is None:
        return None
    # round, not truncate: 0.85 s is 850 ms, not 849 (float 0.85*1000 is
    # 849.9999…; truncation would systematically under-report).
    return max(0, round((_now_monotonic() - started) * 1000))


# Markers some providers (e.g. MiniMax) emit in the partial text right before
# cutting the stream on a safety-filter hit, without a content_filter
# finish_reason.
_CONTENT_FILTER_KEYWORDS = ("new_sensitive", "content_filter", "safety")

# Cross-layer flags written for the middleware retry/fallback layer
# (agent/middlewares/llm_retry/core.py consumes them at its post-handler seam):
# - ``llm_partial_stream_stub``: the stream died mid-output (network cut
#   or silent end) after partial model output was already streamed — the next
#   model call must be retried, NOT boosted with larger max_tokens.
# - ``llm_partial_stream_cause``: FailoverReason value of what killed the
#   stream, so the retry reuses the real classification.
# - ``llm_content_filter_terminated``: a mid-stream safety cut — the
#   next model call must switch to the fallback chain or raise.
_STUB_FLAG_KEY = "llm_partial_stream_stub"
_STUB_CAUSE_KEY = "llm_partial_stream_cause"
_FILTER_TERMINATED_KEY = "llm_content_filter_terminated"


def _accumulate_pending_args(session_id: str, tool_id: str | None, raw_args) -> None:
    """Accumulate streamed ToolCall args fragments into the session's arg-bag.

    LangChain streams tool calls as a sequence of chunks: the first chunk carries
    the tool `id` with empty args, and subsequent (id-less) chunks carry the args
    as progressively-appended *partial JSON string fragments*. The old code waited
    for the first fragment to carry complete args, left the bag empty, so
    tool_start/tool_result both carried {} on the wire (and only after a page
    rebuild from the checkpointed final ToolCall did args appear).

    Buffering strategy:
    - A `str` fragment is APPENDED to a per-tool_id raw buffer; we then try to
      parse the whole buffer as JSON. As soon as it forms a non-empty dict the
      buffer is atomically parsed into the bag.
    - A `dict` value (the final complete ToolCall exposed via AIMessageChunk
      `.tool_calls`) is authoritative: it replaces both the bag value and the raw
      buffer immediately.
    - `None` / non-dict-non-str scalars are ignored.
    """
    if tool_id is None:
        return
    session_raw: dict[str, list[str]] = _pending_raw.setdefault(session_id, {})
    buf: list[str] = session_raw.setdefault(tool_id, [])

    if isinstance(raw_args, dict):
        if raw_args:
            _pending_args.setdefault(session_id, {})[tool_id] = raw_args
            session_raw[tool_id] = []
        return

    if isinstance(raw_args, str):
        buf.append(raw_args)
        joined = "".join(buf)
        try:
            parsed = json.loads(joined)
        except Exception as exc:
            # A partial JSON fragment is the NORMAL streaming shape: the first
            # chunks of every tool call fail to parse until the closing brace
            # arrives, and the final value is either the completed buffer here
            # or the authoritative dict branch above. Logging that at WARNING
            # emitted ~20k lines in one five-minute eval run (measured
            # 2026-12-13) and drowned real warnings in 6 MB of noise.
            logger.debug(
                "stream: pending tool args fragment not yet valid JSON session={} tool_id={}: {}",
                session_id,
                tool_id,
                exc,
            )
            return
        if isinstance(parsed, dict) and parsed:
            _pending_args.setdefault(session_id, {})[tool_id] = parsed
            session_raw[tool_id] = []
        return

    return


def _get_pending_args(session_id: str, tool_id: str | None) -> dict:
    """Read a tool's pending args for one session ({} when absent).

    Mirrors the old ``_pending_args.get(tool_id or "", {})`` wire contract so
    tool_start frames are unchanged.
    """
    return _pending_args.get(session_id, {}).get(tool_id or "", {})


def _pop_pending_args(session_id: str, tool_id: str) -> dict:
    """Consume a tool's pending args for one session ({} when absent).

    Mirrors the old ``_pending_args.pop(tool_id, {})`` contract for the
    tool_result frames (updates mode / HITL denial path).
    """
    return _pending_args.get(session_id, {}).pop(tool_id, {})


def _clear_pending_args(session_id: str) -> None:
    """Turn-end cleanup: drop ONLY this session's pending args.

    Replaces the old process-global ``_pending_args.clear()`` which wiped
    every session's state whenever any turn finished.
    """
    _pending_args.pop(session_id, None)
    _pending_raw.pop(session_id, None)


def _reasoning_delta(msg_chunk: BaseMessage) -> str:
    """Return the streamed reasoning delta carried on a message chunk.

    The reasoning normalizer (``models/LLMs/reasoning_normalizer.py``)
    guarantees every streamed chunk carries only its per-chunk DELTA under
    ``additional_kwargs["reasoning_content"]`` (provider alias keys folded in).
    The client APPENDS every ``{"type": "reasoning"}`` chunk it receives, so
    the value must be forwarded verbatim — cumulative values would duplicate
    the thinking text on the client, and langchain's own chunk aggregation
    concatenates string additional_kwargs values, so deltas also reconstruct
    the complete chain-of-thought on the final aggregated message (what gets
    checkpointed and persisted to the messages store).
    """
    kws: dict[str, Any] = getattr(msg_chunk, "additional_kwargs", None) or {}
    return kws.get("reasoning_content", "") or ""


def _normalize_text(content) -> str:
    """Normalize ToolMessage.content (str OR list of content blocks) into str."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                parts.append(block.get("text", ""))
        return "\n".join(parts)
    return str(content)


#: The session's ACTIVE turn engine (at most one per session: the queue
#: serializes turns and the resume path cancels/awaits the previous one). The
#: stream-resume handler reads a text snapshot from it; it registers on
#: ``run()`` and unregisters in the generator's ``finally``.
_ACTIVE_TURNS: dict[str, "StreamTurn"] = {}


def active_turn_snapshot(session_id: str) -> dict[str, Any] | None:
    """Text snapshot of the session's running turn, or ``None`` when idle."""
    engine = _ACTIVE_TURNS.get(session_id)
    if engine is None:
        return None
    return {
        "text": engine.ai_text,
        "has_reasoning": engine._has_reasoning,
        "seq": int(getattr(engine, "_frame_seq", 0)),
        "turn_id": str(getattr(engine, "turn_id", "") or ""),
    }


class StreamTurn:
    """Template Method over the ``["messages", "updates"]`` astream dispatch loop.

    Subclass contract (all hooks default to the resume turn's no-op behavior
    unless noted): see the module docstring. ``run`` yields the same typed
    dict chunks the two original generators yielded.
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        # The turn identity from the surrounding ``turn_scope``. Every frame
        # carries it so a reconnecting client can route a queued frame to the
        # turn it belongs to even when the turn changed during the reconnect.
        self.turn_id: str = current_turn_id.get("")
        # Transcript accumulator (drives the cancelled/timeout interrupt
        # marker on the generate turn; a running tool-call note is appended).
        self.ai_text: str = ""
        # Rolling model metadata accumulators, updated as chunks stream by. The
        # first chunk carries the model name; only the final chunk carries usage.
        self.meta_model_name: str | None = None
        self.meta_input_tokens: int | None = None
        self.meta_output_tokens: int | None = None
        # Reasoning tokens reported by thinking models
        # (usage_metadata.output_token_details.reasoning_tokens).
        self.meta_reasoning_tokens: int | None = None
        # finish_reason / stop_reason of the LAST model call ("stop", "length",
        # "max_tokens", ...) — drives the text-continuation decision.
        self.meta_finish_reason: str | None = None
        # What the turn's model calls produced so far. Drives the
        # reasoning-only continuation decision (thinking budget exhausted with
        # no visible answer needs a dedicated prompt, not "continue where you
        # left off") and the partial-stream-stub detection (output existed
        # when the stream died).
        self._has_reasoning: bool = False
        self._has_visible_text: bool = False
        # Inline <think>/<reasoning> blocks are moved out of the visible
        # answer as it streams (one scrubber per turn, so it survives the
        # continuation loop's source re-creations).
        self._think_scrubber = StreamingReasoningScrubber()
        # Tool calls seen streaming this turn, keyed by call id (or name
        # when the id has not arrived yet) — entries are removed when the real
        # ToolMessage lands, so whatever remains died mid-call.
        self._partial_tool_calls: dict[str, str] = {}
        # Whether the current/last model call produced tool calls. A truncated
        # response WITH tool calls goes through the max-tokens boost
        # (middleware re-call) instead of the text continuation. It is cleared
        # when the ToolMessage lands so a later text-only model call in the
        # same stream can still use text continuation.
        self._has_tool_calls: bool = False
        # Per-turn stream diagnostics (chunk/byte counters + first-chunk timing)
        # consumed by the failure path in run().
        self._diag: dict[str, Any] = stream_diag_init()
        # Per-turn monotonic frame sequence, carried on every emitted frame and
        # in the resume snapshot: a resumed client drops frames at or below the
        # snapshot's seq, so a frame produced before the snapshot but delivered
        # after it can never be appended twice.
        self._frame_seq: int = 0
        # Live-stream safety guard (None while the feature is off): every text
        # delta goes through it BEFORE it becomes a frame, so blocked content
        # never reaches the client — the guard holds one window back and the
        # caller emits only what it has already scanned.
        self._safety_guard: Any = None
        # One-shot notice after a block (the replacement text is emitted once).
        self._safety_cut_emitted: bool = False

    # ---- hooks ----------------------------------------------------------

    async def _prepare(self) -> None:
        """Run before ``answering`` is set (before the try block)."""

    def _arm_safety_guard(self) -> None:
        """Create this turn's stream guard when the feature is on (no-op otherwise).

        Re-armed at each phase (a max-tokens continuation restarts the stream):
        the previous phase's tail is flushed first so nothing held back is lost.
        """
        tail = self._flush_safety_tail()
        if tail:
            # The base _prepare runs before any frame exists; a tail here only
            # happens on a re-armed phase, whose frames were already yielded.
            self.ai_text += tail
        try:
            from agent.middlewares.safety_filter import StreamTextGuard, safety_enabled

            self._safety_guard = StreamTextGuard() if safety_enabled() else None
        except Exception:  # noqa: BLE001 - the filter must never cost a turn
            logger.debug("safety filter: guard unavailable", exc_info=True)
            self._safety_guard = None
        self._safety_cut_emitted = False

    def _flush_safety_tail(self) -> str:
        """End-of-stream scan of the held-back tail ('' without a guard)."""
        guard = self._safety_guard
        if guard is None:
            return ""
        try:
            return guard.flush()
        except Exception:  # noqa: BLE001
            logger.debug("safety filter: tail flush failed", exc_info=True)
            return ""

    def _safety_notice(self) -> str:
        """The replacement text a block substitutes (empty when unavailable)."""
        try:
            from agent.middlewares.safety_filter import safety_filter_config

            return str(safety_filter_config()["safe_replacement_message"])
        except Exception:  # noqa: BLE001
            return "[该内容已被安全过滤拦截]"

    def _notify_safety_hits(self) -> None:
        """Report this turn's stream hits once (log + WS frame)."""
        guard = self._safety_guard
        if guard is None or not getattr(guard, "hits", None):
            return
        try:
            from agent.middlewares.safety_filter import notify_safety

            blocked = bool(getattr(guard, "blocked", False))
            notify_safety(
                self.session_id,
                layer="stream_cut" if blocked else "output_keyword",
                action="block" if blocked else "replace",
                rule_count=len(guard.hits),
                message=(
                    "流式输出命中拦截规则，已截断"
                    if blocked
                    else "流式输出命中规则，命中部分已替换"
                ),
            )
        except Exception:  # noqa: BLE001
            logger.debug("safety filter: stream notify failed", exc_info=True)
        guard.hits.clear() if hasattr(guard.hits, "clear") else None

    async def _create_source(self) -> tuple[Literal["stream", "invoke"], Any]:
        """Return the turn's source: a chunk stream or an awaitable result."""
        raise NotImplementedError

    def _note_tool_start(self, tool_name: str) -> None:
        """Side effect when a new tool_start fires (transcript note)."""

    def _extra_messages_frames(
        self, msg_chunk: BaseMessage, metadata: dict[str, Any]
    ) -> list[dict]:
        """Frames to yield for messages-mode chunks consumed before the model
        filter (resume's HITL-denial tool_result path); empty = not consumed."""
        return []

    def _invoke_frames(self, result: dict[str, Any]) -> list[dict]:
        """Frames for a non-stream (ainvoke) result; updates meta accumulators."""
        return []

    def _tool_result_frames(self, tm: ToolMessage) -> list[dict]:
        """The ``tool_result`` + ``tool_end`` frames for one returned ToolMessage.

        Extracted from the updates loop so the wire shape — including the
        additive ``duration_ms`` — is testable without driving a whole stream.
        """
        tool_id = tm.tool_call_id
        name = state_register_mem.get_state(self.session_id, StateKey.CURRENT_TOOL_NAME, "")
        args = _pop_pending_args(self.session_id, tool_id)
        self._partial_tool_calls.pop(tool_id, None)
        # The ToolMessage closes the previous model call. If this flag is left
        # set for the whole turn, a later text-only response that hits
        # finish_reason=length is misclassified as a tool-call truncation and
        # never enters the text continuation loop — observed on HITL resume
        # turns that read files first and then planned in one long answer.
        self._has_tool_calls = False
        logger.info(
            "stream: tool result name={} tool_id={} status={}",
            name or "unknown",
            tool_id,
            "error" if getattr(tm, "status", None) == "error" else "ok",
        )
        return [
            {
                "type": "tool_result",
                "content": _normalize_text(tm.content),
                "tool_id": tool_id,
                "tool_name": name,
                "args": args,
                "error": bool(getattr(tm, "status", None) == "error"),
                # Additive field (old clients ignore it): the tool's execution
                # segment in ms. The PERSISTED value wins when the middleware
                # stamped one (it is the number history replay will show, so
                # live and replay agree); the frame-path measurement is the
                # fallback for messages the middleware never saw.
                "duration_ms": _stamped_or_measured_duration(self.session_id, tm),
            },
            # Robust tool_end: emitted here on the REAL ToolMessage, independent
            # of whether the model emitted adjacent text (image/vision tools
            # produce no text, and the old gating left their card running).
            {"type": "tool_end", "content": name},
        ]

    def _final_frames(self) -> list[dict]:
        """Frames yielded after normal completion (generate: the meta chunk)."""
        return []

    def _should_text_continue(self) -> tuple[bool, bool]:
        """Whether to inject a continuation prompt and re-stream after truncation.

        Returns ``(should_continue, is_reasoning_only)``: a reasoning-only
        continuation re-streams with the dedicated answer-now prompt.
        """
        if self.meta_finish_reason == "content_filter":
            # Safety-filtered responses must not enter the continuation loop;
            # flag the middleware layer so it can fall back or terminate.
            state_register_mem.set_state(self.session_id, StateKey.LLM_CONTENT_FILTER_BLOCKED, True)
        return False, False

    def _detect_mid_stream_content_filter(self) -> bool:
        """Detect a mid-stream safety cut that ended the stream WITHOUT a
        content_filter finish_reason (the stream just stops, or reports a
        plain ``stop``). Marks the turn and flags the middleware layer."""
        if self.meta_finish_reason not in (None, "stop", ""):
            return False
        if not self.ai_text:
            return False
        lowered = self.ai_text.lower()
        if not any(kw in lowered for kw in _CONTENT_FILTER_KEYWORDS):
            return False
        self.meta_finish_reason = "content_filter"
        state_register_mem.set_state(self.session_id, StateKey.LLM_CONTENT_FILTER_BLOCKED, True)
        state_register_mem.set_state(self.session_id, _FILTER_TERMINATED_KEY, True)
        logger.warning(
            "stream: mid-stream content filter detected (keyword heuristic), session={}",
            self.session_id,
        )
        return True

    def _mark_partial_stream_stub(self, cause_reason: str) -> None:
        """Flag a stream that ended abnormally after partial output.

        The middleware retry layer converts the flag into a classified retry
        on the NEXT model call — a network cut does not need larger
        max_tokens. Requires model-generated output (text or reasoning): a
        turn that produced none either never really started (the exception
        was already retried inside the middleware chain) or is a tool-only
        round, and must not poison the next call.
        """
        if not (self._has_visible_text or self._has_reasoning):
            return
        state_register_mem.set_state(self.session_id, _STUB_FLAG_KEY, True)
        state_register_mem.set_state(self.session_id, _STUB_CAUSE_KEY, cause_reason)
        logger.warning(
            "stream: partial output flagged as stub (cause={}, session={})",
            cause_reason,
            self.session_id,
        )

    def _build_dropped_tool_warning(self) -> str | None:
        """Name the tool calls the stream dropped mid-flight.

        A tool call whose chunks were still streaming when the stream died
        can never execute (its JSON is incomplete); naming the dropped calls
        tells the user why the action silently vanished.
        """
        if not self._partial_tool_calls:
            return None
        names = list(self._partial_tool_calls.values())
        name_str = ", ".join(names[:3])
        if len(names) > 3:
            name_str += f", +{len(names) - 3} more"
        return f"Stream stalled mid tool-call ({name_str}); the action was not executed."

    def _prepare_continuation(self, is_reasoning_only: bool = False) -> None:
        """Prepare state for a continuation re-restream (e.g., set a flag)."""

    async def _on_cancelled(self) -> None:
        """Best-effort persistence on the cancel path (generate: marker)."""

    async def _on_heartbeat_timeout(self, exc: HeartbeatTimeoutError) -> None:
        """Best-effort persistence on the timeout path (generate: marker)."""

    def _log_started(self) -> None: ...
    def _log_completed(self, elapsed: float) -> None: ...
    def _log_cancelled(self, elapsed: float) -> None: ...
    def _log_timeout(self, elapsed: float, exc: HeartbeatTimeoutError) -> None: ...
    def _log_failed(self, elapsed: float, exc: Exception) -> None: ...

    async def _cleanup(self, kind: Literal["stream", "invoke"] | None, source: Any) -> None:
        # Reset tool tracking state
        state_register_mem.set_state(self.session_id, StateKey.CURRENT_TOOL_NAME, "")
        state_register_mem.set_state(self.session_id, StateKey.CURRENT_TOOL_ID, "")
        state_register_mem.set_state(self.session_id, StateKey.ANSWERING, False)
        # Flag consumed by MaxTokensBoostMiddleware during model calls
        state_register_mem.delete_state(self.session_id, StateKey.IS_STREAM_TURN)
        _clear_pending_args(self.session_id)
        # The ANSWERING signal is one of the session's busy signals: wake any
        # event-driven idle waiter (the auto-turn's deferred continuation). A
        # wake is a HINT — the waiter re-runs detect_state, and a missed
        # notification costs one fallback poll. Lazy import: the subagent
        # registry package is too heavy for this module's import graph.
        try:
            from agent.tools.subagent.registry.session_state import (
                notify_busy_signals_changed,
            )

            notify_busy_signals_changed(self.session_id)
        except Exception:  # noqa: BLE001 - a wake hint must never fail a turn
            logger.debug("stream_dispatch: idle notification failed", exc_info=True)

    # ---- template -------------------------------------------------------

    def _project(self, frame: dict[str, Any]) -> None:
        """Project one emitted frame onto the trajectory ledger (fail-open).

        One call at the yield sites: every frame the turn emits passes through
        them, so the events the ledger cares about are recorded without a second
        instrumentation pass over the stream machinery.
        """
        turn_id = current_turn_id.get()
        if not turn_id:
            return
        # The SAME per-turn counter the agent-side hook events use: two counters
        # made every hook event sort before the turn's first frame.
        project_frame(frame, self.session_id, turn_id, next_turn_seq(turn_id))

    async def run(self) -> AsyncGenerator[dict[str, Any]]:
        """Stamp every frame with a per-turn monotonic ``seq`` before yielding.

        The resume snapshot carries the seq it was read at; a resumed client
        drops frames that are not newer, which closes the race between "snapshot
        read" and "in-flight frame delivered after the reply".
        """
        _ACTIVE_TURNS[self.session_id] = self
        try:
            async with aclosing(self._run_frames()) as frames:
                async for frame in frames:
                    self._frame_seq += 1
                    frame["seq"] = self._frame_seq
                    if self.turn_id:
                        frame["turn_id"] = self.turn_id
                    yield frame
        finally:
            if _ACTIVE_TURNS.get(self.session_id) is self:
                _ACTIVE_TURNS.pop(self.session_id, None)

    async def _run_frames(self) -> AsyncGenerator[dict[str, Any]]:
        start_time = time.time()
        self._log_started()
        await self._prepare()
        # Arm the stream guard HERE, not in the base ``_prepare``: subclasses
        # override that hook without calling super (the chat turn does), so a
        # hook there never ran for the path that matters.
        self._arm_safety_guard()

        # Control answering
        state_register_mem.set_state(self.session_id, StateKey.ANSWERING, True)

        kind: Literal["stream", "invoke"] | None = None
        source: Any = None
        try:
            # Outer loop: on text truncation (finish_reason=length,
            # no tool calls) the subclass's _should_text_continue re-streams
            # with a continuation prompt. The previous source is closed before
            # each re-creation; _final_frames/_log_completed fire ONCE after
            # the final iteration so the client sees a single meta chunk.
            while True:
                if source is not None and kind == "stream":
                    await self._close_source(source)
                kind, source = await self._create_source()
                # MaxTokensBoostMiddleware reads this flag to decide
                # whether a re-call must strip streaming callbacks.
                state_register_mem.set_state(
                    self.session_id, StateKey.IS_STREAM_TURN, kind == "stream"
                )

                if kind == "invoke":
                    result: dict[str, Any] = await source
                    for frame in self._invoke_frames(result):
                        yield frame
                else:
                    async for frame in self._stream_frames(source):
                        yield frame

                should_continue, is_reasoning_only = self._should_text_continue()
                if not should_continue:
                    break
                self._prepare_continuation(is_reasoning_only)

            for frame in self._flush_scrubber_frames():
                yield frame

            for frame in self._final_frames():
                yield frame

            elapsed = time.time() - start_time
            first_chunk_at = self._diag.get("first_chunk_at")
            ttfb_ms = round((first_chunk_at - start_time) * 1000) if first_chunk_at else None
            logger.info(
                "stream: turn completed in {:.0f}ms (ttfb={}, chunks={})",
                elapsed * 1000.0,
                f"{ttfb_ms}ms" if ttfb_ms is not None else "n/a",
                self._diag.get("chunks", 0),
            )
            turn_end_event(self.session_id, total_ms=elapsed * 1000.0, ttfb_ms=ttfb_ms)
            self._log_completed(elapsed)
        except asyncio.CancelledError:
            elapsed = time.time() - start_time
            # persist the interrupted marker (best-effort) BEFORE the
            # cancel frame — reconcile the checkpointer transcript while ai_text
            # still holds the partial answer. Never masks the frame below.
            await self._on_cancelled()
            yield {"type": "text", "content": "Request cancelled"}
            self._log_cancelled(elapsed)
        except HeartbeatTimeoutError as e:
            elapsed = time.time() - start_time
            # persist the interrupted marker (best-effort) BEFORE the
            # timeout frame — same contract as the cancel path above.
            await self._on_heartbeat_timeout(e)
            yield {
                "type": "text",
                "content": "\n\n**[Heartbeat Timeout]** Agent idle timeout exceeded — automatically terminated.",
            }
            self._log_timeout(elapsed, e)
        except Exception as e:
            elapsed = time.time() - start_time
            diag_summary = self._failure_diag(e)
            logger.exception("Stream failed: {}", diag_summary)
            self._log_failed(elapsed, e)
            # Trajectory ledger: the turn started (turn_start) and now failed —
            # without this row the timeline simply stops, which reads as "still
            # running" to anyone inspecting it. Best-effort: a ledger problem
            # must never mask the original error.
            try:
                record_event(
                    self.session_id,
                    "error",
                    {"error": type(e).__name__, "detail": diag_summary[:500]},
                )
            except Exception:  # noqa: BLE001 - diagnostics only
                logger.debug("trajectory error event failed", exc_info=True)
            reraise_with_diag(e, diag_summary)
        finally:
            await self._cleanup(kind, source)

    # ---- the per-chunk dispatch `run` drives ----------------------------

    async def _close_source(self, source: Any) -> None:
        """Close the previous phase's chunk stream (best-effort)."""
        try:
            await source.aclose()
        except Exception:  # noqa: S110
            pass  # generator teardown is best-effort between phases

    async def _stream_frames(self, source: Any) -> AsyncGenerator[dict[str, Any]]:
        """Every frame one chunk stream produces, plus the end-of-stream checks.

        The per-chunk dispatch is synchronous (``_updates_frames`` /
        ``_messages_frames`` build their frames as lists) so the wire shape of
        each chunk stays testable without driving a live model.
        """
        async for chunk in source:
            if state_register_mem.get_state(self.session_id, StateKey.ANSWERING) is False:
                raise asyncio.CancelledError

            mode: str = chunk[0]
            data: Any = chunk[1]
            if mode == "updates":
                for frame in self._updates_frames(data):
                    self._project(frame)
                    yield frame
            elif mode == "messages":
                # For "messages" mode, data is (message_chunk, metadata_dict).
                for frame in self._messages_frames(data[0], data[1]):
                    self._project(frame)
                    yield frame

        # End of this phase: the guard still holds its window — scan it and
        # emit whatever survived (a block here appends the replacement once).
        if self._safety_guard is not None:
            tail = self._flush_safety_tail()
            if tail:
                self.ai_text += tail
                self._has_visible_text = True
                self._diag["bytes"] += len(tail)
                yield {"type": "text", "content": tail}
            if self._safety_guard.blocked and not self._safety_cut_emitted:
                self._safety_cut_emitted = True
                notice = self._safety_notice()
                self.ai_text += notice
                self._has_visible_text = True
                yield {"type": "text", "content": notice}
            self._notify_safety_hits()

        # Stream ended: check for a provider mid-stream safety cut
        # that arrived without a content_filter finish_reason.
        self._detect_mid_stream_content_filter()
        # A stream that ends without ANY finish_reason did
        # not complete normally — the provider cut it silently.
        # Partial output means the answer died mid-flight.
        if not self.meta_finish_reason:
            self._mark_partial_stream_stub(FailoverReason.timeout.value)

    def _updates_frames(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        """Frames for one ``updates`` chunk (the tools node's ToolMessages)."""
        frames: list[dict[str, Any]] = []
        for node_name, state_update in data.items():
            if node_name != "tools":
                continue
            for tm in state_update.get("messages", []):
                if not isinstance(tm, ToolMessage):
                    continue
                frames.extend(self._tool_result_frames(tm))
                state_register_mem.set_state(self.session_id, StateKey.CURRENT_TOOL_ID, "")
        return frames

    def _messages_frames(
        self, msg_chunk: BaseMessage, metadata: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Frames for one ``messages`` chunk: text / reasoning / tool_start.

        Empty when the chunk is consumed elsewhere (or belongs to a non-model
        node); the accumulated frames preserve the streaming order — a
        tool_start still precedes the text that follows it in the same chunk.
        """
        extra_frames = self._extra_messages_frames(msg_chunk, metadata)
        if extra_frames:
            return extra_frames

        # Filter out outputs from non-model nodes in the lifecycle
        if (
            metadata.get("langgraph_node", None) != "model"
            or metadata.get("lc_source") == "summarization"
        ):
            return []

        frames: list[dict[str, Any]] = []
        if not isinstance(msg_chunk, AIMessageChunk):
            return frames

        self._diag["chunks"] += 1
        if self._diag["first_chunk_at"] is None:
            self._diag["first_chunk_at"] = time.time()
        self._capture_chunk_metadata(msg_chunk)

        # Tool call output logic
        tool_calls: list[ToolCall] | list[ToolCallChunk] = (
            msg_chunk.tool_calls
            if msg_chunk.tool_calls and len(msg_chunk.tool_calls) > 0
            else msg_chunk.tool_call_chunks
        )
        if (
            len(tool_calls) > 0
            or state_register_mem.get_state(self.session_id, StateKey.CURRENT_TOOL_ID, "").strip()
        ):
            frames.extend(self._tool_call_frames(msg_chunk, tool_calls))

        # NOTE: tool_end is emitted from the updates-mode "tools"
        # branch (on the real ToolMessage), so a tool that produces no
        # adjacent text still gets a completion signal. The old
        # messages-mode implementation gated on msg_chunk.content, which
        # is why image/vision tools (usually text-free) hung forever.
        # End tool call output logic

        # Conversation output logic
        if isinstance(msg_chunk.content, str) and len(msg_chunk.content) > 0:
            # A reasoning block held back entirely produces
            # no visible text (and must not count as one).
            res = self._think_scrubber.feed(msg_chunk.content)
            if self._safety_guard is not None:
                # Scan BEFORE emitting: the guard returns only text it has
                # already cleared (a block latches and returns nothing).
                res = self._safety_guard.feed(res) if res else ""
                if self._safety_guard.blocked and not self._safety_cut_emitted:
                    self._safety_cut_emitted = True
                    notice = self._safety_notice()
                    self.ai_text += notice
                    self._has_visible_text = True
                    frames.append({"type": "text", "content": notice})
            if res:
                self.ai_text += res
                self._has_visible_text = True
                self._diag["bytes"] += len(res)
                frames.append({"type": "text", "content": res})
            # Inline CoT found in ``content`` is moved to
            # the reasoning channel rather than dropped, so a
            # model that only emits ``<think>`` still fills the
            # client's thinking block (models that carry CoT in
            # ``additional_kwargs`` never hit this path).
            _inline_cot = self._think_scrubber.take_reasoning()
            if _inline_cot:
                self._has_reasoning = True
                frames.append({"type": "reasoning", "content": _inline_cot})

        # Model reasoning output logic
        # Reasoning models (DeepSeek thinking, GLM thinking, R1...)
        # stream their chain-of-thought via
        # `additional_kwargs['reasoning_content']` (NOT inline content).
        # The normalizer guarantees per-chunk DELTAS on that key, so
        # the value is forwarded verbatim — the client appends each
        # "reasoning" chunk, and chunk aggregation reconstructs the
        # complete CoT on the final message. Surfaces as a dedicated
        # "reasoning" chunk so the client can render a collapsible
        # thinking block on the same message as the final answer.
        _reasoning = _reasoning_delta(msg_chunk)
        if _reasoning and len(_reasoning) > 0:
            self._has_reasoning = True
            frames.append({"type": "reasoning", "content": _reasoning})
        # End model reasoning output logic
        # End conversation output logic
        return frames

    def _capture_chunk_metadata(self, msg_chunk: AIMessageChunk) -> None:
        """Fold a chunk's model name / usage / finish_reason into the accumulators.

        Every lookup is guarded so a missing field NEVER breaks the stream. The
        first chunk carries the model name; only the final chunk carries usage.
        """
        try:
            _resp_meta = getattr(msg_chunk, "response_metadata", None) or {}
            _model_name = _resp_meta.get("model_name") or _resp_meta.get("model")
            if _model_name:
                self.meta_model_name = _model_name
            _usage = getattr(msg_chunk, "usage_metadata", None)
            if _usage:
                if _usage.get("input_tokens") is not None:
                    self.meta_input_tokens = int(_usage["input_tokens"])
                if _usage.get("output_tokens") is not None:
                    self.meta_output_tokens = int(_usage["output_tokens"])
                _details = _usage.get("output_token_details") or {}
                if _details.get("reasoning_tokens") is not None:
                    self.meta_reasoning_tokens = int(_details["reasoning_tokens"])
            _finish = _resp_meta.get("finish_reason") or _resp_meta.get("stop_reason")
            if _finish:
                self.meta_finish_reason = _finish
        except (KeyError, TypeError, AttributeError):  # noqa: S110
            pass

    def _tool_call_frames(
        self,
        msg_chunk: AIMessageChunk,
        tool_calls: list[ToolCall] | list[ToolCallChunk],
    ) -> list[dict[str, Any]]:
        """Frames for the tool-call side of one chunk (tool_start, at most one).

        Also refreshes the pending arg-bag from the most complete ToolCall
        chunk. Tool calling is streamed as a sequence of fragments: the first
        chunk carries empty args, and later chunks progressively accumulate the
        full JSON. Capturing args only on the first fragment leaves
        _pending_args permanently empty, so tool_start/tool_result both carry {}
        on the wire (the tool bubble shows no args until the page is rebuilt
        from the checkpointed final ToolCall after refresh).

        This refresh runs on EVERY chunk (not just repeat_flag), so the
        accumulated dict from the final fragment supersedes the initial empty
        capture. A complete args dict always supersedes an earlier partial JSON
        string; we never let a later string fragment clobber an already-complete
        dict. Streamed tool-call args are fragmented: the first chunk carries the
        id with empty args, later (id-less) chunks carry partial-JSON string
        fragments. Accumulate them onto the effective tool id (persisted in the
        state register) so the bag is populated by the time tool_start/
        tool_result emit.
        """
        frames: list[dict[str, Any]] = []
        repeat_flag: bool = True  # Prevent duplicate tool call output
        tool_id: str | None = None  # current tool call id (unknown for dict-typed access)
        if len(tool_calls) > 0:
            self._has_tool_calls = True
            tool_call = tool_calls[0]
            # Remember every tool call whose chunks
            # started streaming; completed calls are
            # removed when their ToolMessage arrives.
            for tc in tool_calls:
                tc_name = tc.get("name")
                if tc_name:
                    self._partial_tool_calls.setdefault(tc.get("id") or tc_name, tc_name)

            if tool_call["name"]:
                if tool_call["name"].strip() or tool_call[
                    "name"
                ].strip() != state_register_mem.get_state(
                    self.session_id, StateKey.CURRENT_TOOL_NAME
                ):
                    state_register_mem.set_state(
                        self.session_id, StateKey.CURRENT_TOOL_NAME, tool_call["name"]
                    )

            if tool_call["id"]:
                tool_id = tool_call["id"]
                if tool_id.strip() or tool_id.strip() != state_register_mem.get_state(
                    self.session_id, StateKey.CURRENT_TOOL_ID
                ):
                    state_register_mem.set_state(self.session_id, StateKey.CURRENT_TOOL_ID, tool_id)
                    repeat_flag = False

        # IMPORTANT: the args fragment MUST come from tool_call_chunks
        # (the complete ordered partial-JSON stream, including the
        # leading `{`), NOT from the `tool_calls` ToolCall dict whose
        # args is an empty `{}` on the first chunk. Reading the dict
        # loses the opening brace, so the accumulated string can never
        # form valid JSON and tool_start/tool_result stay args={}.
        eff_tool_id: str | None = (
            tool_id
            or state_register_mem.get_state(self.session_id, StateKey.CURRENT_TOOL_ID, "").strip()
            or None
        )
        _arg_frag: str | None = None
        if msg_chunk.tool_call_chunks and len(msg_chunk.tool_call_chunks) > 0:
            _arg_frag = msg_chunk.tool_call_chunks[0].get("args")
        _accumulate_pending_args(self.session_id, eff_tool_id, _arg_frag)

        if not repeat_flag:
            tool_name = state_register_mem.get_state(
                self.session_id, StateKey.CURRENT_TOOL_NAME, ""
            )
            self._note_tool_start(tool_name)
            _note_tool_started(self.session_id, eff_tool_id)
            logger.info(
                "stream: tool start name={} tool_id={}", tool_name or "unknown", eff_tool_id
            )
            frames.append(
                {
                    "type": "tool_start",
                    "content": tool_name,
                    # The trajectory projects tool_start/tool_result into ONE row
                    # keyed by tool call id. Without this id the start event was
                    # keyed by the tool NAME while the result was keyed by the
                    # call id, so the two never merged and the persisted row
                    # kept the first chunk's empty args forever.
                    "tool_id": eff_tool_id,
                    "args": _get_pending_args(self.session_id, tool_id),
                }
            )
        return frames

    def _flush_scrubber_frames(self) -> list[dict[str, Any]]:
        """The scrubber's held-back tail: plain text, or an unterminated CoT.

        A held-back fragment that never became a tag is plain text the reader
        still owes; an unterminated reasoning block hands its content over to
        the reasoning channel instead.
        """
        frames: list[dict[str, Any]] = []
        trailing = self._think_scrubber.flush()
        if trailing:
            self.ai_text += trailing
            self._has_visible_text = True
            frames.append({"type": "text", "content": trailing})
        _tail_cot = self._think_scrubber.take_reasoning()
        if _tail_cot:
            self._has_reasoning = True
            frames.append({"type": "reasoning", "content": _tail_cot})
        return frames

    def _failure_diag(self, exc: Exception) -> str:
        """Classify a dead stream, mark the turn, and return the diagnostics line."""
        self._detect_mid_stream_content_filter()
        if self.meta_finish_reason == "content_filter":
            # The provider killed the stream on a safety filter —
            # either the explicit finish_reason carried in the metadata
            # or the keyword heuristic above. Flag for fallback.
            state_register_mem.set_state(self.session_id, StateKey.LLM_CONTENT_FILTER_BLOCKED, True)
            state_register_mem.set_state(self.session_id, _FILTER_TERMINATED_KEY, True)
        else:
            # The stream died mid-output — preserve the classified
            # cause so the retry layer reuses the real classification.
            self._mark_partial_stream_stub(classify_api_error(exc).reason.value)
        diag_summary = stream_diag_summary(self._diag, exc)
        dropped = self._build_dropped_tool_warning()
        if dropped:
            diag_summary = f"{diag_summary} | {dropped}"
        return diag_summary
