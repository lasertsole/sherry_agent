"""Heartbeat staleness detection middleware.

Monitors agent progress via periodic heartbeat checks. If an agent
shows no progress (iteration count or current tool unchanged) for a
configurable number of heartbeat cycles, it is considered stale and
will be terminated.

Two thresholds control when a stale agent is killed:

* **Idle** (no tool running): tighter threshold — the agent is likely
  stuck on a slow or hung API call.
* **In-tool** (a tool is currently running): looser threshold — the
  agent may be running a legitimately long tool (terminal command,
  web fetch, large file read).

Progress detection
------------------
Every ``heartbeat_interval_minutes`` a background timer fires and
compares the agent's current ``(iteration_count, current_tool)`` pair
against the previously observed values.  If **either** has advanced the
stale counter is reset to zero; otherwise it increments by one.

State storage
-------------
All per-session state is kept in ``state_register_mem`` so it survives
across middleware hooks within the same turn.

Periodic scheduling
-------------------
Uses ``timer_call_register`` to schedule repeating heartbeat checks
on a dedicated background event loop, keeping the main agent loop
unblocked.
"""

import asyncio
from loguru import logger
from typing import Any, override
from collections.abc import Callable, Awaitable
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.errors import GraphInterrupt
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ExtendedModelResponse

from runtime import StateKey, state_register_mem, timer_call_register
from config.features import HEARTBEAT_STALENESS
from agent.middlewares.base import (
    BeforeAgentHooksMixin,
    AfterAgentHooksMixin,
    require_session_id,
)


# Bound to the feature registry (single source of truth); names preserved.
_HEARTBEAT_INTERVAL_MINUTES = HEARTBEAT_STALENESS["heartbeat_interval_minutes"]
_STALE_CYCLES_IDLE = HEARTBEAT_STALENESS["stale_cycles_idle"]
_STALE_CYCLES_IN_TOOL = HEARTBEAT_STALENESS["stale_cycles_in_tool"]

_STATE_KEY_ITER = StateKey.HEARTBEAT_ITER
_STATE_KEY_TOOL = StateKey.HEARTBEAT_TOOL
_STATE_KEY_STALE = StateKey.HEARTBEAT_STALE
_STATE_KEY_KILLED = StateKey.HEARTBEAT_KILLED
_STATE_KEY_SKIP = StateKey.HEARTBEAT_SKIP
_TIMER_NAME = "heartbeat_staleness_check"


class HeartbeatTimeoutError(RuntimeError):
    """Raised when heartbeat staleness threshold is exceeded (graceful termination)."""

    pass


def _consume_abandoned_tool_task(task: "asyncio.Task[Any]") -> None:
    """Consume/log a background tool task after a timeout or outer cancellation.

    A timed-out tool is deliberately left running (abandon mode), and an
    externally cancelled tool task is cancelled by the wrapper. Either way no
    caller awaits the task any more, so its exception must be retrieved here to
    avoid asyncio's "Task exception was never retrieved" warning.
    """
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is None:
        return
    if isinstance(exc, GraphInterrupt):
        logger.debug("HeartbeatStaleness: abandoned tool task paused/interrupted")
        return
    logger.warning(
        "HeartbeatStaleness: abandoned tool task failed ({}): {}",
        type(exc).__name__,
        exc,
    )


