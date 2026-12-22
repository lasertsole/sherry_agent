"""LLMRetryMiddleware — generic error retry loop around each model call.

Relationship to the existing pipeline:
- Wraps the Summarization middleware's T4/T5 overflow-recovery loop from the
  outside; Summarization keeps owning payload_too_large / context_overflow
  (``should_compress`` errors re-raise immediately into it).
- Handles the remaining classes: timeout, rate_limit, overloaded,
  server_error, invalid_response, unknown (bounded backoff retries) and
  delegates deterministic failures (auth_permanent, billing, ssl, model
  not found, policy blocks) to the fallback chain when one is configured.
- A silent mid-stream network cut (the stream layer's
  ``llm_partial_stream_stub`` flag) converts into a classified retry
  on the next call: the cut response is regenerated with a fresh attempt —
  never boosted with larger max_tokens.
- content_policy_blocked never retries: the stream layer flags it via the
  ``llm_content_filter_blocked`` state key and this middleware consumes it
  after each handler call, switching to a fallback model or raising
  :class:`ContentFilterError`.
- The stale-streak circuit breaker counts timeout-classified failures across
  turns (session-scoped ``llm_stale_streak``) and aborts the turn once the
  provider looks persistently unresponsive.

The async ``awrap_model_call`` is the production path (the main agent runs
via astream/ainvoke); the sync twin exists for parity with the other
middlewares. When no fallback chain is configured (the default) the
middleware is a plain bounded retry loop.
"""

# allow: SIZE_OK — the bulk is the sync/async retry-loop pair that the
# AgentMiddleware contract requires as two near-identical state machines
# (the established pattern: see MaxTokensBoostMiddleware). The stream-flag
# seams belong beside the loops that consume them; extracting
# them would scatter one cohesive unit across modules.

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage
from loguru import logger

from config.features import LLM_RETRY, MEDIA_PIPELINE
from agent.middlewares.llm_capability_cache import get_capability, set_capability
from agent.middlewares.media_pipeline.degradation import detect_media_blindness
from agent.middlewares.media_pipeline.media_handlers import MEDIA_TYPE_BY_ITEM, MediaType
from pub.func.message.llm_error_classifier import FailoverReason, classify_api_error
from pub.func.retry_policy import compute_retry_delay
from pub.types.llm import FallbackCandidate
from runtime import StateKey, state_register_mem

from .retry_events import publish_model_retry

_STALE_STREAK_KEY = StateKey.LLM_STALE_STREAK
_FALLBACK_INDEX_KEY = StateKey.LLM_FALLBACK_INDEX
_FALLBACK_SWITCHES_KEY = StateKey.LLM_FALLBACK_SWITCHES
_TURN_CALLS_KEY = StateKey.LLM_TURN_PHYSICAL_CALLS
_CONTENT_FILTER_KEY = StateKey.LLM_CONTENT_FILTER_BLOCKED
# Mid-stream safety-cut flag set by the stream layer (same contract as
# ``_CONTENT_FILTER_KEY``, which covers the explicit finish_reason path).
_FILTER_TERMINATED_KEY = StateKey.LLM_CONTENT_FILTER_TERMINATED
# Partial-stream stub flag set by the stream layer — the PREVIOUS response was
# cut mid-output by a network failure; the next model call must be retried (a
# fresh attempt), never boosted with larger max_tokens.
_PARTIAL_STUB_KEY = StateKey.LLM_PARTIAL_STREAM_STUB
_PARTIAL_CAUSE_KEY = StateKey.LLM_PARTIAL_STREAM_CAUSE
_STREAM_FLAG = StateKey.IS_STREAM_TURN
_STALE_GIVEUP_MESSAGE = "Provider unresponsive — aborting to avoid indefinite stall."
_CONTENT_FILTER_MESSAGE = "Model declined to respond (safety refusal)."


class ContentFilterError(Exception):
    """The model (or the stream layer) flagged the response as safety-filtered."""


class CallBudgetExceededError(RuntimeError):
    """The per-turn physical LLM call cap was reached.

    Raised BEFORE a model call when the cumulative counter (retries, empty
    re-calls, boost/recovery re-calls and stub recalls included) would exceed
    ``LLM_RETRY["max_physical_calls_per_turn"]``. Deliberately not retryable:
    running the same nested budget again is exactly the amplification the cap
    exists to stop.
    """


