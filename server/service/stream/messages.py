import asyncio
import base64
from dataclasses import dataclass
from config.features import MEDIA_PIPELINE, WS_STREAM
from loguru import logger
from pub.func.media.image_compress import ImageTooLargeError, prepare_for_model
from agent import built_agent
from agent import core as agent_core
from langgraph.types import Command
from typing import Any, Literal
from collections.abc import AsyncGenerator, Sequence
from runtime import state_register_mem
from context_engine import get_session_ids
from pub.types.message import MultiModalMessage
from runtime.session.state_keys import StateKey
from runtime.session.project_dir import read_project_dir_durable
from pub.func import build_agent_config, is_url
from context_engine.curator import reset_idle_for_seconds
from agent.middlewares.heartbeat_staleness.core import HeartbeatTimeoutError
from context_engine import get_history_by_turn_page as _get_history_by_turn_page
from langchain_core.messages import HumanMessage, BaseMessage, ToolMessage

from agent.state_port import InterruptMarkerWrite, read_messages, restore_interrupt_marker

from server.service.session.cleanup import purge_session
from server.service.stream.dispatch import (
    StreamTurn,
    _consume_tool_duration,
    _normalize_text,
    _pop_pending_args,
)
from server.service.interrupt.resumable import (
    BreakpointReason,
    BreakpointStaleError,
    breakpoint_is_valid,
    build_breakpoint,
    clear_breakpoint,
    read_breakpoint,
    set_breakpoint,
)


def _compress_outgoing_image(raw: bytes):
    """Run the image cascade, or return ``None`` when it cannot be compressed.

    Fail-open on purpose: an undecodable/oversized payload keeps the previous
    behaviour (the model/API still applies its own limits) instead of failing
    the user's turn.
    """
    if not MEDIA_PIPELINE.get("image_compress_enabled", True):
        return None
    try:
        return prepare_for_model(
            raw,
            max_dimension=int(MEDIA_PIPELINE["image_compress_max_dimension"]),
            max_tokens=int(MEDIA_PIPELINE["image_compress_max_tokens"]),
            token_ratio=float(MEDIA_PIPELINE["image_compress_token_ratio"]),
        )
    except ImageTooLargeError as exc:
        logger.warning("Outgoing image left uncompressed: {}", exc)
        return None
    except Exception as exc:  # noqa: BLE001 — not an image / PIL cannot decode it
        logger.debug("Outgoing image compression skipped: {}", exc)
        return None


def _prepare_base64_image(value: str) -> str:
    """Compress a base64/data-URI image and rebuild its data URI."""
    payload = value
    if value.startswith("data:"):
        _header, separator, payload = value.partition(",")
        if not separator:
            return value
    try:
        raw = base64.b64decode(payload, validate=False)
    except (ValueError, TypeError):
        return value
    prepared = _compress_outgoing_image(raw)
    if prepared is None:
        return value
    encoded = base64.b64encode(prepared.data).decode("utf-8")
    return f"data:{prepared.media_type};base64,{encoded}"


def _get_content_list(multi_modal_message: MultiModalMessage) -> list[str | dict[str, Any]]:
    user_text: str = multi_modal_message.text
    content_list: list[str | dict[str, Any]] = [{"type": "text", "text": user_text}]

    ##** Image handling logic **##
    if multi_modal_message.image_path_list:
        for image_path in multi_modal_message.image_path_list:
            if is_url(image_path):
                content_list.append({"type": "image_url", "image_url": {"url": image_path}})
            else:
                logger.warning(f"Image path is not a URL: {image_path}")

    if multi_modal_message.image_base64_list:
        for image_base64 in multi_modal_message.image_base64_list:
            # Check if it already has a data URI prefix
            if image_base64.startswith("data:image/"):
                image_url = _prepare_base64_image(image_base64)
            else:
                # No prefix, add one (compressing the decoded image first).
                image_url = _prepare_base64_image(f"data:image/png;base64,{image_base64}")

            content_list.append({"type": "image_url", "image_url": {"url": image_url}})

    if multi_modal_message.image_bytes_list:
        for image_bytes in multi_modal_message.image_bytes_list:
            prepared = _compress_outgoing_image(image_bytes)
            if prepared is not None:
                base64_str = base64.b64encode(prepared.data).decode("utf-8")
                image_url = f"data:{prepared.media_type};base64,{base64_str}"
            else:
                base64_str = base64.b64encode(image_bytes).decode("utf-8")
                image_url = f"data:image/png;base64,{base64_str}"
            content_list.append({"type": "image_url", "image_url": {"url": image_url}})
    ##** End image handling logic **##

    ##** Audio handling logic **##
    if multi_modal_message.audio_path_list:
        for audio_path in multi_modal_message.audio_path_list:
            if is_url(audio_path):
                content_list.append({"type": "audio_url", "audio_url": {"url": audio_path}})
            else:
                logger.warning(f"Image path is not a URL: {audio_path}")

    if multi_modal_message.audio_bytes_list:
        for audio_bytes in multi_modal_message.audio_bytes_list:
            content_list.append({"type": "audio_bytes", "audio_bytes": {"bytes": audio_bytes}})
    ##** End audio handling logic **##

    ##** Video handling logic **##
    if multi_modal_message.video_path_list:
        for video_path in multi_modal_message.video_path_list:
            if is_url(video_path):
                content_list.append({"type": "video_url", "video_url": {"url": video_path}})
            else:
                logger.warning(f"Image path is not a URL: {video_path}")

    if multi_modal_message.video_bytes_list:
        for video_bytes in multi_modal_message.video_bytes_list:
            content_list.append({"type": "video_bytes", "video_bytes": {"bytes": video_bytes}})
    ##** End video handling logic **##

    return content_list