class HeartbeatStaleness(BeforeAgentHooksMixin, AfterAgentHooksMixin, AgentMiddleware):
    """Detect and terminate agents that make no progress.

    Parameters
    ----------
    heartbeat_interval_minutes : int
        Minutes between heartbeat checks (1–60).  Default **1**.
    stale_cycles_idle : int
        Consecutive stale cycles before killing an idle agent.  Default **7**
        (7 × 1 min = 7 min idle tolerance).
    stale_cycles_in_tool : int
        Consecutive stale cycles before killing an agent that appears stuck
        inside a tool call.  Default **20** (20 × 1 min = 20 min in-tool
        tolerance).
    """

    def __init__(
        self,
        heartbeat_interval_minutes: int = _HEARTBEAT_INTERVAL_MINUTES,
        stale_cycles_idle: int = _STALE_CYCLES_IDLE,
        stale_cycles_in_tool: int = _STALE_CYCLES_IN_TOOL,
    ):
        super().__init__()
        self.heartbeat_interval_minutes = heartbeat_interval_minutes
        self.stale_cycles_idle = stale_cycles_idle
        self.stale_cycles_in_tool = stale_cycles_in_tool

    def _sid(self, state: AgentState) -> str:
        return require_session_id(state, "HeartbeatStaleness: session_id is required")

    def _is_killed(self, session_id: str) -> bool:
        return state_register_mem.get_state(session_id, _STATE_KEY_KILLED, False)

    def _check_progress(self, session_id: str) -> None:
        """Heartbeat callback: compare current state with last observed state."""
        if self._is_killed(session_id):
            return

        # A skip_heartbeat tool parks the graph waiting for human input; the
        # unchanged (iter, tool) pair during that wait is not a stall.
        if state_register_mem.get_state(session_id, _STATE_KEY_SKIP, False):
            logger.debug(
                "[HeartbeatStaleness] session={} heartbeat_skip=True, "
                "skipping progress check (tool waiting for human input)",
                session_id,
            )
            return

        current_iter: int = state_register_mem.get_state(session_id, _STATE_KEY_ITER, 0)
        current_tool: str | None = state_register_mem.get_state(session_id, _STATE_KEY_TOOL, None)

        last_iter: int = state_register_mem.get_state(session_id, StateKey.HEARTBEAT_LAST_ITER, 0)
        last_tool: str | None = state_register_mem.get_state(
            session_id, StateKey.HEARTBEAT_LAST_TOOL, None
        )

        iter_advanced = current_iter > last_iter
        tool_changed = current_tool != last_tool

        if iter_advanced or tool_changed:
            state_register_mem.set_state(session_id, StateKey.HEARTBEAT_LAST_ITER, current_iter)
            state_register_mem.set_state(session_id, StateKey.HEARTBEAT_LAST_TOOL, current_tool)
            state_register_mem.set_state(session_id, _STATE_KEY_STALE, 0)
            logger.debug(
                "[HeartbeatStaleness] session={} progress detected (iter={}, tool={}), stale reset",
                session_id,
                current_iter,
                current_tool,
            )
        else:
            stale: int = state_register_mem.get_state(session_id, _STATE_KEY_STALE, 0) + 1
            state_register_mem.set_state(session_id, _STATE_KEY_STALE, stale)

            stale_limit = self.stale_cycles_in_tool if current_tool else self.stale_cycles_idle
            limit_seconds = stale_limit * self.heartbeat_interval_minutes * 60

            if stale >= stale_limit:
                logger.warning(
                    "[HeartbeatStaleness] session={} appears stale "
                    "(no progress for {} cycles / ~{}s, tool={}) — marking killed",
                    session_id,
                    stale,
                    limit_seconds,
                    current_tool or "<none>",
                )
                state_register_mem.set_state(session_id, _STATE_KEY_KILLED, True)
                # Nothing left to monitor once the session is killed. An
                # aborted turn (provider circuit-breaker, cancellation) can
                # skip after_agent, so the repeating timer would otherwise
                # fire forever and keep the host process alive. Self-release
                # makes the timer one-shot-on-kill for every caller.
                self._stop_heartbeat(session_id)
            else:
                logger.debug(
                    "[HeartbeatStaleness] session={} stale count={}/{} (tool={})",
                    session_id,
                    stale,
                    stale_limit,
                    current_tool or "<none>",
                )

    def _start_heartbeat(self, session_id: str) -> None:
        started = timer_call_register.register(
            session_id=session_id,
            name=_TIMER_NAME,
            callback=self._check_progress,
            args={"session_id": session_id},
            minutes=self.heartbeat_interval_minutes,
            execute_now=True,
        )
        if started:
            logger.debug(
                "[HeartbeatStaleness] started heartbeat for session={} "
                "(interval={}min, idle_cycles={}, tool_cycles={})",
                session_id,
                self.heartbeat_interval_minutes,
                self.stale_cycles_idle,
                self.stale_cycles_in_tool,
            )
        else:
            logger.debug(
                "[HeartbeatStaleness] heartbeat already running for session={} (re-armed)",
                session_id,
            )

    def _stop_heartbeat(self, session_id: str) -> None:
        timer_call_register.unregister(session_id, _TIMER_NAME)
        logger.debug("[HeartbeatStaleness] stopped heartbeat for session={}", session_id)

    def _before_agent_impl(self, state: AgentState) -> None:
        session_id = self._sid(state)
        state_register_mem.set_state(session_id, _STATE_KEY_ITER, 0)
        state_register_mem.set_state(session_id, _STATE_KEY_TOOL, None)
        state_register_mem.set_state(session_id, _STATE_KEY_STALE, 0)
        state_register_mem.set_state(session_id, _STATE_KEY_KILLED, False)
        state_register_mem.set_state(session_id, _STATE_KEY_SKIP, False)
        state_register_mem.set_state(session_id, StateKey.HEARTBEAT_LAST_ITER, 0)
        state_register_mem.set_state(session_id, StateKey.HEARTBEAT_LAST_TOOL, None)
        self._start_heartbeat(session_id)

    def _after_agent_impl(self, state: AgentState) -> None:
        session_id = self._sid(state)
        self._stop_heartbeat(session_id)

    def _wrap_model_call_impl(self, request: ModelRequest) -> AIMessage | None:
        session_id = self._sid(request.state)

        if self._is_killed(session_id):
            stale_limit = self.stale_cycles_idle
            tolerance_seconds = stale_limit * self.heartbeat_interval_minutes * 60
            logger.warning(
                "[HeartbeatStaleness] session={} killed — raising HeartbeatTimeoutError",
                session_id,
            )
            raise HeartbeatTimeoutError(
                f"Heartbeat staleness timeout exceeded "
                f"(~{tolerance_seconds}s idle, "
                f"~{self.stale_cycles_in_tool * self.heartbeat_interval_minutes * 60}s in-tool). "
                "The agent must stop here."
            )

        current_iter: int = state_register_mem.get_state(session_id, _STATE_KEY_ITER, 0)
        state_register_mem.set_state(session_id, _STATE_KEY_ITER, current_iter + 1)

        return None

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse | AIMessage | ExtendedModelResponse:
        logger.bind(middleware=type(self).__name__).debug("wrap_model_call hook fired")
        terminal = self._wrap_model_call_impl(request)
        if terminal is not None:
            return terminal
        return handler(request)

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | AIMessage | ExtendedModelResponse:
        logger.bind(middleware=type(self).__name__).debug("awrap_model_call hook fired")
        terminal = self._wrap_model_call_impl(request)
        if terminal is not None:
            return terminal
        return await handler(request)

    def _wrap_tool_call_impl(self, request: ToolCallRequest) -> ToolMessage | None:
        session_id = self._sid(request.state)

        if self._is_killed(session_id):
            tool_name: str = request.tool_call.get("name", "unknown")
            logger.warning(
                "[HeartbeatStaleness] session={} killed during tool call [{}] — raising HeartbeatTimeoutError",
                session_id,
                tool_name,
            )
            raise HeartbeatTimeoutError(
                f"Tool [{tool_name}] skipped — heartbeat staleness timeout exceeded. "
                "No further actions can be taken."
            )

        tool_name = request.tool_call.get("name", "unknown")

        # Same request.tool.metadata access pattern as ToolGuardrails._is_idempotent.
        # Interrupt-based tools (e.g. the
        # question tool) suspend the graph inside the tool, so the after-tool hook
        # never runs until resume — track that via the skip key instead of the
        # current-tool key.
        tool = getattr(request, "tool", None)
        metadata = getattr(tool, "metadata", None)
        if self._is_skip_heartbeat(metadata, request.tool_call):
            state_register_mem.set_state(session_id, _STATE_KEY_SKIP, True)
            action = (request.tool_call.get("args") or {}).get("action", "")
            logger.debug(
                "[HeartbeatStaleness] session={} tool=[{}] action=[{}] skip_heartbeat=True, "
                "bypassing heartbeat tracking",
                session_id,
                tool_name,
                action,
            )
            return None

        state_register_mem.set_state(session_id, _STATE_KEY_TOOL, tool_name)

        return None

    @staticmethod
    def _is_skip_heartbeat(metadata: Any, tool_call: Any) -> bool:
        if not isinstance(metadata, dict):
            return False
        if metadata.get("skip_heartbeat", False):
            return True
        actions = metadata.get("skip_heartbeat_actions")
        if not actions:
            return False
        args = tool_call.get("args") if isinstance(tool_call, dict) else None
        action = args.get("action") if isinstance(args, dict) else None
        return bool(action) and action in actions

    def _after_tool_call_impl(self, request: ToolCallRequest) -> None:
        session_id = self._sid(request.state)
        state_register_mem.set_state(session_id, _STATE_KEY_TOOL, None)
        state_register_mem.set_state(session_id, _STATE_KEY_SKIP, False)

    @staticmethod
    def _reset_after_tool_timeout(session_id: str) -> None:
        """Clear turn state after a tool hard-timeout (agent must continue)."""
        state_register_mem.set_state(session_id, _STATE_KEY_TOOL, None)
        state_register_mem.set_state(session_id, _STATE_KEY_SKIP, False)
        state_register_mem.set_state(session_id, _STATE_KEY_KILLED, False)
        state_register_mem.set_state(session_id, _STATE_KEY_STALE, 0)

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        logger.bind(middleware=type(self).__name__).debug("wrap_tool_call hook fired")
        terminal = self._wrap_tool_call_impl(request)
        if terminal is not None:
            return terminal
        result = handler(request)
        self._after_tool_call_impl(request)
        return result

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        logger.bind(middleware=type(self).__name__).debug("awrap_tool_call hook fired")
        terminal = self._wrap_tool_call_impl(request)
        if terminal is not None:
            return terminal

        session_id = self._sid(request.state)
        tool_name = str(request.tool_call.get("name", "unknown"))
        tool = getattr(request, "tool", None)
        metadata = getattr(tool, "metadata", None)
        is_skip = self._is_skip_heartbeat(metadata, request.tool_call) or bool(
            state_register_mem.get_state(session_id, _STATE_KEY_SKIP, False)
        )
        if is_skip:
            # skip_heartbeat tools trust their own timeout (wait_all dynamic
            # deadline / sessions_yield depth ladder / question suspension).
            result = await handler(request)
            self._after_tool_call_impl(request)
            return result

        timeout = float(self.stale_cycles_in_tool) * float(self.heartbeat_interval_minutes) * 60.0
        try:
            task = asyncio.ensure_future(handler(request))
        except BaseException:
            state_register_mem.set_state(session_id, _STATE_KEY_TOOL, None)
            raise
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout)
        except asyncio.CancelledError:
            # Outer cancellation (user stop, subagent timeout/kill, shutdown)
            # must still cancel the tool; only the timeout path abandons it.
            if not task.done():
                task.cancel()
            task.add_done_callback(_consume_abandoned_tool_task)
            raise

        if task in done:
            try:
                result = task.result()
            except BaseException:
                state_register_mem.set_state(session_id, _STATE_KEY_TOOL, None)
                raise
            self._after_tool_call_impl(request)
            return result

        logger.warning(
            "[HeartbeatStaleness] tool [{}] timed out after {}s — returning error, "
            "agent continues (task abandoned in background)",
            tool_name,
            timeout,
        )
        # A heartbeat tick may have set KILLED at roughly the same time; clear
        # it so the agent can process this error ToolMessage and continue.
        self._reset_after_tool_timeout(session_id)
        task.add_done_callback(_consume_abandoned_tool_task)
        return ToolMessage(
            content=(
                f"Tool timed out after {int(timeout)} seconds. The operation may still "
                "be running in the background. Try a different approach or simplify "
                "the command."
            ),
            tool_call_id=str(request.tool_call.get("id", "")),
            name=tool_name,
            status="error",
        )
