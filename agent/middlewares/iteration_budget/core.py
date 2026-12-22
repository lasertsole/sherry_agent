"""Per-turn model-call budget for an agent.

Each agent instance holds an :class:`IterationBudget`;
the cap comes from ``max_iterations`` (the built-in default is 120; the main
and child chains pass their own role ceilings). One unit is charged per MODEL
call (the call that produces an AIMessage); a tool-call pair costs one unit
total because its ToolMessage result is free.

A normal turn resets the per-turn counter in ``before_agent``. Continuation
turns (goal-loop CONTINUE/DRIFTED and steer) set ``CONTINUATION_TURN`` so the
counter keeps accumulating; goal-loop continuations may also boost the cap
through ``try_continuation_boost``.

When the budget is exhausted the middleware returns a terminal
``AIMessage`` instead of calling the model, forcing the conversation to
a graceful stop.
"""

from __future__ import annotations

from loguru import logger
from langgraph.typing import ContextT
from typing import override
from collections.abc import Callable, Awaitable
from langchain_core.messages import AIMessage
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import (
    ResponseT,
    ModelRequest,
    ModelResponse,
    ExtendedModelResponse,
)

from runtime import StateKey, state_register_mem
from config.features import ITERATION_BUDGET

from agent.middlewares.base import BeforeAgentHooksMixin, require_session_id
from agent.middlewares.subagent_completion_drain.core import _is_internal_completion

# Keep the original alias so try_continuation_boost can honor either a
# core-module monkeypatch or a runtime-module monkeypatch (goal-loop tests).
_ORIGINAL_STATE_MEM = state_register_mem