"""Response generation logic — yields typed dict chunks

Each yielded item is a dict ``{"type": <str>, "content": <str>}`` where
``type`` is one of:
- ``"text"``       — conversational text fragment
- ``"tool_start"`` — a tool invocation begins (content = tool name)
- ``"tool_end"``   — a tool invocation completes (content = tool name)

Callers that only need the plain text (e.g. channel consumers) can
join ``chunk["content"]`` for every item.

``async_generate`` and ``resume_agent`` share the
``stream_mode=["messages", "updates"]`` dispatch loop via the
:class:`~server.service.stream.dispatch.StreamTurn` Template Method in
``server/service/stream_dispatch.py`` (which also owns the pending tool-args
stash and the per-chunk helpers, re-imported here to keep their import
paths stable). The two turn flavors below override only their genuinely
different hooks.
"""


async def _write_interrupt_marker(
    session_id: str, partial_text: str, reason: Literal["cancelled", "heartbeat_timeout"]
) -> InterruptMarkerWrite | None:
    """Persist the interrupted-turn marker on ``async_generate``'s cancellation
    paths (plan / G3-allowed touchpoint: ONE await per handler, placed
    BEFORE the terminal frame so the partial transcript is reconciled while
    ``ai_text`` still holds it).

    Returns what the checkpointer write did (the caller decides whether the
    turn is resumable), or ``None`` when the best-effort write failed.

    Best-effort by contract: a failing marker write must never mask the
    "Request cancelled" frame nor break generator teardown, so every
    internal failure is logged and swallowed (``write_interrupted_marker``
    already guards its own body; this outer net also covers the import).
    """
    try:
        from server.service.interrupt.marker import write_interrupted_marker

        return await write_interrupted_marker(
            session_id, build_agent_config(session_id), partial_text, reason
        )
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - best-effort hook on an exception path
        logger.warning(
            f"Interrupted-marker write failed (best-effort): session_id={session_id}, "
            f"reason={reason}, error={e}"
        )
        return None


async def _record_resumable_breakpoint(
    session_id: str,
    write: InterruptMarkerWrite | None,
    *,
    reason: BreakpointReason,
    turn_id: str,
    partial_text: str,
    has_visible_text: bool,
    has_reasoning: bool,
) -> None:
    """Record that this interrupted turn can be continued (pure text only).

    Only when the heal wrote a FRESH marker (``wrote_checkpointer``) and there
    were no dangling tool calls (``healed_calls == 0``): a tool-call
    interruption needs a rerun/skip decision that this MVP does not make. A turn
    with neither visible text nor reasoning has nothing to continue from.

    Best-effort: the register write cannot fail the cancel path.
    """
    try:
        if write is None or not write.wrote_checkpointer:
            return
        if write.healed_calls > 0:
            logger.info(
                "resumable breakpoint skipped (tool-call interruption): session_id={}, "
                "healed_calls={}",
                session_id,
                write.healed_calls,
            )
            return
        if not partial_text.strip() and not has_reasoning:
            return
        await asyncio.to_thread(
            set_breakpoint,
            session_id,
            build_breakpoint(
                marker_id=write.marker_id,
                partial_text=partial_text,
                reason=reason,
                turn_id=turn_id or "",
                turn_seq=write.turn_seq,
                is_reasoning_only=not has_visible_text and has_reasoning,
            ),
        )
        logger.info(
            "resumable breakpoint recorded: session_id={}, marker={!r}, reason={}, partial_len={}",
            session_id,
            write.marker_id,
            reason,
            len(partial_text),
        )
    except Exception as exc:  # noqa: BLE001 - best-effort on a cancellation path
        logger.warning(
            "resumable breakpoint write failed (best-effort): session_id={}, error={!r}",
            session_id,
            exc,
        )


