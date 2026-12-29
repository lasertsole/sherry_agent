"""Per-session token budget cap.

The client sets optional caps (``PUT /sessions/budget``). This middleware:

* short-circuits a model call with a terminal ``AIMessage`` once the session's
  accumulated usage has reached EITHER the token cap or the optional USD cap;
* accumulates every model response's provider-reported token usage across
  turns (``TOKEN_BUDGET_USED``), plus an ESTIMATED cost (``TOKEN_BUDGET_COST``)
  from, in order: provider-returned cost, the user's ``.models`` price table,
  the local litellm cache, the table's ``_default``;
* pushes ``budget_warning`` at the configured threshold and ``budget_limited``
  once, for each dimension when its cap is first reached.

An absent/0 cap is a pure pass-through for either dimension. Token counts are
provider-reported and therefore exact; USD cost is an estimate, but a session
that opts into a USD cap is fenced by it (a runaway turn on an expensive model
must be stoppable even while its token count is still low). Both caps use the
same ``budget_warn_threshold``; whichever reaches its cap first short-circuits.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from functools import lru_cache
from typing import Any, override
from collections.abc import Awaitable, Callable

from langchain_core.messages import AIMessage
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import (
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
    ResponseT,
)
from langgraph.typing import ContextT
from loguru import logger

from config.features import MODEL_PRICING
from config.features.infra_side.model_pricing import resolve_model_pricing
from runtime import StateKey, state_register_db, state_register_mem

from agent.middlewares.base import BeforeAgentHooksMixin

BUDGET_LIMITED_EVENT = "budget_limited"
BUDGET_WARNING_EVENT = "budget_warning"

#: Guards a same-session read-modify-write of the usage counters. Model calls
#: are serial per turn, but a sync and an async path can overlap in tests/tools.
_BUDGET_LOCK = threading.Lock()

#: Sessions already warned at the threshold (process-local; reset by the API).
_WARNED: set[str] = set()
#: Sessions already warned about the USD-cap threshold (own latch so a token
#: warning and a USD warning can each fire once per cap).
_USD_WARNED: set[str] = set()
#: (session, turn_id) pairs already warned about the per-turn threshold.
_TURN_WARNED: set[tuple[str, str]] = set()


def reset_budget_notice(session_id: str) -> None:
    """Forget every warning latch so a reset budget can warn again."""
    _WARNED.discard(session_id)
    _USD_WARNED.discard(session_id)
    for key in tuple(_TURN_WARNED):
        if key[0] == session_id:
            _TURN_WARNED.discard(key)


@lru_cache(maxsize=1)
def default_token_cap() -> int:
    """The app-config cap for sessions that never set their own (0 = unlimited).

    Read once per process on purpose: ``sherry.jsonc`` declares that its values
    apply after a backend restart, and this sits on the per-model-call hot path.
    """
    try:
        from config.sherry_settings import load_sherry_settings

        return max(0, int(load_sherry_settings().get("TOKEN_BUDGET_DEFAULT_CAP", 0) or 0))
    except Exception:  # noqa: BLE001 - a broken setting must never block a model call
        return 0


@lru_cache(maxsize=1)
def default_turn_cap() -> int:
    """The app-config DEFAULT per-turn cap (0 = unlimited)."""
    try:
        from config.sherry_settings import load_sherry_settings

        return max(0, int(load_sherry_settings().get("TOKEN_BUDGET_DEFAULT_TURN_CAP", 0) or 0))
    except Exception:  # noqa: BLE001
        return 0


@lru_cache(maxsize=1)
def usd_cap_enabled() -> bool:
    """Whether the USD-cap dimension is enabled at the APP level.

    OFF by default: an untouched install never enforces a USD cap even if a
    session carries one. The operator flips it in System Config → App Config;
    like the other token-budget defaults it is cached per process (sherry.jsonc
    applies after a restart).
    """
    try:
        from config.sherry_settings import load_sherry_settings

        return bool(load_sherry_settings().get("TOKEN_BUDGET_USD_ENABLED", False))
    except Exception:  # noqa: BLE001 - a broken setting must never block a model call
        return False


def clear_default_token_cap_cache() -> None:
    """Forget the cached defaults (tests, and any future live-reload path)."""
    for function in (default_token_cap, default_turn_cap, usd_cap_enabled):
        clear = getattr(function, "cache_clear", None)
        if callable(clear):
            clear()


def effective_cap(session_id: str) -> int:
    """The cap in force for one session (0 = unlimited).

    A session's OWN value always wins — ``0`` there means explicitly unlimited,
    so a positive app default never resurrects a session the operator cleared.
    Only a session that never set anything inherits ``default_token_cap()``.
    """
    raw = _read_state(session_id, StateKey.TOKEN_BUDGET_CAP, None)
    if raw is None:
        return default_token_cap()
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def effective_usd_cap(session_id: str) -> float:
    """The USD cap in force for one session (0 = no USD cap).

    TWO conditions must hold: the app-level switch (``TOKEN_BUDGET_USD_ENABLED``
    in sherry.jsonc, OFF by default) AND a session cap set through
    ``PUT /sessions/budget``. With the switch off this returns 0, so every USD
    check is a pass-through no matter what the session stored — an untouched
    install keeps the token-only behaviour.
    """
    if not usd_cap_enabled():
        return 0.0
    raw = _read_state(session_id, StateKey.TOKEN_BUDGET_USD_CAP, None)
    if raw is None:
        return 0.0
    try:
        return max(0.0, float(raw or 0))
    except (TypeError, ValueError):
        return 0.0


def effective_turn_cap(session_id: str) -> int:
    """The per-turn cap in force for one session (0 = unlimited)."""
    raw = _read_state(session_id, StateKey.TOKEN_BUDGET_TURN_CAP, None)
    if raw is None:
        return default_turn_cap()
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def _read_state(session_id: str, key: str, default: Any) -> Any:
    value = state_register_mem.get_state(session_id, key, None)
    if value is not None:
        return value
    value = state_register_db.get_state(session_id, key, None)
    if value is not None:
        # Rehydrate the hot tier for the next agent-side read.
        state_register_mem.set_state(session_id, key, value)
        return value
    return default


def _write_state(session_id: str, key: str, value: Any) -> None:
    """Dual-write a counter (mem for the hot path, DB for restart durability)."""
    state_register_mem.set_state(session_id, key, value)
    state_register_db.set_state(session_id, key, value)


def _delete_state(session_id: str, key: str) -> None:
    state_register_mem.delete_state(session_id, key)
    state_register_db.delete_state(session_id, key)


def _session_id(state: AgentState) -> str:
    return str(state.get("session_id") or "").strip()


def _extract_ai_message(result: Any) -> AIMessage | None:
    """The AIMessage in a handler return (bare / ModelResponse / Extended)."""
    if isinstance(result, AIMessage):
        return result
    body = getattr(result, "result", None)
    if isinstance(body, (list, tuple)):
        for candidate in reversed(list(body)):
            message = _extract_ai_message(candidate)
            if message is not None:
                return message
    inner = getattr(result, "model_response", None)
    if inner is not None and inner is not result:
        message = _extract_ai_message(inner)
        if message is not None:
            return message
    # Duck-typed AIMessage (some providers/tests return a small object).
    if hasattr(result, "usage_metadata") and hasattr(result, "content"):
        return result
    return None


def _model_name(ai_msg: AIMessage) -> str:
    metadata = getattr(ai_msg, "response_metadata", None) or {}
    for key in ("model_name", "model"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    usage = getattr(ai_msg, "usage_metadata", None) or {}
    value = usage.get("model_name") if isinstance(usage, dict) else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    name = getattr(ai_msg, "name", None)
    return name.strip() if isinstance(name, str) else ""


def _provider_cost(usage: dict, ai_msg: AIMessage) -> float | None:
    """Provider-returned USD cost (OpenRouter-style) if present."""
    sources = [usage]
    metadata = getattr(ai_msg, "response_metadata", None)
    if isinstance(metadata, dict):
        sources.append(metadata)
    for source in sources:
        for field in ("cost", "total_cost", "estimated_cost", "total_price"):
            value = source.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                return float(value)
        prompt_cost = source.get("prompt_cost")
        completion_cost = source.get("completion_cost")
        if (
            isinstance(prompt_cost, (int, float))
            and not isinstance(prompt_cost, bool)
            and isinstance(completion_cost, (int, float))
            and not isinstance(completion_cost, bool)
        ):
            return float(prompt_cost) + float(completion_cost)
    return None


def _cache_tokens(ai_msg: AIMessage, usage: dict) -> tuple[int, int, bool]:
    """``(cache_read, cache_write, input_includes_cached)`` from one response.

    LangChain standardizes cache counts into ``input_token_details``
    (``cache_read`` for a prefix read, ``cache_creation`` for a write); a raw
    Anthropic usage dict in ``response_metadata`` is the fallback for providers
    that predate the detail map.

    ``input_includes_cached`` matters for the arithmetic, not for display:
    OpenAI's ``input_tokens`` already CONTAINS the cached ones, so they must be
    subtracted before the uncached rate is applied; Anthropic's excludes them,
    so subtracting would under-count the bill.
    """
    read = 0
    write = 0
    details = usage.get("input_token_details")
    if isinstance(details, dict):
        try:
            read = int(details.get("cache_read") or 0)
            write = int(details.get("cache_creation") or 0)
        except (TypeError, ValueError):
            read = write = 0
    raw_usage: dict[str, Any] = {}
    metadata = getattr(ai_msg, "response_metadata", None)
    if isinstance(metadata, dict):
        # langchain-openai / langchain-deepseek keep the raw OpenAI usage under
        # ``token_usage``; Anthropic integrations use ``usage``. The old
        # ``usage``-only lookup missed the DeepSeek/OpenAI shape and treated
        # cached input as a second uncached charge.
        for key in ("token_usage", "usage"):
            candidate = metadata.get(key)
            if isinstance(candidate, dict):
                raw_usage = candidate
                break
        if not raw_usage and any(
            key in metadata
            for key in (
                "prompt_tokens",
                "prompt_tokens_details",
                "prompt_cache_hit_tokens",
                "prompt_cache_miss_tokens",
            )
        ):
            raw_usage = metadata
    if read <= 0:
        try:
            read = int(raw_usage.get("cache_read_input_tokens") or 0)
        except (TypeError, ValueError):
            read = 0
    if read <= 0:
        try:
            read = int(raw_usage.get("prompt_cache_hit_tokens") or 0)
        except (TypeError, ValueError):
            read = 0
    if read <= 0:
        prompt_details = raw_usage.get("prompt_tokens_details")
        if isinstance(prompt_details, dict):
            try:
                read = int(prompt_details.get("cached_tokens") or 0)
            except (TypeError, ValueError):
                read = 0
    if write <= 0:
        try:
            write = int(raw_usage.get("cache_creation_input_tokens") or 0)
        except (TypeError, ValueError):
            write = 0
    # OpenAI-shaped usage reports ``prompt_tokens`` (cached included) plus a
    # ``*_details.cached_tokens`` subset; Anthropic reports ``input_tokens``
    # that already excludes the cached portion.
    includes_cached = any(
        key in raw_usage
        for key in (
            "prompt_tokens",
            "prompt_tokens_details",
            "prompt_cache_hit_tokens",
            "prompt_cache_miss_tokens",
        )
    )
    return max(0, read), max(0, write), includes_cached


def _cost_delta(ai_msg: AIMessage, usage: dict, input_tokens: int, output_tokens: int) -> float:
    direct = _provider_cost(usage, ai_msg)
    if direct is not None:
        return direct
    pricing = resolve_model_pricing(_model_name(ai_msg))
    cache_read, cache_write, includes_cached = _cache_tokens(ai_msg, usage)
    if not cache_read and not cache_write:
        return (input_tokens * pricing["input"] + output_tokens * pricing["output"]) / 1_000_000
    uncached = max(0, input_tokens - cache_read - cache_write) if includes_cached else input_tokens
    # A table without the cache prices prices those tokens at the input rate,
    # which is precisely the pre-cache estimate: no invented discount.
    cache_read_price = pricing.get("cache_read", pricing["input"])
    cache_write_price = pricing.get("cache_write", pricing["input"])
    return (
        uncached * pricing["input"]
        + cache_read * cache_read_price
        + cache_write * cache_write_price
        + output_tokens * pricing["output"]
    ) / 1_000_000


def _accumulate_trace(
    session_id: str,
    input_tokens: int,
    output_tokens: int,
    ai_msg: AIMessage,
    usage: dict,
) -> None:
    """Accumulate the per-session runtime-trace breakdown used by evals.

    ``TOKEN_BUDGET_USED`` stays the input+output TOTAL (the budget cap contract)
    and ``TOKEN_BUDGET_COST`` may be rolled up to a parent for children; these
    four counters are a separate, non-enforcing attribution recorded on the
    session that actually made the model call. Dual-written (mem + DB) via
    ``_write_state`` so the eval worker — a separate process reading the same
    DB — can see them. Fail-open: a bad cache detail must never break a call.

    CALLER MUST hold ``_BUDGET_LOCK`` (non-reentrant): both ``_post_call`` sites
    call this inside their read-modify-write lock. Do not acquire it here.
    """
    cache_read, cache_write, _ = _cache_tokens(ai_msg, usage)
    for key, delta in (
        (StateKey.TOKEN_BUDGET_INPUT_USED, input_tokens),
        (StateKey.TOKEN_BUDGET_OUTPUT_USED, output_tokens),
        (StateKey.TOKEN_BUDGET_CACHE_READ, cache_read),
        (StateKey.TOKEN_BUDGET_CACHE_WRITE, cache_write),
    ):
        if delta <= 0:
            continue
        current = int(_read_state(session_id, key, 0) or 0)
        _write_state(session_id, key, current + delta)


def _first_model_usage_payload(
    session_id: str,
    input_tokens: int,
    output_tokens: int,
    ai_msg: AIMessage,
    usage: dict,
) -> dict[str, int] | None:
    """First-call token/cache breakdown for join-child diagnostics (or None)."""
    try:
        prior_input = int(_read_state(session_id, StateKey.TOKEN_BUDGET_INPUT_USED, 0) or 0)
    except (TypeError, ValueError):
        prior_input = 0
    if prior_input > 0:
        return None
    cache_read, cache_write, _ = _cache_tokens(ai_msg, usage)
    # Mirrors runtime_trace._usd_split: input_tokens already contains cached tokens.
    miss = max(0, input_tokens - cache_read - cache_write)
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "cache_miss_tokens": miss,
    }


def _record_first_model_usage(session_id: str, payload: dict[str, int] | None) -> None:
    if not payload:
        return
    try:
        from agent.trajectory_events import record_trajectory_event

        record_trajectory_event(str(session_id), "first_model_usage", dict(payload))
    except Exception:  # noqa: BLE001 - observability only
        logger.debug("first_model_usage event failed", exc_info=True)


def _notify(session_id: str, event: str, content: dict[str, Any]) -> None:
    """Best-effort WS push; a missing loop/socket is a no-op."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(_push_event(session_id, event, content))