class IterationBudget(BeforeAgentHooksMixin, AgentMiddleware):
    """Enforce a hard per-turn model-call cap, cumulative across continuations.

    One unit is charged per MODEL call (the call that produces an AIMessage),
    never per stored message. A tool-call pair therefore costs exactly one
    unit: the AIMessage carrying the call, while its ToolMessage result is
    free. System reminders, HumanMessages (including queue/continuation
    carriers) and SystemMessages never charge the counter on their own — they
    are simply part of the prompt the next model call sees.

    The budget counter is stored in ``state_register_mem`` under the key
    ``iteration_budget`` so that it survives across middleware hooks within the
    same turn but is cheap to reset between turns via ``abefore_agent``.

    Parameters
    ----------
    max_iterations : int
        Maximum number of model calls allowed in a single turn. Default **120**
        (the built-in fallback; the main and child chains pass their own).
    cap_resolver : Callable[[str], int] | None
        Optional per-session ceiling resolver (Preset Roles → Advanced's iteration
        limit). ``before_agent`` asks it for the turn's cap and stores that
        value beside the counter, so one process-level middleware instance can
        serve sessions with different limits; the constructor's static
        ``max_iterations`` remains the fallback for a resolver miss or error.
    floor : int
        Minimum accepted cap. The constructor value, the resolver result and a
        stored per-turn cap below this are raised to the floor, so a stale
        setting cannot undercut the role's default budget. Default ``1`` keeps
        standalone uses (tests / forks) compatible.
    """

    _BUDGET_KEY = StateKey.ITERATION_BUDGET
    _USED_KEY = StateKey.ITERATION_BUDGET_USED

    def __init__(
        self,
        max_iterations: int = ITERATION_BUDGET["default_max_iterations"],
        cap_resolver: Callable[[str], int] | None = None,
        *,
        floor: int = 1,
    ):
        super().__init__()
        self._floor = max(1, int(floor))
        try:
            static_cap = int(max_iterations)
        except (TypeError, ValueError):
            static_cap = self._floor
        if static_cap < self._floor:
            logger.warning(
                "IterationBudget: max_iterations={} < floor={}; clamped to floor",
                max_iterations,
                self._floor,
            )
            static_cap = self._floor
        self.max_iterations = static_cap
        self._cap_resolver = cap_resolver

    def _resolve_cap(self, session_id: str) -> int:
        """This turn's ceiling: the resolver's value, else the static default."""
        if self._cap_resolver is None:
            return self.max_iterations
        try:
            resolved = int(self._cap_resolver(session_id))
        except Exception:  # noqa: BLE001 - a settings read must not stop a turn
            logger.warning(
                "IterationBudget: cap resolution failed for session {}; keeping {}",
                session_id,
                self.max_iterations,
            )
            return self.max_iterations
        if resolved < self._floor:
            logger.warning(
                "IterationBudget: resolved cap {} < floor {} for session {}; clamped",
                resolved,
                self._floor,
                session_id,
            )
            return self._floor
        return resolved

    def _turn_cap(self, session_id: str) -> int:
        """The cap ``before_agent`` stored for the current turn."""
        value = state_register_mem.get_state(session_id, self._BUDGET_KEY, self.max_iterations)
        if isinstance(value, int) and value >= self._floor:
            return value
        return self.max_iterations

    def _get_session_id(self, state: AgentState) -> str:
        return require_session_id(state, "IterationBudget: session_id is required")

    def _consume(self, session_id: str) -> bool:
        logger.debug("[IB_TRACE] _consume enter session_id={}", session_id)
        cap = self._turn_cap(session_id)
        used: int = state_register_mem.get_state(session_id, self._USED_KEY, 0)
        if used >= cap:
            logger.debug(
                "[IB_TRACE] _consume exhausted session_id={} used={} max={}",
                session_id,
                used,
                cap,
            )
            return False
        used += 1
        remaining = cap - used
        state_register_mem.set_state(session_id, self._USED_KEY, used)
        self._observe_model_call(session_id, used, cap)
        logger.debug(
            "session_id {} consume {} times, {} remaining before halt", session_id, used, remaining
        )
        logger.debug(
            "[IB_TRACE] _consume exit session_id={} used={} remaining={}",
            session_id,
            used,
            remaining,
        )
        return True

    @staticmethod
    def _observe_model_call(session_id: str, used: int, cap: int) -> None:
        """Notify the optional per-process model-call observer (fail-open)."""
        try:
            from runtime import hooks

            observe = hooks.resolve(hooks.MODEL_CALL_OBSERVED)
            if observe is not None:
                observe(session_id, used, cap)
        except Exception:  # noqa: BLE001 - observation must not break the budget
            logger.debug("IterationBudget: model-call observation failed", exc_info=True)

    def _remaining(self, session_id: str) -> int:
        cap = self._turn_cap(session_id)
        used: int = state_register_mem.get_state(session_id, self._USED_KEY, 0)
        return max(0, cap - used)

    def _before_agent_impl(self, state: AgentState) -> None:
        session_id = self._get_session_id(state)
        continuation = bool(
            state_register_mem.get_state(session_id, StateKey.CONTINUATION_TURN, False)
        )
        if continuation:
            # A continuation turn keeps the accumulated counter and any boosted
            # cap; only fill the cap if it was never initialized.
            current = state_register_mem.get_state(session_id, self._BUDGET_KEY, None)
            if not isinstance(current, int) or current < self._floor:
                state_register_mem.set_state(
                    session_id, self._BUDGET_KEY, self._resolve_cap(session_id)
                )
        else:
            state_register_mem.set_state(
                session_id, self._BUDGET_KEY, self._resolve_cap(session_id)
            )
            state_register_mem.set_state(session_id, self._USED_KEY, 0)
        state_register_mem.set_state(session_id, StateKey.CONTINUATION_TURN, False)

    def _wrap_model_call_impl(
        self,
        request: ModelRequest[ContextT],
    ) -> AIMessage | None:
        """Check budget and return terminal AIMessage if exhausted, or None to proceed."""
        # internal completion-notification turns are not paid iterations.
        if _is_internal_completion((request.state.get("messages") or [None])[-1]):
            return None
        session_id = self._get_session_id(request.state)

        if not self._consume(session_id):
            remaining = self._remaining(session_id)
            cap = self._turn_cap(session_id)
            logger.warning(
                "IterationBudget exhausted for session {} (remaining={}, max={}). "
                "Returning terminal message instead of calling model.",
                session_id,
                remaining,
                cap,
            )
            return AIMessage(
                content=(
                    f"The iteration budget ({cap}) has been exhausted. "
                    "I must stop here. Please summarize what has been accomplished "
                    "and what remains to be done."
                )
            )

        return None

    @override
    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        logger.bind(middleware=type(self).__name__).debug("wrap_model_call hook fired")
        session_id = self._get_session_id(request.state)
        logger.debug("[IB_TRACE] wrap_model_call enter session_id={}", session_id)
        terminal = self._wrap_model_call_impl(request)
        if terminal is not None:
            logger.debug(
                "[IB_TRACE] wrap_model_call terminal (budget exhausted) session_id={}", session_id
            )
            return terminal
        logger.debug("[IB_TRACE] wrap_model_call calling inner handler session_id={}", session_id)
        result = handler(request)
        logger.debug("[IB_TRACE] wrap_model_call inner handler returned session_id={}", session_id)
        return result

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        logger.bind(middleware=type(self).__name__).debug("awrap_model_call hook fired")
        terminal = self._wrap_model_call_impl(request)
        if terminal is not None:
            return terminal
        return await handler(request)