# Phase 2 text continuation: injected verbatim (hermes-agent proven prompt)
# after a max_tokens truncation with no tool calls; the checkpointer reloads
# the truncated AIMessage so the model resumes mid-answer.
_CONTINUATION_PROMPT = (
    "[System: Your previous response was truncated by the output "
    "length limit. Continue exactly where you left off. Do not "
    "restart or repeat prior text. Finish the answer directly.]"
)
_MAX_CONTINUATION_RETRIES = WS_STREAM["max_continuation_retries"]
# Reasoning-only continuation: when a thinking model spent the whole
# output budget on reasoning with NO visible text, "continue where you left
# off" makes it re-think and exhaust the budget again. The dedicated prompt
# forces the final answer directly; capped so a persistently thinking model
# cannot spin the loop.
_REASONING_ONLY_PROMPT = (
    "[System: Your previous response was truncated by the output "
    "length limit. Only reasoning/thinking was produced with no "
    "visible answer. Produce the answer now — do not re-reason "
    "or restart the thinking process. Output the final answer directly.]"
)
_MAX_REASONING_ONLY_RETRIES = WS_STREAM["max_reasoning_only_retries"]


# ---------------------------------------------------------------------------
# Continuation policy chain (2026-11-09 audit M16)
#
# The truncation decision used to be one if-chain inside the turn. Each rule is
# now a policy over an immutable context; the first non-None decision wins.
# Adding a finish_reason or a truncation sub-case is a new policy, not another
# branch in the turn.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ContinuationContext:
    finish_reason: str | None
    has_tool_calls: bool
    has_reasoning: bool
    has_visible_text: bool
    reasoning_only_retries: int
    continuation_retries: int


@dataclass(frozen=True)
class _ContinuationDecision:
    should_continue: bool
    reasoning_only: bool = False
    content_filter_blocked: bool = False


class _ContinuationPolicy:
    def decide(self, context: _ContinuationContext) -> _ContinuationDecision | None:
        raise NotImplementedError


class _ContentFilterPolicy(_ContinuationPolicy):
    def decide(self, context: _ContinuationContext) -> _ContinuationDecision | None:
        if context.finish_reason == "content_filter":
            return _ContinuationDecision(False, content_filter_blocked=True)
        return None


class _LengthCapPolicy(_ContinuationPolicy):
    def decide(self, context: _ContinuationContext) -> _ContinuationDecision | None:
        if context.finish_reason not in ("length", "max_tokens"):
            return _ContinuationDecision(False)
        return None


class _ToolCallTruncationPolicy(_ContinuationPolicy):
    def decide(self, context: _ContinuationContext) -> _ContinuationDecision | None:
        if context.has_tool_calls:
            # MaxTokensBoost owns tool-call truncation; a text continuation
            # would interleave with its retry.
            return _ContinuationDecision(False)
        return None


class _ReasoningOnlyPolicy(_ContinuationPolicy):
    def decide(self, context: _ContinuationContext) -> _ContinuationDecision | None:
        if context.has_visible_text or not context.has_reasoning:
            return None
        if context.reasoning_only_retries >= _MAX_REASONING_ONLY_RETRIES:
            return _ContinuationDecision(False)
        return _ContinuationDecision(True, reasoning_only=True)


class _TextContinuationPolicy(_ContinuationPolicy):
    def decide(self, context: _ContinuationContext) -> _ContinuationDecision:
        if context.continuation_retries >= _MAX_CONTINUATION_RETRIES:
            return _ContinuationDecision(False)
        return _ContinuationDecision(True, reasoning_only=False)


class _ContinuationChain:
    def __init__(self, policies: tuple[_ContinuationPolicy, ...]) -> None:
        self._policies = policies

    def decide(self, context: _ContinuationContext) -> _ContinuationDecision:
        for policy in self._policies:
            decision = policy.decide(context)
            if decision is not None:
                return decision
        return _ContinuationDecision(False)


_CONTINUATION_CHAIN = _ContinuationChain(
    (
        _ContentFilterPolicy(),
        _LengthCapPolicy(),
        _ToolCallTruncationPolicy(),
        _ReasoningOnlyPolicy(),
        _TextContinuationPolicy(),
    )
)


class _TurnLogMixin:
    """Shared turn-end logging (2026-11-09 audit L6).

    The two turn classes used to carry four nearly identical methods each; the
    label and the optional fields differ, the structure does not. Subclasses set
    the label and the per-event field flags.
    """

    #: Provided by StreamTurn; declared for type checkers.
    session_id: str
    ai_text: str

    _log_label = "Agent execution"
    _log_timeout_label = "Agent heartbeat timeout"
    _log_completed_output_length = True
    _log_cancelled_duration = True
    _log_timeout_duration = True
    _log_failed_duration = True

    def _log_completed(self, elapsed: float) -> None:
        suffix = f", duration={elapsed:.2f}s"
        if self._log_completed_output_length:
            suffix += f", output_length={len(self.ai_text)}"
        logger.debug(f"{self._log_label} completed: session_id={self.session_id}{suffix}")

    def _log_cancelled(self, elapsed: float) -> None:
        suffix = f", duration={elapsed:.2f}s" if self._log_cancelled_duration else ""
        logger.debug(f"{self._log_label} cancelled: session_id={self.session_id}{suffix}")

    def _log_timeout(self, elapsed: float, exc: HeartbeatTimeoutError) -> None:
        suffix = f", duration={elapsed:.2f}s" if self._log_timeout_duration else ""
        logger.warning(
            f"{self._log_timeout_label}: session_id={self.session_id}{suffix}, error={exc}"
        )

    def _log_failed(self, elapsed: float, exc: Exception) -> None:
        suffix = f", duration={elapsed:.2f}s" if self._log_failed_duration else ""
        logger.opt(exception=exc).error(
            "{} failed: session_id={}{}", self._log_label, self.session_id, suffix
        )