@dataclass
class LLMRetryConfig:
    max_retries: int = LLM_RETRY["max_retries"]
    base_delay: float = LLM_RETRY["base_delay"]
    backoff_factor: float = LLM_RETRY["backoff_factor"]
    max_delay: float = LLM_RETRY["max_delay"]
    jitter_mode: str = LLM_RETRY["jitter_mode"]
    jitter: float = LLM_RETRY["jitter"]
    respect_retry_after: bool = LLM_RETRY["respect_retry_after"]
    retry_after_cap_s: float = LLM_RETRY["retry_after_cap_s"]
    empty_completion_retries: int = LLM_RETRY["empty_completion_retries"]
    emit_retry_events: bool = LLM_RETRY["emit_retry_events"]
    max_fallback_switches: int = LLM_RETRY["max_fallback_switches"]
    max_physical_calls_per_turn: int = LLM_RETRY["max_physical_calls_per_turn"]
    stale_giveup_scope: str = LLM_RETRY["stale_giveup_scope"]
    stale_giveup_threshold: int = LLM_RETRY["stale_giveup_threshold"]


# ``FallbackCandidate`` lives in ``pub/types/llm.py`` (shared with models) and is
# re-exported here (and by ``agent.middlewares``) for backwards compatibility.
__all__ = [
    "CallBudgetExceededError",
    "ContentFilterError",
    "FallbackCandidate",
    "LLMRetryConfig",
    "LLMRetryMiddleware",
]