def _text_similarity(a: str, b: str) -> float:
    """Quick similarity check using stdlib SequenceMatcher (bounded to 2000 chars)."""
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a[:2000], b[:2000]).ratio()


def _boost_state_mem():
    """Resolve the active state register for boost reads/writes.

    Production has one object. Tests sometimes patch the runtime attribute
    (as the lifecycle tests do) and sometimes this module's global (as the
    middleware tests do); honor whichever was replaced.
    """
    import runtime

    runtime_mem = getattr(runtime, "state_register_mem", state_register_mem)
    if state_register_mem is _ORIGINAL_STATE_MEM and runtime_mem is not _ORIGINAL_STATE_MEM:
        return runtime_mem
    return state_register_mem


def try_continuation_boost(
    session_id: str,
    original_cap: int,
    last_result_text: str | None,
    prev_result_text: str | None,
) -> int | None:
    """Try to boost ITERATION_BUDGET on a goal-loop continuation turn.

    Checks ``remaining = current_cap - used <= original_cap * threshold`` on
    every continuation; only an actual boost consumes a boost slot. Additions
    decrease across slots: base -> ceil(2/3 base) -> ceil(1/3 base), capped at
    ``original_cap * cap_multiplier``. Returns the new cap when boosted, else
    None.
    """
    if original_cap <= 0:
        return None
    import math

    from config.features import SUBAGENT_INFRA

    ratio = float(SUBAGENT_INFRA.get("continuation_boost_ratio", 0.25))
    max_rounds = int(SUBAGENT_INFRA.get("continuation_boost_max_rounds", 3))
    cap_mult = float(SUBAGENT_INFRA.get("continuation_boost_cap_multiplier", 1.5))
    threshold = float(SUBAGENT_INFRA.get("continuation_boost_threshold", 0.50))
    repeat_threshold = float(SUBAGENT_INFRA.get("continuation_repeat_threshold", 0.80))
    repeat_min_chars = int(SUBAGENT_INFRA.get("continuation_repeat_min_chars", 200))

    mem = _boost_state_mem()
    used = int(mem.get_state(session_id, StateKey.ITERATION_BUDGET_USED, 0) or 0)
    current_cap = mem.get_state(session_id, StateKey.ITERATION_BUDGET, original_cap)
    if not isinstance(current_cap, int) or current_cap <= 0:
        current_cap = original_cap

    remaining = current_cap - used
    trigger_line = original_cap * threshold
    if remaining > trigger_line:
        return None

    boost_count = int(mem.get_state(session_id, StateKey.CONTINUATION_BOOST_COUNT, 0) or 0)
    if boost_count >= max_rounds:
        return None

    if (
        last_result_text
        and prev_result_text
        and len(last_result_text) >= repeat_min_chars
        and len(prev_result_text) >= repeat_min_chars
        and _text_similarity(last_result_text, prev_result_text) > repeat_threshold
    ):
        logger.warning("Continuation boost denied: result_text repeat detected")
        return None

    base = max(1, math.ceil(original_cap * ratio))
    multiplier = (max_rounds - boost_count) / max_rounds if max_rounds > 0 else 0
    addition = max(1, math.ceil(base * multiplier))
    total_additions = int(mem.get_state(session_id, StateKey.CONTINUATION_BOOST_TOTAL, 0) or 0)
    hard_ceiling = int(original_cap * cap_mult)
    new_cap = min(original_cap + total_additions + addition, hard_ceiling)
    if new_cap <= current_cap:
        return None

    mem.set_state(session_id, StateKey.ITERATION_BUDGET, new_cap)
    mem.set_state(session_id, StateKey.CONTINUATION_BOOST_COUNT, boost_count + 1)
    mem.set_state(session_id, StateKey.CONTINUATION_BOOST_TOTAL, total_additions + addition)
    logger.info(
        "Continuation boost #{}: +{} -> per-turn cap={} (ceiling={}, used={}, remaining={})",
        boost_count + 1,
        addition,
        new_cap,
        hard_ceiling,
        used,
        remaining,
    )
    return new_cap