class _TextContinuationMixin:
    """Max-tokens text continuation shared by generate and HITL-resume turns.

    Both turn kinds can end a model call with ``finish_reason=length`` and no
    tool calls (a long plan / answer that exhausts the output budget). The
    outer ``StreamTurn.run`` loop needs the same decision + state reset on
    BOTH, otherwise a resumed turn silently drops the truncated output and
    the agent never executes the work it just planned.
    """

    #: Provided by StreamTurn (declared for type checkers).
    session_id: str

    def _init_continuation_state(self) -> None:
        self._continuation_retries = 0
        self._is_continuation = False
        self._reasoning_only_retries = 0
        self._is_reasoning_only = False

    def _should_text_continue(self) -> tuple[bool, bool]:
        decision = _CONTINUATION_CHAIN.decide(
            _ContinuationContext(
                finish_reason=self.meta_finish_reason,
                has_tool_calls=self._has_tool_calls,
                has_reasoning=self._has_reasoning,
                has_visible_text=self._has_visible_text,
                reasoning_only_retries=self._reasoning_only_retries,
                continuation_retries=self._continuation_retries,
            )
        )
        if decision.content_filter_blocked:
            state_register_mem.set_state(self.session_id, StateKey.LLM_CONTENT_FILTER_BLOCKED, True)
        return decision.should_continue, decision.reasoning_only

    def _prepare_continuation(self, is_reasoning_only: bool = False) -> None:
        self._is_continuation = True
        self._is_reasoning_only = is_reasoning_only
        if is_reasoning_only:
            self._reasoning_only_retries += 1
        else:
            self._continuation_retries += 1
        self.meta_finish_reason = None
        self._has_tool_calls = False
        self._has_reasoning = False
        self._has_visible_text = False

    def _continuation_prompt(self) -> str:
        return _REASONING_ONLY_PROMPT if self._is_reasoning_only else _CONTINUATION_PROMPT

    def _continuation_input(self) -> dict[str, Any]:
        """Graph input that resumes a truncated answer through the checkpointer."""
        return {
            "session_id": self.session_id,
            "messages": [
                HumanMessage(
                    content=self._continuation_prompt(),
                    metadata={"internal": True, "provenance": "continuation"},
                )
            ],
        }