class LLMRetryMiddleware(AgentMiddleware):
    """Bounded retry / fallback loop composed around every model call."""

    def __init__(
        self,
        config: LLMRetryConfig | None = None,
        fallback_chain: list[FallbackCandidate] | None = None,
    ):
        self.config = config or LLMRetryConfig()
        self.fallback_chain = fallback_chain or []

    # ---- hooks ----------------------------------------------------------

    def before_agent(self, state: Any, runtime: Any = None) -> None:
        """Reset the per-turn retry counters at the start of a main-agent turn.

        The retry budget itself is local to each model call; the two session
        counters this clears are the fallback-switch cap and (in ``turn``
        scope) the consecutive-timeout streak, so a tripped breaker cannot
        wedge every later turn of the session.
        """
        session_id = self._session_id_from_state(state)
        if session_id is None:
            return None
        state_register_mem.set_state(session_id, _FALLBACK_SWITCHES_KEY, 0)
        state_register_mem.set_state(session_id, _TURN_CALLS_KEY, 0)
        if self.config.stale_giveup_scope == "turn":
            self._reset_stale_streak(session_id)
        return None

    async def abefore_agent(self, state: Any, runtime: Any = None) -> None:
        """Async twin of :meth:`before_agent` (the server runs async turns)."""
        self.before_agent(state, runtime)
        return None

    def _charge_physical_call(self, session_id: str) -> None:
        """Count one physical model call; raise once the turn's cap is spent.

        The counter lives in the session state register, so every layer that
        re-enters this middleware (retry loops, empty-completion re-calls,
        boost/overflow recovery, stub recall) shares ONE per-turn budget.
        """
        limit = int(self.config.max_physical_calls_per_turn)
        if limit <= 0:
            return
        used = int(state_register_mem.get_state(session_id, _TURN_CALLS_KEY, 0) or 0) + 1
        if used > limit:
            raise CallBudgetExceededError(
                f"LLM call budget exhausted for this turn ({limit} physical calls); "
                "aborting to stop retry amplification"
            )
        state_register_mem.set_state(session_id, _TURN_CALLS_KEY, used)

    def wrap_model_call(self, request: ModelRequest, handler: Callable) -> Any:
        session_id = self._get_session_id(request)
        if session_id is None:
            return handler(request)
        request = self._apply_sticky_fallback(request, session_id)
        retry_count = 0
        empty_retries = 0
        last_reason = ""
        while True:
            self._raise_if_provider_stale(session_id)
            self._charge_physical_call(session_id)
            try:
                result = handler(request)
            except Exception as exc:
                classified = classify_api_error(exc)
                if classified.should_compress:
                    raise  # Summarization's T4/T5 recovery loop owns overflow errors
                if classified.reason == FailoverReason.multimodal_not_supported:
                    rebound = self._try_multimodal_fallback(request, session_id)
                    if rebound is None:
                        raise
                    request = rebound
                    retry_count = 0
                    empty_retries = 0
                    last_reason = ""
                    continue
                rebound = self._handle_content_filter_flag(request, session_id, cause=exc)
                if rebound is not None:
                    request = rebound
                    retry_count = 0
                    empty_retries = 0
                    last_reason = ""
                    continue
                if not classified.retryable:
                    rebound = None
                    if classified.should_fallback:
                        rebound = self._try_fallback(request, session_id)
                    if rebound is not None:
                        request = rebound
                        retry_count = 0
                        empty_retries = 0
                        last_reason = ""
                        continue
                    raise
                retry_count += 1
                last_reason = classified.reason.value
                if retry_count > self.config.max_retries:
                    self._emit_retry(
                        session_id,
                        "exhausted",
                        retry_count,
                        last_reason,
                        physical_attempt=retry_count,
                    )
                    raise
                if classified.reason == FailoverReason.timeout:
                    self._bump_stale_streak(session_id)
                delay = self._backoff(retry_count, classified.retry_after_s)
                self._emit_retry(
                    session_id,
                    "scheduled",
                    retry_count,
                    last_reason,
                    delay,
                    physical_attempt=retry_count + 1,
                )
                logger.warning(
                    "LLM call failed (attempt {}/{}, reason={}): retrying in {:.2f}s — {}",
                    retry_count,
                    self.config.max_retries,
                    classified.reason.value,
                    delay,
                    exc,
                )
                time.sleep(delay)
                continue
            self._reset_stale_streak(session_id)
            rebound = self._handle_content_filter_flag(request, session_id)
            if rebound is not None:
                request = rebound
                retry_count = 0
                empty_retries = 0
                last_reason = ""
                continue
            self._evaluate_silent_degradation(request, session_id, result)
            if self._is_empty_completion(result):
                if (
                    empty_retries < self.config.empty_completion_retries
                    and retry_count < self.config.max_retries
                ):
                    retry_count += 1
                    empty_retries += 1
                    last_reason = "empty_completion"
                    delay = self._backoff(retry_count)
                    self._emit_retry(
                        session_id,
                        "scheduled",
                        retry_count,
                        last_reason,
                        delay,
                        physical_attempt=retry_count + 1,
                    )
                    logger.warning(
                        "Model returned an empty completion; retrying in {:.2f}s "
                        "(empty retry {}/{})",
                        delay,
                        empty_retries,
                        self.config.empty_completion_retries,
                    )
                    time.sleep(delay)
                    continue
                if empty_retries > 0:
                    self._emit_retry(
                        session_id,
                        "exhausted",
                        retry_count,
                        "empty_completion",
                        physical_attempt=retry_count + 1,
                    )
                return result
            stub_reason = self._consume_partial_stream_stub(session_id)
            if stub_reason is None:
                self._emit_retry_success(session_id, retry_count, last_reason)
                return result
            retry_count += 1
            last_reason = stub_reason.value
            if retry_count > self.config.max_retries:
                logger.warning(
                    "Partial-stream stub retry budget exhausted; keeping the current result"
                )
                self._emit_retry(
                    session_id,
                    "exhausted",
                    retry_count,
                    last_reason,
                    physical_attempt=retry_count,
                )
                return result
            delay = self._backoff(retry_count)
            self._emit_retry(
                session_id,
                "scheduled",
                retry_count,
                last_reason,
                delay,
                physical_attempt=retry_count + 1,
            )
            result = self._recall_after_stub_sync(request, handler, session_id, stub_reason, delay)
            self._emit_retry_success(session_id, retry_count, last_reason)
            return result

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        session_id = self._get_session_id(request)
        if session_id is None:
            return await handler(request)
        request = self._apply_sticky_fallback(request, session_id)
        retry_count = 0
        empty_retries = 0
        last_reason = ""
        while True:
            self._raise_if_provider_stale(session_id)
            self._charge_physical_call(session_id)
            try:
                result = await handler(request)
            except Exception as exc:
                classified = classify_api_error(exc)
                if classified.should_compress:
                    raise  # Summarization's T4/T5 recovery loop owns overflow errors
                if classified.reason == FailoverReason.multimodal_not_supported:
                    rebound = self._try_multimodal_fallback(request, session_id)
                    if rebound is None:
                        raise
                    request = rebound
                    retry_count = 0
                    empty_retries = 0
                    last_reason = ""
                    continue
                rebound = self._handle_content_filter_flag(request, session_id, cause=exc)
                if rebound is not None:
                    request = rebound
                    retry_count = 0
                    empty_retries = 0
                    last_reason = ""
                    continue
                if not classified.retryable:
                    rebound = None
                    if classified.should_fallback:
                        rebound = self._try_fallback(request, session_id)
                    if rebound is not None:
                        request = rebound
                        retry_count = 0
                        empty_retries = 0
                        last_reason = ""
                        continue
                    raise
                retry_count += 1
                last_reason = classified.reason.value
                if retry_count > self.config.max_retries:
                    self._emit_retry(
                        session_id,
                        "exhausted",
                        retry_count,
                        last_reason,
                        physical_attempt=retry_count,
                    )
                    raise
                if classified.reason == FailoverReason.timeout:
                    self._bump_stale_streak(session_id)
                    await self._refresh_provider_client(request)
                delay = self._backoff(retry_count, classified.retry_after_s)
                self._emit_retry(
                    session_id,
                    "scheduled",
                    retry_count,
                    last_reason,
                    delay,
                    physical_attempt=retry_count + 1,
                )
                logger.warning(
                    "LLM call failed (attempt {}/{}, reason={}): retrying in {:.2f}s — {}",
                    retry_count,
                    self.config.max_retries,
                    classified.reason.value,
                    delay,
                    exc,
                )
                await asyncio.sleep(delay)
                continue
            self._reset_stale_streak(session_id)
            rebound = self._handle_content_filter_flag(request, session_id)
            if rebound is not None:
                request = rebound
                retry_count = 0
                empty_retries = 0
                last_reason = ""
                continue
            self._evaluate_silent_degradation(request, session_id, result)
            if self._is_empty_completion(result):
                if (
                    empty_retries < self.config.empty_completion_retries
                    and retry_count < self.config.max_retries
                ):
                    retry_count += 1
                    empty_retries += 1
                    last_reason = "empty_completion"
                    delay = self._backoff(retry_count)
                    self._emit_retry(
                        session_id,
                        "scheduled",
                        retry_count,
                        last_reason,
                        delay,
                        physical_attempt=retry_count + 1,
                    )
                    logger.warning(
                        "Model returned an empty completion; retrying in {:.2f}s "
                        "(empty retry {}/{})",
                        delay,
                        empty_retries,
                        self.config.empty_completion_retries,
                    )
                    await asyncio.sleep(delay)
                    continue
                if empty_retries > 0:
                    self._emit_retry(
                        session_id,
                        "exhausted",
                        retry_count,
                        "empty_completion",
                        physical_attempt=retry_count + 1,
                    )
                return result
            stub_reason = self._consume_partial_stream_stub(session_id)
            if stub_reason is None:
                self._emit_retry_success(session_id, retry_count, last_reason)
                return result
            retry_count += 1
            last_reason = stub_reason.value
            if retry_count > self.config.max_retries:
                logger.warning(
                    "Partial-stream stub retry budget exhausted; keeping the current result"
                )
                self._emit_retry(
                    session_id,
                    "exhausted",
                    retry_count,
                    last_reason,
                    physical_attempt=retry_count,
                )
                return result
            delay = self._backoff(retry_count)
            self._emit_retry(
                session_id,
                "scheduled",
                retry_count,
                last_reason,
                delay,
                physical_attempt=retry_count + 1,
            )
            result = await self._recall_after_stub_async(
                request, handler, session_id, stub_reason, delay
            )
            self._emit_retry_success(session_id, retry_count, last_reason)
            return result

    # ---- session-scoped state -------------------------------------------

    def _get_session_id(self, request: ModelRequest) -> str | None:
        state = getattr(request, "state", None) or {}
        session_id = state.get("session_id") if isinstance(state, Mapping) else None
        return session_id or None

    @staticmethod
    def _session_id_from_state(state: object) -> str | None:
        session_id = state.get("session_id") if isinstance(state, Mapping) else None
        return session_id or None

    def _raise_if_provider_stale(self, session_id: str) -> None:
        streak = state_register_mem.get_state(session_id, _STALE_STREAK_KEY, 0) or 0
        if streak >= self.config.stale_giveup_threshold:
            logger.error(
                "Stale-streak circuit breaker tripped (streak={}): {}",
                streak,
                _STALE_GIVEUP_MESSAGE,
            )
            raise RuntimeError(_STALE_GIVEUP_MESSAGE)

    async def _refresh_provider_client(self, request: ModelRequest) -> None:
        """Drop the timed-out client so the retry opens a fresh connection.

        The five-stall breaker exists because retries on a half-dead keep-alive
        pool each wait for the full read timeout. Rebuilding the client once
        turns a stale-connection stall into a normal retry; the breaker still
        stops a genuinely unresponsive provider afterwards.
        """
        reset = getattr(getattr(request, "model", None), "reset_async_client", None)
        if not callable(reset):
            return
        # Duck-typed provider-client hook: our wrappers define it as
        # ``async def reset_async_client() -> bool``.
        reset_client = cast("Callable[[], Awaitable[bool]]", reset)
        try:
            refreshed = await reset_client()
        except Exception:  # noqa: BLE001 - a failed rebuild keeps the existing client
            logger.debug("LLM timeout: provider client rebuild skipped", exc_info=True)
            return
        if refreshed:
            logger.warning(
                "LLM timeout: rebuilt the provider HTTP client; retrying on a fresh connection"
            )

    def _bump_stale_streak(self, session_id: str) -> None:
        streak = state_register_mem.get_state(session_id, _STALE_STREAK_KEY, 0) or 0
        state_register_mem.set_state(session_id, _STALE_STREAK_KEY, streak + 1)

    def _reset_stale_streak(self, session_id: str) -> None:
        state_register_mem.set_state(session_id, _STALE_STREAK_KEY, 0)

    def _fallback_switches(self, session_id: str) -> int:
        return int(state_register_mem.get_state(session_id, _FALLBACK_SWITCHES_KEY, 0) or 0)

    def _backoff(self, retry_count: int, retry_after_s: float | None = None) -> float:
        return compute_retry_delay(
            retry_count,
            base_delay=self.config.base_delay,
            backoff_factor=self.config.backoff_factor,
            max_delay=self.config.max_delay,
            jitter_mode=self.config.jitter_mode,
            jitter=self.config.jitter,
            retry_after_s=retry_after_s,
            retry_after_cap_s=self.config.retry_after_cap_s,
            respect_retry_after=self.config.respect_retry_after,
        )

    def _emit_retry(
        self,
        session_id: str,
        status: str,
        retry_count: int,
        reason: str,
        delay: float = 0.0,
        *,
        physical_attempt: int | None = None,
        extra_attempts: int = 0,
    ) -> None:
        """Push one retry progress frame (scheduled / succeeded / exhausted).

        ``attempt`` is the PHYSICAL request number (it includes extra attempts
        such as auth refresh / signature repair); ``budget_attempt`` subtracts
        those, and ``retries`` is the number of budget-consuming retries. This
        mirrors ZCode's ``attempt`` / ``retryBudgetAttempt`` split, so a
        denominator change is visible instead of being conflated with the
        retry budget.
        """
        if not self.config.emit_retry_events:
            return
        attempt = max(1, int(physical_attempt if physical_attempt is not None else retry_count + 1))
        extra = max(0, int(extra_attempts))
        budget_attempt = max(1, attempt - extra)
        max_attempts = self.config.max_retries + 1 + extra
        publish_model_retry(
            session_id,
            status=status,
            attempt=attempt,
            budget_attempt=budget_attempt,
            max_attempts=max_attempts,
            retries=max(0, budget_attempt - 1),
            extra_attempts=extra,
            fallback_switches=self._fallback_switches(session_id),
            reason=reason,
            delay_ms=delay * 1000.0,
        )

    def _emit_retry_success(self, session_id: str, retry_count: int, reason: str) -> None:
        if retry_count > 0:
            self._emit_retry(
                session_id,
                "succeeded",
                retry_count,
                reason,
                physical_attempt=retry_count + 1,
            )

    @staticmethod
    def _is_empty_completion(result: object) -> bool:
        """A call with no text, no tool calls and no usage (ZCode's empty turn)."""
        if not isinstance(result, AIMessage):
            return False
        content = result.content
        if isinstance(content, list):
            text = "".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        else:
            text = content if isinstance(content, str) else ""
        if text.strip():
            return False
        if getattr(result, "tool_calls", None):
            return False
        return not bool(getattr(result, "usage_metadata", None))

    # ---- content-filter flag (set by the stream layer) -------------------

    def _handle_content_filter_flag(
        self, request: ModelRequest, session_id: str, cause: BaseException | None = None
    ) -> ModelRequest | None:
        """Consume the cross-layer content-filter flags after a handler call.

        Two stream-layer producers share this seam: the explicit
        ``finish_reason == "content_filter"`` branch
        (``llm_content_filter_blocked``) and the mid-stream safety cut
        (``llm_content_filter_terminated``).

        Returns the request rebound to the fallback model when a candidate is
        available, or None when the flags are absent / no candidate remains
        (raising :class:`ContentFilterError` when a flag WAS set). This is
        also the interception seam for stream-layer response markers.
        """
        flagged = any(
            state_register_mem.get_state(session_id, key, False)
            for key in (_CONTENT_FILTER_KEY, _FILTER_TERMINATED_KEY)
        )
        if not flagged:
            return None
        state_register_mem.set_state(session_id, _CONTENT_FILTER_KEY, False)
        state_register_mem.set_state(session_id, _FILTER_TERMINATED_KEY, False)
        rebound = self._try_fallback(request, session_id)
        if rebound is not None:
            logger.warning(
                "Content filter flagged the model response — switching to fallback model"
            )
            return rebound
        raise ContentFilterError(_CONTENT_FILTER_MESSAGE) from cause

    # ---- partial-stream stub (set by the stream layer) -------------------

    def _consume_partial_stream_stub(self, session_id: str) -> FailoverReason | None:
        """Convert the stream layer's partial-stub flag into a classified failure.

        The flag marks the PREVIOUS response as cut mid-output; the result
        just produced is discarded and the handler is re-called with a fresh
        attempt. Returns the classified reason of what killed the stream
        (preserved by StreamTurn, defaulting to timeout for silent cuts), or
        None when the flag is absent.
        """
        if not state_register_mem.get_state(session_id, _PARTIAL_STUB_KEY, False):
            return None
        state_register_mem.set_state(session_id, _PARTIAL_STUB_KEY, False)
        cause_val = state_register_mem.get_state(session_id, _PARTIAL_CAUSE_KEY, "")
        state_register_mem.set_state(session_id, _PARTIAL_CAUSE_KEY, "")
        try:
            return FailoverReason(cause_val)
        except ValueError:
            return FailoverReason.timeout

    def _strip_callbacks(self, request: ModelRequest) -> Any:
        config = getattr(request, "config", None)
        if isinstance(config, dict):
            return config.pop("callbacks", None)
        return None

    def _restore_callbacks(self, request: ModelRequest, original: Any) -> None:
        config = getattr(request, "config", None)
        if isinstance(config, dict):
            config["callbacks"] = original

    def _recall_after_stub_sync(
        self,
        request: ModelRequest,
        handler: Callable,
        session_id: str,
        stub_reason: FailoverReason,
        delay: float,
    ) -> Any:
        """Re-call the handler once for a stub flag with callbacks stripped
        on stream turns.

        The cut response's tokens already streamed to the client; without
        the strip the retry would append a second copy. Mirrors
        MaxTokensBoost's callback-stripping contract (strip → call → restore
        in finally).
        """
        self._prepare_stub_retry(session_id, stub_reason)
        self._charge_physical_call(session_id)
        logger.warning(
            "Previous stream was cut mid-output (reason={}): retrying in {:.2f}s",
            stub_reason.value,
            delay,
        )
        time.sleep(delay)
        strip = bool(state_register_mem.get_state(session_id, _STREAM_FLAG, ""))
        saved = self._strip_callbacks(request) if strip else None
        try:
            return handler(request)
        finally:
            if strip:
                self._restore_callbacks(request, saved)

    async def _recall_after_stub_async(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[Any]],
        session_id: str,
        stub_reason: FailoverReason,
        delay: float,
    ) -> Any:
        self._prepare_stub_retry(session_id, stub_reason)
        self._charge_physical_call(session_id)
        logger.warning(
            "Previous stream was cut mid-output (reason={}): retrying in {:.2f}s",
            stub_reason.value,
            delay,
        )
        await asyncio.sleep(delay)
        strip = bool(state_register_mem.get_state(session_id, _STREAM_FLAG, ""))
        saved = self._strip_callbacks(request) if strip else None
        try:
            return await handler(request)
        finally:
            if strip:
                self._restore_callbacks(request, saved)

    def _prepare_stub_retry(self, session_id: str, stub_reason: FailoverReason) -> None:
        if stub_reason == FailoverReason.timeout:
            self._bump_stale_streak(session_id)

    # ---- native multimodal → skill fallback ------------------------------

    def _try_multimodal_fallback(
        self, request: ModelRequest, session_id: str
    ) -> ModelRequest | None:
        """Fall back from native multimodal to the skill-based path.

        Only triggers while the session is in an auto-mode native attempt
        (``_multimodal_trying_native``): the model just rejected the media
        blocks, so record the rejection in the process-wide capability cache
        for every media family present in the request and rewrite the request's
        messages onto the skill path. Returns None when no fallback applies —
        the caller then re-raises the original error.
        """
        from agent.middlewares.media_pipeline.core import (
            MULTIMODAL_NATIVE_MODEL_KEY,
            MULTIMODAL_TRYING_NATIVE_KEY,
            apply_skill_fallback,
        )

        if not state_register_mem.get_state(session_id, MULTIMODAL_TRYING_NATIVE_KEY, False):
            logger.debug("Multimodal error outside an auto-mode native attempt — no fallback")
            return None
        state_register_mem.set_state(session_id, MULTIMODAL_TRYING_NATIVE_KEY, False)

        messages = getattr(request, "messages", None) or []
        media_types = _detect_media_types_in_messages(messages)
        if not media_types:
            return None

        model_key = state_register_mem.get_state(session_id, MULTIMODAL_NATIVE_MODEL_KEY, "")
        if model_key:
            provider, _, model = model_key.partition("/")
            for media in media_types:
                set_capability(provider, model, media, "unsupported")
            logger.warning(
                "Native multimodal rejected by {}/{} (media: {}) — falling back to the skill path",
                provider,
                model,
                ", ".join(sorted(media_types)),
            )

        new_messages = apply_skill_fallback(list(messages), session_id)
        try:
            return request.override(messages=new_messages)
        except Exception as exc:
            logger.exception("Failed to override messages for multimodal fallback: {}", exc)
            return None

    def _refresh_native_model_key(self, session_id: str, candidate: FallbackCandidate) -> None:
        """Point the per-turn native-attempt key at the model now serving the call.

        ``MultimodalProcessor`` records the env main model in
        ``_multimodal_native_model`` when the native attempt starts. Once the
        request is re-bound to a fallback candidate, a media rejection belongs
        to that candidate — not to the env main model — so the key is rewritten
        to ``{candidate.provider}/{candidate.model_name}`` before the call.

        Guarded by ``_multimodal_trying_native``: outside an in-flight native
        attempt there is no key to attribute a rejection to, so no state is
        written.
        """
        from agent.middlewares.media_pipeline.core import (
            MULTIMODAL_NATIVE_MODEL_KEY,
            MULTIMODAL_TRYING_NATIVE_KEY,
        )

        if not state_register_mem.get_state(session_id, MULTIMODAL_TRYING_NATIVE_KEY, False):
            return
        state_register_mem.set_state(
            session_id,
            MULTIMODAL_NATIVE_MODEL_KEY,
            f"{candidate.provider}/{candidate.model_name}",
        )

    def _evaluate_silent_degradation(
        self, request: ModelRequest, session_id: str, result: Any
    ) -> None:
        """Learn from a successful native attempt.

        Runs on the success path of a call that started as an auto-mode native
        attempt. When the model self-reports media blindness, every present
        family is cached ``unsupported`` against the model that actually served
        the call (precision-first: a false positive would silently degrade a
        capable model — see ``detect_media_blindness``). Otherwise a non-empty
        success is positive evidence: every still-``auto`` family is cached
        ``supported`` so an undeclared model is probed once, not every turn.
        A declared catalogue entry is never written by either branch. The
        per-turn native flag is cleared either way — the attempt is over, so a
        stale flag must never authorize a fallback for a later call.
        """
        from agent.middlewares.media_pipeline.core import (
            MULTIMODAL_NATIVE_MODEL_KEY,
            MULTIMODAL_TRYING_NATIVE_KEY,
        )

        if not state_register_mem.get_state(session_id, MULTIMODAL_TRYING_NATIVE_KEY, False):
            return
        state_register_mem.set_state(session_id, MULTIMODAL_TRYING_NATIVE_KEY, False)

        media_types = _detect_media_types_in_messages(getattr(request, "messages", None) or [])
        model_key = state_register_mem.get_state(session_id, MULTIMODAL_NATIVE_MODEL_KEY, "")
        if not media_types or not model_key:
            return
        provider, _, model = model_key.partition("/")

        detection_on = MEDIA_PIPELINE.get("main_llm_silent_degradation_detection", True)
        blind = detection_on and detect_media_blindness(_extract_ai_text(result))
        if blind:
            for media in media_types:
                set_capability(provider, model, media, "unsupported")
            logger.warning(
                "Native model {}/{} ignored the media (self-reported blindness; media: {}) "
                "— caching them as unsupported",
                provider,
                model,
                ", ".join(sorted(media_types)),
            )
            return

        # A successful native call with no rejection is positive evidence. Only
        # undeclared/unprobed families are written; the catalog (and a user
        # override) always wins. An empty completion is not evidence — the
        # caller retries it, so leave the family unprobed.
        if self._is_empty_completion(result):
            return
        for media in media_types:
            if get_capability(provider, model, media) == "auto":
                set_capability(provider, model, media, "supported")
        logger.debug(
            "Native model {}/{} accepted the media (media: {}) — caching them as supported",
            provider,
            model,
            ", ".join(sorted(media_types)),
        )

    # ---- fallback chain ---------------------------------------------------

    def _apply_sticky_fallback(self, request: ModelRequest, session_id: str) -> ModelRequest:
        """Begin attempts on the already-activated fallback candidate, if any."""
        if not self.fallback_chain or self.config.max_fallback_switches <= 0:
            return request
        idx = state_register_mem.get_state(session_id, _FALLBACK_INDEX_KEY, 0) or 0
        if not 0 < idx <= len(self.fallback_chain):
            return request
        candidate = self.fallback_chain[idx - 1]
        rebound = self._rebind_model(request, candidate)
        if rebound is None:
            return request
        self._refresh_native_model_key(session_id, candidate)
        return rebound

    def _try_fallback(self, request: ModelRequest, session_id: str) -> ModelRequest | None:
        """Activate the next fallback candidate; None when the chain or cap is exhausted."""
        if not self.fallback_chain or self.config.max_fallback_switches <= 0:
            return None
        switches = self._fallback_switches(session_id)
        if switches >= self.config.max_fallback_switches:
            logger.warning(
                "Fallback switch cap reached ({} of {} this turn); not switching again",
                switches,
                self.config.max_fallback_switches,
            )
            return None
        idx = state_register_mem.get_state(session_id, _FALLBACK_INDEX_KEY, 0) or 0
        if idx >= len(self.fallback_chain):
            return None
        candidate = self.fallback_chain[idx]
        state_register_mem.set_state(session_id, _FALLBACK_INDEX_KEY, idx + 1)
        rebound = self._rebind_model(request, candidate)
        if rebound is None:
            return None
        self._refresh_native_model_key(session_id, candidate)
        state_register_mem.set_state(session_id, _FALLBACK_SWITCHES_KEY, switches + 1)
        logger.warning(
            "Switching to fallback model {}/{} (candidate {} of {}, switch {} of {})",
            candidate.provider,
            candidate.model_name,
            idx + 1,
            len(self.fallback_chain),
            switches + 1,
            self.config.max_fallback_switches,
        )
        return rebound

    def _rebind_model(
        self, request: ModelRequest, candidate: FallbackCandidate
    ) -> ModelRequest | None:
        try:
            return request.override(model=candidate.model)
        except Exception as exc:
            logger.exception(
                "Failed to rebind request to fallback model {}/{}: {}",
                candidate.provider,
                candidate.model_name,
                exc,
            )
            return None


def _detect_media_types_in_messages(messages: list[Any]) -> set[MediaType]:
    """Collect the media families of every multimodal content item in `messages`."""
    found: set[MediaType] = set()
    for mes in messages:
        content = getattr(mes, "content", None)
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            media = MEDIA_TYPE_BY_ITEM.get(item.get("type", ""))
            if media is not None:
                found.add(media)
    return found


def _extract_ai_text(result: object) -> str:
    """Best-effort text of the AIMessage carried by a handler result.

    The handler may return a bare ``AIMessage`` or a ``ModelRequest``-shaped
    response object carrying ``.messages``; non-text content blocks are ignored.
    """
    message: AIMessage | None = None
    if isinstance(result, AIMessage):
        message = result
    else:
        messages = getattr(result, "messages", None)
        if messages:
            for candidate in reversed(messages):
                if isinstance(candidate, AIMessage):
                    message = candidate
                    break
    if message is None:
        return ""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        )
    return ""