async def _push_event(session_id: str, event: str, content: dict[str, Any]) -> None:
    try:
        from runtime.session.ws_push import broadcast_to_session

        await broadcast_to_session(
            session_id,
            {"event": event, "session_id": session_id, "content": content},
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001 - a push failure must never break a model call
        logger.debug("budget push skipped for {} ({}): {}", session_id, event, exc)


class TokenBudget(BeforeAgentHooksMixin, AgentMiddleware):
    """Enforce optional per-session AND per-turn caps and accumulate usage.

    The per-turn counters include the main agent and every descendant subagent
    (a child's model calls are attributed through ``TOKEN_BUDGET_PARENT``).
    """

    def _before_agent_impl(self, state: AgentState) -> None:
        session_id = _session_id(state)
        if not session_id:
            return
        with _BUDGET_LOCK:
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_ID, uuid.uuid4().hex)
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_USED, 0)
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 0)
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 0)
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_COST, 0.0)
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED, False)

    @staticmethod
    def _pre_call(state: AgentState) -> AIMessage | None:
        session_id = _session_id(state)
        if not session_id:
            return None
        cap = effective_cap(session_id)
        used = int(_read_state(session_id, StateKey.TOKEN_BUDGET_USED, 0) or 0)
        if cap > 0 and used >= cap:
            if not bool(_read_state(session_id, StateKey.TOKEN_BUDGET_LIMITED, False)):
                _write_state(session_id, StateKey.TOKEN_BUDGET_LIMITED, True)
                _notify(session_id, BUDGET_LIMITED_EVENT, {"used": used, "cap": cap})
            return AIMessage(
                content=(
                    f"[SYSTEM] Token budget exhausted ({used}/{cap} tokens). "
                    "Stop calling tools and provide a concise summary of what was "
                    "accomplished. The operator can reset or raise the budget in the "
                    "session controls."
                )
            )
        usd_cap = effective_usd_cap(session_id)
        if usd_cap > 0:
            cost = float(_read_state(session_id, StateKey.TOKEN_BUDGET_COST, 0.0) or 0.0)
            if cost >= usd_cap:
                if not bool(_read_state(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED, False)):
                    _write_state(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED, True)
                    _notify(
                        session_id,
                        BUDGET_LIMITED_EVENT,
                        {"scope": "usd", "cost": round(cost, 6), "usd_cap": usd_cap},
                    )
                return AIMessage(
                    content=(
                        f"[SYSTEM] USD budget exhausted (${cost:.4f}/${usd_cap:.4f}). "
                        "Stop calling tools and provide a concise summary of what was "
                        "accomplished. The operator can reset or raise the budget in the "
                        "session controls."
                    )
                )
        turn_cap = effective_turn_cap(session_id)
        turn_used = int(_read_state(session_id, StateKey.TOKEN_BUDGET_TURN_USED, 0) or 0)
        if turn_cap > 0 and turn_used >= turn_cap:
            if not bool(_read_state(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED, False)):
                _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED, True)
                _notify(
                    session_id,
                    BUDGET_LIMITED_EVENT,
                    {
                        "scope": "turn",
                        "used": used,
                        "cap": cap,
                        "turn_used": turn_used,
                        "turn_cap": turn_cap,
                        "main_used": int(
                            _read_state(session_id, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 0) or 0
                        ),
                        "child_used": int(
                            _read_state(session_id, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 0) or 0
                        ),
                    },
                )
            return AIMessage(
                content=(
                    f"[SYSTEM] Turn token budget exhausted ({turn_used}/{turn_cap} tokens, "
                    "main agent + subagents). Stop calling tools and provide a concise "
                    "summary of what was accomplished."
                )
            )
        return None

    @staticmethod
    def _post_call(state: AgentState, result: Any) -> None:
        session_id = _session_id(state)
        if not session_id:
            return
        ai_msg = _extract_ai_message(result)
        if ai_msg is None:
            return
        usage = getattr(ai_msg, "usage_metadata", None)
        if not isinstance(usage, dict):
            return
        try:
            input_tokens = int(usage.get("input_tokens") or 0)
            output_tokens = int(usage.get("output_tokens") or 0)
        except (TypeError, ValueError):
            return
        total = input_tokens + output_tokens
        if total <= 0:
            return
        cost_delta = _cost_delta(ai_msg, usage, input_tokens, output_tokens)
        first_usage: dict[str, int] | None = None

        with _BUDGET_LOCK:
            used = int(_read_state(session_id, StateKey.TOKEN_BUDGET_USED, 0) or 0) + total
            cost = float(_read_state(session_id, StateKey.TOKEN_BUDGET_COST, 0.0) or 0.0)
            cost += cost_delta
            first_usage = _first_model_usage_payload(
                session_id, input_tokens, output_tokens, ai_msg, usage
            )
            _accumulate_trace(session_id, input_tokens, output_tokens, ai_msg, usage)
            turn_used = (
                int(_read_state(session_id, StateKey.TOKEN_BUDGET_TURN_USED, 0) or 0) + total
            )
            turn_main_used = (
                int(_read_state(session_id, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 0) or 0) + total
            )
            turn_cost = float(_read_state(session_id, StateKey.TOKEN_BUDGET_TURN_COST, 0.0) or 0.0)
            turn_cost += cost_delta
            _write_state(session_id, StateKey.TOKEN_BUDGET_USED, used)
            _write_state(session_id, StateKey.TOKEN_BUDGET_COST, round(cost, 6))
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_USED, turn_used)
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, turn_main_used)
            _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_COST, round(turn_cost, 6))

            cap = effective_cap(session_id)
            if cap > 0:
                limited = bool(_read_state(session_id, StateKey.TOKEN_BUDGET_LIMITED, False))
                if used >= cap:
                    if not limited:
                        _write_state(session_id, StateKey.TOKEN_BUDGET_LIMITED, True)
                        _notify(session_id, BUDGET_LIMITED_EVENT, {"used": used, "cap": cap})
                else:
                    threshold = float(cap) * float(MODEL_PRICING["budget_warn_threshold"])
                    if used >= threshold and session_id not in _WARNED:
                        _WARNED.add(session_id)
                        _notify(
                            session_id,
                            BUDGET_WARNING_EVENT,
                            {
                                "scope": "session",
                                "used": used,
                                "cap": cap,
                                "threshold": MODEL_PRICING["budget_warn_threshold"],
                            },
                        )

            usd_cap = effective_usd_cap(session_id)
            if usd_cap > 0:
                usd_limited = bool(
                    _read_state(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED, False)
                )
                if cost >= usd_cap:
                    if not usd_limited:
                        _write_state(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED, True)
                        _notify(
                            session_id,
                            BUDGET_LIMITED_EVENT,
                            {"scope": "usd", "cost": round(cost, 6), "usd_cap": usd_cap},
                        )
                else:
                    threshold = float(usd_cap) * float(MODEL_PRICING["budget_warn_threshold"])
                    if cost >= threshold and session_id not in _USD_WARNED:
                        _USD_WARNED.add(session_id)
                        _notify(
                            session_id,
                            BUDGET_WARNING_EVENT,
                            {
                                "scope": "usd",
                                "cost": round(cost, 6),
                                "usd_cap": usd_cap,
                                "threshold": MODEL_PRICING["budget_warn_threshold"],
                            },
                        )

            turn_cap = effective_turn_cap(session_id)
            if turn_cap > 0:
                turn_limited = bool(
                    _read_state(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED, False)
                )
                if turn_used >= turn_cap:
                    if not turn_limited:
                        _write_state(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED, True)
                        _notify(
                            session_id,
                            BUDGET_LIMITED_EVENT,
                            {
                                "scope": "turn",
                                "used": used,
                                "cap": cap,
                                "turn_used": turn_used,
                                "turn_cap": turn_cap,
                                "main_used": turn_main_used,
                                "child_used": int(
                                    _read_state(
                                        session_id, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 0
                                    )
                                    or 0
                                ),
                            },
                        )
                else:
                    threshold = float(turn_cap) * float(MODEL_PRICING["budget_warn_threshold"])
                    turn_id = str(_read_state(session_id, StateKey.TOKEN_BUDGET_TURN_ID, "") or "")
                    key = (session_id, turn_id)
                    if turn_used >= threshold and key not in _TURN_WARNED:
                        _TURN_WARNED.add(key)
                        _notify(
                            session_id,
                            BUDGET_WARNING_EVENT,
                            {
                                "scope": "turn",
                                "used": used,
                                "cap": cap,
                                "turn_used": turn_used,
                                "turn_cap": turn_cap,
                                "main_used": turn_main_used,
                                "child_used": int(
                                    _read_state(
                                        session_id, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 0
                                    )
                                    or 0
                                ),
                                "threshold": MODEL_PRICING["budget_warn_threshold"],
                            },
                        )

        _record_first_model_usage(session_id, first_usage)

    @override
    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        terminal = self._pre_call(request.state)
        if terminal is not None:
            return terminal
        result = handler(request)
        self._post_call(request.state, result)
        return result

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        terminal = self._pre_call(request.state)
        if terminal is not None:
            return terminal
        result = await handler(request)
        self._post_call(request.state, result)
        return result


