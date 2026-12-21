"""Per-turn model-call budget for an agent.

Each agent instance holds an :class:`IterationBudget`;
the cap comes from ``max_iterations`` (default 50). One unit is charged per
MODEL call (the call that produces an AIMessage); a tool-call pair costs one
unit total because its ToolMessage result is free.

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

from runtime import StateKey, state_register_db, state_register_mem
from config.features import ITERATION_BUDGET

from agent.middlewares.base import BeforeAgentHooksMixin, require_session_id
from agent.middlewares.subagent_completion_drain.core import _is_internal_completion


_MISSING = object()


class IterationBudget(BeforeAgentHooksMixin, AgentMiddleware):
    """Enforce a hard cap on model-call iterations per turn and per run.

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
        Maximum number of model calls allowed in a single turn. Default **50**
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
    _RUN_USED_KEY = StateKey.RUN_ITER_USED
    _RUN_CAP_KEY = StateKey.RUN_ITER_CAP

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

    @staticmethod
    def _read_run_state(session_id: str, key: str, default: int) -> int:
        """Read a run-level counter (mem hot tier, DB fallback after restart)."""
        value = state_register_mem.get_state(session_id, key, _MISSING)
        if value is not _MISSING and value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return default
        try:
            value = state_register_db.get_state(session_id, key, None)
        except Exception:  # noqa: BLE001 - a read failure means absent/unlimited
            logger.debug("IterationBudget: run-state DB read failed for {}", key, exc_info=True)
            value = None
        if value is None:
            value = default
        try:
            resolved = int(value)
        except (TypeError, ValueError):
            resolved = default
        # Cache the resolved value in the hot tier (also caches the 0/unlimited
        # default so main/non-flow sessions never touch the DB again).
        state_register_mem.set_state(session_id, key, resolved)
        return resolved

    @staticmethod
    def _write_run_used(session_id: str, used: int) -> None:
        """Dual-write the cumulative run counter (mem hot tier + DB durability)."""
        state_register_mem.set_state(session_id, StateKey.RUN_ITER_USED, used)
        try:
            state_register_db.set_state(session_id, StateKey.RUN_ITER_USED, used)
        except Exception:  # noqa: BLE001 - counter durability is best-effort
            logger.debug("IterationBudget: run-state DB write failed", exc_info=True)

    def _run_cap(self, session_id: str) -> int:
        return self._read_run_state(session_id, self._RUN_CAP_KEY, 0)

    def _run_used(self, session_id: str) -> int:
        return self._read_run_state(session_id, self._RUN_USED_KEY, 0)

    def _run_exhausted(self, session_id: str) -> bool:
        cap = self._run_cap(session_id)
        return cap > 0 and self._run_used(session_id) > cap

    def _consume(self, session_id: str) -> bool:
        logger.debug("[IB_TRACE] _consume enter session_id={}", session_id)
        cap = self._turn_cap(session_id)
        used: int = state_register_mem.get_state(session_id, self._USED_KEY, 0)
        run_cap = self._run_cap(session_id)
        run_used = self._run_used(session_id) if run_cap > 0 else 0
        if run_cap > 0 and run_used >= run_cap:
            if run_used == run_cap:
                # Record the blocked ATTEMPT as cap+1 so the goal loop can tell
                # "the last allowed call succeeded" (used == cap) from "the next
                # call was refused by the run budget" (used > cap).
                self._write_run_used(session_id, run_cap + 1)
            logger.warning(
                "IterationBudget: run budget exhausted for session {} (used={}, cap={})",
                session_id,
                max(run_used, run_cap + 1),
                run_cap,
            )
            return False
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
        if run_cap > 0:
            self._write_run_used(session_id, run_used + 1)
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
        cap = self._resolve_cap(session_id)
        state_register_mem.set_state(session_id, self._BUDGET_KEY, cap)
        state_register_mem.set_state(session_id, self._USED_KEY, 0)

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
            if self._run_exhausted(session_id):
                cap = self._run_cap(session_id)
                used = self._run_used(session_id)
                logger.warning(
                    "IterationBudget run budget exhausted for session {} (used={}, cap={}). "
                    "Returning terminal message instead of calling model.",
                    session_id,
                    used,
                    cap,
                )
                return AIMessage(
                    content=(
                        f"The run iteration budget ({used}/{cap}) has been exhausted. "
                        "I must stop here. Please summarize what has been accomplished "
                        "and what remains to be done."
                    )
                )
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