class _GenerateTurn(_TextContinuationMixin, _TurnLogMixin, StreamTurn):
    """A normal user turn (stream or non-stream) through the context-assembled agent.

    Any NEW turn invalidates a pending resumable breakpoint: the transcript grows
    past the interrupted answer, so continuing would interleave two turns.
    ``_ContinueTurn`` turns this off — they consume the breakpoint themselves.
    """

    #: Whether constructing this turn clears the session's resumable breakpoint.
    _clears_resumable_breakpoint: bool = True

    def __init__(
        self,
        session_id: str,
        multi_modal_message: MultiModalMessage | None = None,
        is_stream: bool = True,
        origin: dict | None = None,
        *,
        messages: Sequence[MultiModalMessage] | None = None,
    ) -> None:
        super().__init__(session_id)
        if messages is not None:
            self.messages: list[MultiModalMessage] = list(messages)
        elif multi_modal_message is not None:
            self.messages = [multi_modal_message]
        else:
            raise ValueError("_GenerateTurn requires multi_modal_message or messages")
        self.is_stream = is_stream
        self.origin = origin
        # Agent reference held across the turn so a Phase 2 text continuation
        # can re-stream through the SAME checkpointer-backed graph (the new
        # HumanMessage appends to the truncated AIMessage in state).
        self._agent: Any = None
        self._init_continuation_state()

    async def _prepare(self) -> None:
        # reset curator reset_idle_for_seconds
        reset_idle_for_seconds()
        if self._clears_resumable_breakpoint:
            # A new turn invalidates the previous interrupted answer. The
            # register is blocking sqlite3, so it runs off the loop; a
            # continuation turn keeps the breakpoint for _ContinueTurn.
            await asyncio.to_thread(clear_breakpoint, self.session_id)
        self._agent = await built_agent(force_rebuild=True)
        # Lease the graph for the whole turn: a concurrent rebuild must not close
        # the checkpointer connection this turn is writing checkpoints through.
        agent_core.hold_agent(self._agent)

    def _log_started(self) -> None:
        total_len = sum(len(m.text) if m.text else 0 for m in self.messages)
        logger.info(
            f"Agent execution started: session_id={self.session_id}, is_stream={self.is_stream}, "
            f"message_count={len(self.messages)}, input_text_length={total_len}"
        )

    async def _create_source(self) -> tuple[Literal["stream", "invoke"], Any]:
        if self._is_continuation:
            # Phase 2: the checkpointer reloads the truncated AIMessage, so a
            # bare continuation HumanMessage makes the model resume mid-answer.
            # Reasoning-only truncation gets the dedicated answer-now prompt:
            # "continue where you left off" would just re-trigger the thinking.
            input_dict = self._continuation_input()
        else:
            # ONE graph turn fed with the whole FIFO batch: each queued input
            # becomes its own HumanMessage so the model sees them as distinct
            # user messages in order, and produces ONE combined reply.
            input_messages = [
                HumanMessage(content=_get_content_list(m), metadata=self.origin)
                for m in self.messages
            ]
            # A newly created side chat forks the parent's model history: the
            # child sees the SAME checkpoint messages (including browser/tool
            # results), all marked model-only. MessagePersistence filters the
            # marker, so the side chat's visible history stays empty. Older
            # side chats fall back to the bounded text snapshot.
            inherited: list[Any] = []
            try:
                from server.service.side_chat_service import (
                    get_checkpoint_fork_for_turn,
                    get_context_for_turn,
                )

                forked = await get_checkpoint_fork_for_turn(self.session_id)
                if forked:
                    inherited = forked
                else:
                    context_text = await asyncio.to_thread(get_context_for_turn, self.session_id)
                    if context_text:
                        inherited = [
                            HumanMessage(
                                content=context_text,
                                additional_kwargs={"side_chat_context": True},
                                metadata={
                                    "internal": True,
                                    "provenance": "side_chat_context",
                                },
                            )
                        ]
            except Exception:  # noqa: BLE001 - inheritance is fail-open
                inherited = []
            if inherited:
                input_messages = [*inherited, *input_messages]
            input_dict = {
                "session_id": self.session_id,
                "messages": input_messages,
            }
        if self.is_stream:
            return "stream", self._agent.astream(
                input=input_dict,
                config=build_agent_config(self.session_id),
                stream_mode=["messages", "updates"],
            )
        return (
            "invoke",
            self._agent.ainvoke(input=input_dict, config=build_agent_config(self.session_id)),
        )

    def _note_tool_start(self, tool_name: str) -> None:
        self.ai_text += f"\n\n**Calling tool {tool_name}...**"

    def _invoke_frames(self, result: dict[str, Any]) -> list[dict]:
        res: str = result["messages"][-1].content
        self.ai_text += res
        # Non-stream: read model + token metadata from the final message.
        try:
            last_msg = result["messages"][-1]
            _resp_meta = getattr(last_msg, "response_metadata", None) or {}
            _model_name = _resp_meta.get("model_name") or _resp_meta.get("model")
            if _model_name:
                self.meta_model_name = _model_name
            _usage = getattr(last_msg, "usage_metadata", None)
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
            self._has_tool_calls = bool(getattr(last_msg, "tool_calls", None))
            self._has_visible_text = bool(res)
            ai_kwargs: dict[str, Any] = getattr(last_msg, "additional_kwargs", None) or {}
            self._has_reasoning = bool(ai_kwargs.get("reasoning_content"))
        except (KeyError, TypeError, AttributeError):  # noqa: S110
            pass
        return [{"type": "text", "content": res}]

    def _final_frames(self) -> list[dict]:
        # Normal completion: surface the rolling model metadata as a final
        # "meta" chunk. Only yielded on the normal path — never on the
        # exception paths below.
        return [
            {
                "type": "meta",
                "content": "",
                "model_name": self.meta_model_name or "",
                "input_tokens": self.meta_input_tokens or 0,
                "output_tokens": self.meta_output_tokens or 0,
                "reasoning_tokens": self.meta_reasoning_tokens or 0,
                "finish_reason": self.meta_finish_reason or "",
            }
        ]

    async def _on_cancelled(self) -> None:
        write = await _write_interrupt_marker(self.session_id, self.ai_text, "cancelled")
        await _record_resumable_breakpoint(
            self.session_id,
            write,
            reason="cancelled",
            turn_id=self.turn_id,
            partial_text=self.ai_text,
            has_visible_text=self._has_visible_text,
            has_reasoning=self._has_reasoning,
        )

    async def _on_heartbeat_timeout(self, exc: HeartbeatTimeoutError) -> None:
        write = await _write_interrupt_marker(self.session_id, self.ai_text, "heartbeat_timeout")
        await _record_resumable_breakpoint(
            self.session_id,
            write,
            reason="heartbeat_timeout",
            turn_id=self.turn_id,
            partial_text=self.ai_text,
            has_visible_text=self._has_visible_text,
            has_reasoning=self._has_reasoning,
        )

    async def _cleanup(self, kind: Literal["stream", "invoke"] | None, source: Any) -> None:
        # Gracefully close the async generator to avoid GeneratorExit/RuntimeError
        if kind == "stream" and source is not None:
            try:
                await source.aclose()
            except Exception:  # noqa: S110
                pass  # GeneratorExit is expected and harmless
        if self._agent is not None:
            # The turn is over: a graph a rebuild already replaced is closed here
            # (its checkpointer connection + worker thread + fd), the cached one
            # stays open for the next turn.
            agent_core.release_agent(self._agent)
        self._agent = None
        # There is no pool to "release" here: the stale keep-alive connection
        # (which dies mid-request as openai.APITimeoutError) is handled by
        # rebuilding the graph with a FRESH main_llm -> httpx client at the START
        # of each turn (see the built_agent(force_rebuild=True) call in
        # _GenerateTurn._prepare). Closing the embedded AsyncOpenAI here would
        # permanently kill it ("Cannot send a request, as the client has been
        # closed"), so we never close it mid-lifecycle.
        await super()._cleanup(kind, source)