class ChildTokenBudget(AgentMiddleware):
    """Attribute a child agent's usage to its root parent's budget counters.

    A child session carries ``TOKEN_BUDGET_PARENT = {session_id, turn_id}`` set
    at spawn. Its model calls add to that parent's SESSION usage (always) and
    TURN usage (when the parent is still on the same turn), so a per-turn cap
    covers the main agent plus every descendant.
    """

    @staticmethod
    def _attribution(state: AgentState) -> tuple[str, str] | None:
        session_id = _session_id(state)
        if not session_id:
            return None
        raw = _read_state(session_id, StateKey.TOKEN_BUDGET_PARENT, None)
        if not isinstance(raw, dict):
            return None
        parent = raw.get("session_id")
        if not isinstance(parent, str) or not parent:
            return None
        return parent, str(raw.get("turn_id") or "")

    @staticmethod
    def _same_turn(parent: str, turn_id: str) -> bool:
        if not turn_id:
            return False
        current = str(_read_state(parent, StateKey.TOKEN_BUDGET_TURN_ID, "") or "")
        return current == turn_id

    @staticmethod
    def _pre_call(state: AgentState) -> AIMessage | None:
        attribution = ChildTokenBudget._attribution(state)
        if attribution is None:
            return None
        parent, turn_id = attribution
        used = int(_read_state(parent, StateKey.TOKEN_BUDGET_USED, 0) or 0)
        cap = effective_cap(parent)
        if cap > 0 and used >= cap:
            if not bool(_read_state(parent, StateKey.TOKEN_BUDGET_LIMITED, False)):
                _write_state(parent, StateKey.TOKEN_BUDGET_LIMITED, True)
                _notify(parent, BUDGET_LIMITED_EVENT, {"used": used, "cap": cap})
            return AIMessage(
                content=(
                    f"[SYSTEM] Token budget exhausted ({used}/{cap} tokens, "
                    "main agent + subagents). Stop calling tools and provide a "
                    "concise summary of what was accomplished."
                )
            )
        usd_cap = effective_usd_cap(parent)
        if usd_cap > 0:
            cost = float(_read_state(parent, StateKey.TOKEN_BUDGET_COST, 0.0) or 0.0)
            if cost >= usd_cap:
                if not bool(_read_state(parent, StateKey.TOKEN_BUDGET_USD_LIMITED, False)):
                    _write_state(parent, StateKey.TOKEN_BUDGET_USD_LIMITED, True)
                    _notify(
                        parent,
                        BUDGET_LIMITED_EVENT,
                        {"scope": "usd", "cost": round(cost, 6), "usd_cap": usd_cap},
                    )
                return AIMessage(
                    content=(
                        f"[SYSTEM] USD budget exhausted (${cost:.4f}/${usd_cap:.4f}, "
                        "main agent + subagents). Stop calling tools and provide a "
                        "concise summary of what was accomplished."
                    )
                )
        if ChildTokenBudget._same_turn(parent, turn_id):
            turn_cap = effective_turn_cap(parent)
            turn_used = int(_read_state(parent, StateKey.TOKEN_BUDGET_TURN_USED, 0) or 0)
            if turn_cap > 0 and turn_used >= turn_cap:
                if not bool(_read_state(parent, StateKey.TOKEN_BUDGET_TURN_LIMITED, False)):
                    _write_state(parent, StateKey.TOKEN_BUDGET_TURN_LIMITED, True)
                    _notify(
                        parent,
                        BUDGET_LIMITED_EVENT,
                        {
                            "scope": "turn",
                            "used": used,
                            "cap": cap,
                            "turn_used": turn_used,
                            "turn_cap": turn_cap,
                            "main_used": int(
                                _read_state(parent, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 0) or 0
                            ),
                            "child_used": int(
                                _read_state(parent, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 0) or 0
                            ),
                        },
                    )
                return AIMessage(
                    content=(
                        f"[SYSTEM] Turn token budget exhausted ({turn_used}/{turn_cap} "
                        "tokens, main agent + subagents). Stop calling tools and "
                        "provide a concise summary."
                    )
                )
        return None

    @staticmethod
    def _post_call(state: AgentState, result: Any) -> None:
        attribution = ChildTokenBudget._attribution(state)
        if attribution is None:
            return
        parent, turn_id = attribution
        ai_msg = _extract_ai_message(result)
        if ai_msg is None:
            return
        usage = getattr(ai_msg, "usage_metadata", None)
        if not isinstance(usage, dict):
            return
        try:
            input_tokens = int(usage.get("input_tokens") or 0)
            output_tokens = int(usage.get("output_tokens") or 0)
        except (TypeError, ValueError):
            return
        total = input_tokens + output_tokens
        if total <= 0:
            return
        cost_delta = _cost_delta(ai_msg, usage, input_tokens, output_tokens)
        child_session_id = _session_id(state)
        first_usage: dict[str, int] | None = None

        with _BUDGET_LOCK:
            used = int(_read_state(parent, StateKey.TOKEN_BUDGET_USED, 0) or 0) + total
            cost = float(_read_state(parent, StateKey.TOKEN_BUDGET_COST, 0.0) or 0.0) + cost_delta
            _write_state(parent, StateKey.TOKEN_BUDGET_USED, used)
            _write_state(parent, StateKey.TOKEN_BUDGET_COST, round(cost, 6))
            # Trace breakdown stays on the CHILD session so evals can attribute
            # tokens to this agent; budget rollup above still goes to the parent.
            first_usage = _first_model_usage_payload(
                child_session_id, input_tokens, output_tokens, ai_msg, usage
            )
            _accumulate_trace(child_session_id, input_tokens, output_tokens, ai_msg, usage)
            same_turn = ChildTokenBudget._same_turn(parent, turn_id)
            if same_turn:
                turn_used = (
                    int(_read_state(parent, StateKey.TOKEN_BUDGET_TURN_USED, 0) or 0) + total
                )
                child_used = (
                    int(_read_state(parent, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 0) or 0) + total
                )
                turn_cost = (
                    float(_read_state(parent, StateKey.TOKEN_BUDGET_TURN_COST, 0.0) or 0.0)
                    + cost_delta
                )
                _write_state(parent, StateKey.TOKEN_BUDGET_TURN_USED, turn_used)
                _write_state(parent, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, child_used)
                _write_state(parent, StateKey.TOKEN_BUDGET_TURN_COST, round(turn_cost, 6))
                turn_cap = effective_turn_cap(parent)
                if turn_cap > 0:
                    limited = bool(_read_state(parent, StateKey.TOKEN_BUDGET_TURN_LIMITED, False))
                    if turn_used >= turn_cap:
                        if not limited:
                            _write_state(parent, StateKey.TOKEN_BUDGET_TURN_LIMITED, True)
                            _notify(
                                parent,
                                BUDGET_LIMITED_EVENT,
                                {
                                    "scope": "turn",
                                    "used": used,
                                    "cap": effective_cap(parent),
                                    "turn_used": turn_used,
                                    "turn_cap": turn_cap,
                                    "main_used": int(
                                        _read_state(parent, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 0)
                                        or 0
                                    ),
                                    "child_used": child_used,
                                },
                            )
                    else:
                        threshold = float(turn_cap) * float(MODEL_PRICING["budget_warn_threshold"])
                        key = (parent, turn_id)
                        if turn_used >= threshold and key not in _TURN_WARNED:
                            _TURN_WARNED.add(key)
                            _notify(
                                parent,
                                BUDGET_WARNING_EVENT,
                                {
                                    "scope": "turn",
                                    "used": used,
                                    "cap": effective_cap(parent),
                                    "turn_used": turn_used,
                                    "turn_cap": turn_cap,
                                    "main_used": int(
                                        _read_state(parent, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 0)
                                        or 0
                                    ),
                                    "child_used": child_used,
                                    "threshold": MODEL_PRICING["budget_warn_threshold"],
                                },
                            )

            cap = effective_cap(parent)
            if cap > 0:
                limited = bool(_read_state(parent, StateKey.TOKEN_BUDGET_LIMITED, False))
                if used >= cap:
                    if not limited:
                        _write_state(parent, StateKey.TOKEN_BUDGET_LIMITED, True)
                        _notify(parent, BUDGET_LIMITED_EVENT, {"used": used, "cap": cap})
                else:
                    threshold = float(cap) * float(MODEL_PRICING["budget_warn_threshold"])
                    if used >= threshold and parent not in _WARNED:
                        _WARNED.add(parent)
                        _notify(
                            parent,
                            BUDGET_WARNING_EVENT,
                            {
                                "scope": "session",
                                "used": used,
                                "cap": cap,
                                "threshold": MODEL_PRICING["budget_warn_threshold"],
                            },
                        )

            usd_cap = effective_usd_cap(parent)
            if usd_cap > 0:
                usd_limited = bool(_read_state(parent, StateKey.TOKEN_BUDGET_USD_LIMITED, False))
                if cost >= usd_cap:
                    if not usd_limited:
                        _write_state(parent, StateKey.TOKEN_BUDGET_USD_LIMITED, True)
                        _notify(
                            parent,
                            BUDGET_LIMITED_EVENT,
                            {"scope": "usd", "cost": round(cost, 6), "usd_cap": usd_cap},
                        )
                else:
                    threshold = float(usd_cap) * float(MODEL_PRICING["budget_warn_threshold"])
                    if cost >= threshold and parent not in _USD_WARNED:
                        _USD_WARNED.add(parent)
                        _notify(
                            parent,
                            BUDGET_WARNING_EVENT,
                            {
                                "scope": "usd",
                                "cost": round(cost, 6),
                                "usd_cap": usd_cap,
                                "threshold": MODEL_PRICING["budget_warn_threshold"],
                            },
                        )

        _record_first_model_usage(child_session_id, first_usage)

    @override
    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        terminal = self._pre_call(request.state)
        if terminal is not None:
            return terminal
        result = handler(request)
        self._post_call(request.state, result)
        return result

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        terminal = self._pre_call(request.state)
        if terminal is not None:
            return terminal
        result = await handler(request)
        self._post_call(request.state, result)
        return result