class _ContinueTurn(_GenerateTurn):
    """Continue a PURE-TEXT interrupted answer (Stop / heartbeat timeout).

    Reuses the max-tokens continuation path: the interrupt marker at the tail of
    the checkpoint is rewritten to the clean partial answer
    (``restore_interrupt_marker`` — same id, so the reducer upserts in place) and
    the base class's continuation branch injects ``_CONTINUATION_PROMPT``. The
    model therefore resumes mid-sentence, exactly like a truncated generation.

    The breakpoint is CONSUMED here (cleared before the first token): one
    interruption is continuable once, so a failure cannot replay the same
    partial answer. A continuation that is itself interrupted writes a NEW
    breakpoint through the inherited cancel hooks (with the next marker id).
    """

    _clears_resumable_breakpoint = False

    def __init__(self, session_id: str) -> None:
        # No user message: the continuation's input is the injected prompt.
        super().__init__(session_id, messages=[])
        self._is_continuation = True
        self._breakpoint: dict[str, Any] | None = None
        self._stale_reason: str | None = None

    async def _prepare(self) -> None:
        breakpoint = await asyncio.to_thread(read_breakpoint, self.session_id)
        if breakpoint is None:
            # The WS handler validates before dispatching; this is the race case.
            self._stale_reason = "no breakpoint"
            logger.info("continue turn: no breakpoint for session {}", self.session_id)
            return
        await super()._prepare()
        messages = await read_messages(self.session_id, self._agent)
        if not breakpoint_is_valid(messages, breakpoint):
            self._stale_reason = "transcript moved on"
            await asyncio.to_thread(clear_breakpoint, self.session_id)
            return
        # One shot: consume the breakpoint BEFORE the first token. A cancelled
        # continuation records its own (the next marker id).
        await asyncio.to_thread(clear_breakpoint, self.session_id)
        marker_id = str(breakpoint.get("marker_id") or "")
        partial_text = str(breakpoint.get("partial_text") or "")
        restored = await restore_interrupt_marker(
            self.session_id,
            build_agent_config(self.session_id),
            marker_id,
            partial_text,
            self._agent,
        )
        if not restored:
            self._stale_reason = "marker missing"
            return
        self._breakpoint = breakpoint
        self._is_reasoning_only = breakpoint.get("is_reasoning_only") is True
        logger.info(
            "continue turn: resuming session {} from marker {!r} (partial_len={})",
            self.session_id,
            marker_id,
            len(partial_text),
        )

    async def _create_source(self) -> tuple[Literal["stream", "invoke"], Any]:
        if self._stale_reason:
            raise BreakpointStaleError(
                "The interrupted answer can no longer be continued; send a new message instead."
            )
        return await super()._create_source()

    def _log_started(self) -> None:
        logger.info(f"Agent continuation started: session_id={self.session_id}")


class _ResumeTurn(_TextContinuationMixin, _TurnLogMixin, StreamTurn):
    """A HITL resume turn: continues the agent after a human decision."""

    _log_label = "Agent resume"
    _log_timeout_label = "Agent resume heartbeat timeout"
    _log_completed_output_length = False
    _log_cancelled_duration = False
    _log_timeout_duration = False
    _log_failed_duration = False

    def __init__(
        self,
        session_id: str,
        decision: str,
        message: str = "",
        edited_args: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(session_id)
        self.decision = decision
        self.message = message
        self.edited_args = edited_args
        self._agent: Any = None
        self._config: Any = None
        self._resume_value: dict[str, Any] = {}
        self._init_continuation_state()

    def _log_started(self) -> None:
        logger.info(f"Agent resume started: session_id={self.session_id}, decision={self.decision}")

    async def _prepare(self) -> None:
        # A HITL resume continues the same graph state but is a fresh turn from
        # the user's point of view: the interrupted answer is no longer the tail
        # the user could continue from (blocking register write, off the loop).
        await asyncio.to_thread(clear_breakpoint, self.session_id)
        self._agent = await built_agent(force_rebuild=True)
        agent_core.hold_agent(self._agent)  # released in _cleanup
        self._config = build_agent_config(self.session_id)

        # Inject session_id into the resume value. On a normal turn it arrives via the
        # graph input dict (see _GenerateTurn._create_source), but Command(resume=...) merges only the
        # resume value into state — without session_id here, MultimodalProcessor's
        # _before_agent_impl would raise "Not pass session_id" on resume.
        self._resume_value = {
            "session_id": self.session_id,
            "decisions": [{"type": self.decision, "message": self.message}],
        }
        if self.decision == "edit" and self.edited_args is not None:
            self._resume_value["decisions"][0]["edited_action"] = {"args": self.edited_args}

    async def _create_source(self) -> tuple[Literal["stream", "invoke"], Any]:
        if self._is_continuation:
            # A resumed model call can itself hit the output limit (e.g. a long
            # plan with no tool calls). Resume the truncated answer through the
            # checkpointer with the standard continuation prompt instead of
            # re-injecting the HITL decision, which was already consumed.
            return (
                "stream",
                self._agent.astream(
                    input=self._continuation_input(),
                    config=self._config,
                    stream_mode=["messages", "updates"],
                ),
            )
        return (
            "stream",
            self._agent.astream(
                Command(resume=self._resume_value),
                config=self._config,
                stream_mode=["messages", "updates"],
            ),
        )

    def _extra_messages_frames(
        self, msg_chunk: BaseMessage, metadata: dict[str, Any]
    ) -> list[dict]:
        # HITL denial path: a rejected tool call never reaches the "tools"
        # node — the HumanInTheLoop middleware's after_model hook replaces it
        # with an artificial error ToolMessage inside its own middleware node
        # ("HumanInTheLoop.after_model"), so the updates-mode "tools" branch
        # above never sees it and the client got zero feedback for the
        # rejection. Emit the tool_result frame here, scoped to middleware
        # after_model nodes; normal tools-node results keep their existing
        # updates-mode path (the node filter below still skips them in
        # messages mode).
        _chunk_node = metadata.get("langgraph_node", None)
        if not (
            isinstance(msg_chunk, ToolMessage)
            and isinstance(_chunk_node, str)
            and _chunk_node.endswith(".after_model")
        ):
            return []
        _hitl_args = _pop_pending_args(self.session_id, msg_chunk.tool_call_id)
        # The interrupted tool never executed: the gap between its tool_start
        # and this denial is approval time, which the duration contract
        # deliberately excludes. The stale start entry is released here so it
        # cannot linger for the life of the process.
        _consume_tool_duration(self.session_id, msg_chunk.tool_call_id)
        # Same invariant as the tools-node ToolMessage path: this denial closes
        # the tool-call model segment. Without clearing it, a later text-only
        # truncation in the same resume turn would be mistaken for tool-call
        # truncation and skip text continuation.
        self._has_tool_calls = False
        return [
            {
                "type": "tool_result",
                "content": _normalize_text(msg_chunk.content),
                "tool_id": msg_chunk.tool_call_id,
                "tool_name": getattr(msg_chunk, "name", "")
                or state_register_mem.get_state(self.session_id, StateKey.CURRENT_TOOL_NAME, ""),
                # _pending_args was cleared by the generate turn's finally
                # block before the resume started; sending {} would wipe the
                # args already shown on the client card, so emit null instead
                # (client keeps its existing args when meta.args is falsy).
                "args": _hitl_args or None,
                "error": bool(getattr(msg_chunk, "status", None) == "error"),
            }
        ]

    async def _cleanup(self, kind: Literal["stream", "invoke"] | None, source: Any) -> None:
        # No pool-close here: closing the embedded AsyncOpenAI permanently kills
        # it ("Cannot send a request, as the client has been closed"). The stale
        # keep-alive connection problem is prevented by rebuilding the graph with
        # a fresh main_llm -> httpx client at the start of each turn via
        # built_agent(force_rebuild=True).
        await super()._cleanup(kind, source)


async def async_generate(
    session_id: str,
    multi_modal_message: MultiModalMessage,
    is_stream: bool = True,
    origin: dict | None = None,
) -> AsyncGenerator[dict[str, str]]:
    engine = _GenerateTurn(session_id, multi_modal_message, is_stream, origin)
    async for frame in engine.run():
        yield frame


async def async_generate_multi(
    session_id: str,
    messages: Sequence[MultiModalMessage],
    is_stream: bool = True,
    origin: dict | None = None,
) -> AsyncGenerator[dict[str, str]]:
    """Drive ONE agent turn fed with a FIFO batch of user messages.

    The whole batch becomes a single graph input whose ``messages`` list holds
    one ``HumanMessage`` per input, in order, so a finished turn can drain all
    of a session's queued inputs into one combined reply. An empty batch is a
    no-op (no graph call).
    """
    if not messages:
        return
    engine = _GenerateTurn(session_id, is_stream=is_stream, origin=origin, messages=messages)
    async for frame in engine.run():
        yield frame


async def continue_generation(session_id: str) -> AsyncGenerator[dict[str, str]]:
    """Continue the session's interrupted pure-text answer from its breakpoint.

    Yields the same chunk format as :func:`async_generate`. A missing or stale
    breakpoint raises :class:`~server.service.interrupt.resumable.BreakpointStaleError`
    on the first iteration, which the stream driver reports as an ``error``
    frame — the client then hides the continue button and refreshes history.
    """
    engine = _ContinueTurn(session_id)
    async for frame in engine.run():
        yield frame


async def resume_agent(
    session_id: str,
    decision: str,
    message: str = "",
    edited_args: dict[str, Any] | None = None,
) -> AsyncGenerator[dict[str, str]]:
    """Resume the agent after a HITL interrupt.

    Args:
        session_id:  Active session ID.
        decision:    HITL decision passed through to LangGraph, e.g. ``"approve"``,
                     ``"approve_dir"``, ``"yolo"``, ``"edit"``, or ``"reject"``.
                     Must match the pending interrupt's ``allowed_decisions``.
        message:     Optional user message accompanying the decision.
        edited_args: When ``decision == "edit"``, the new tool arguments.

    Yields:
        Same chunk format as :func:`async_generate`.
    """
    engine = _ResumeTurn(session_id, decision, message, edited_args)
    async for frame in engine.run():
        yield frame


"""End HITL resume"""

"""End response generation logic"""

"""HITL interrupt detection — checks agent state for pending interrupts.

When the humanInTheLoop middleware calls ``interrupt()``, the agent stream
ends and the interrupt payload is stored in the graph state's ``tasks``.
This function inspects the state and returns the interrupt request so
the WebSocket layer can forward it to the client for human approval.
"""


async def get_pending_interrupt(session_id: str) -> dict[str, Any] | None:
    """Return the pending HITL interrupt payload for a session, or ``None``.

    The returned dict has the shape::

        {
            "tool_name": str,
            "tool_args": dict,
            "description": str,
            "allowed_decisions": list[str],
        }
    """
    try:
        from agent.state_port import read_interrupt

        return await read_interrupt(session_id)
    except Exception as e:
        # A real failure here hides the approval dialog for a turn that is
        # actually parked: log it loud enough to be found from the log alone.
        logger.warning(
            f"get_pending_interrupt failed for session_id={session_id}: {e}", exc_info=True
        )
        return None


"""End HITL interrupt detection"""

"""History retrieval logic"""


def get_history_by_turn_page(
    session_id: str, min_turn_num: int, turn_page_size: int, turn_page_num: int
) -> list[dict[str, Any]]:
    return _get_history_by_turn_page(session_id, min_turn_num, turn_page_size, turn_page_num)


"""End history retrieval logic"""

"""Session list retrieval logic"""


def get_session_list() -> list[dict[str, Any]]:
    """Enumerate all distinct sessions, newest activity first.

    Side chats are ordinary sessions here: closing their right-sidebar panel
    keeps them, so the list is how the user finds and reopens one. Deleting the
    parent still cascades the child purge.

    Each row also carries ``projectDir`` — the session's bound project root, or
    an empty string when unbound — so the client can group the flat list by
    project. The durable read is mem-backed after boot priming; a broken mirror
    must never hide the whole session list.
    """
    sessions = get_session_ids()
    for session in sessions:
        try:
            directory = read_project_dir_durable(session.get("session_id"))
        except Exception:  # noqa: BLE001 - list must survive a single bad binding
            logger.debug(
                "project_dir lookup failed for {}", session.get("session_id"), exc_info=True
            )
            directory = None
        session["projectDir"] = str(directory) if directory is not None else ""
    return sessions


"""End session list retrieval logic"""

"""Clear session history logic"""


async def clear_session(session_id: str):
    logger.debug(f"Clearing session history: session_id={session_id}")
    # A cleared session loses its browser pages too: the page registry is keyed
    # by session and nothing else would close them (the LRU only caps the total
    # count). Best-effort — a dead browser must not block the clear.
    try:
        from server.service.browser_manager import get_browser_manager

        await get_browser_manager().close_session(session_id)
    except Exception:  # noqa: BLE001 - cleanup must never fail the clear
        logger.debug("Browser page cleanup skipped for {}", session_id)
    await purge_session(session_id=session_id)
    logger.debug(f"Session history cleared: session_id={session_id}")


"""End clear session history logic"""
