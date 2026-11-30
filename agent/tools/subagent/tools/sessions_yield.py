"""Tool for yielding the current turn, pausing until all child sub-agents complete."""

import asyncio
import time
from pydantic import BaseModel, Field
from langchain.tools import BaseTool
from loguru import logger

from config.features import SUBAGENT_INFRA
from ..registry import register_yield_event, remove_yield_event
from ..registry.queries import list_runs_for_requester
from ..spawn.privilege import resolve_caller_session_key
from ..types.registry import ExecutionStatus


class SessionsYieldSchema(BaseModel):
    reason: str | None = Field(
        default=None, description="Optional reason for yielding (e.g., 'waiting for subagents')."
    )
    timeout_seconds: float = Field(
        default=SUBAGENT_INFRA["sessions_yield_default_timeout_seconds"],
        description="Maximum seconds to wait for subagent results. Default 300 (5 min).",
    )


class SessionsYieldTool(BaseTool):
    """LLM tool: pause the current turn and auto-resume when all spawned sub-agents complete."""

    name: str = "sessions_yield"
    description: str = (
        "Pause your current turn and wait for all spawned subagents to complete. "
        "You will be automatically resumed when all subagent results have been delivered. "
        "Use after spawning subagents when you want to receive their results before continuing."
    )
    args_schema: type = SessionsYieldSchema

    session_id: str = ""

    def _run(self, **kwargs) -> str:
        raise NotImplementedError("Use async version")

    async def _arun(
        self,
        reason: str | None = None,
        timeout_seconds: float = SUBAGENT_INFRA["sessions_yield_default_timeout_seconds"],
    ) -> str:
        session_key = resolve_caller_session_key(self.session_id)
        logger.info("sessions_yield called: session={}, reason={}", session_key, reason)

        # Check for active child sub-agents (PENDING children queue in the lane)
        children = list_runs_for_requester(session_key)
        active = [
            c
            for c in children
            if c.execution.status
            in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING, ExecutionStatus.INTERRUPTED)
        ]

        if not active:
            return "No active subagents found. You can continue without waiting."

        # Register a yield event; the parent will be woken by announce/core.py wake_yield
        event = register_yield_event(session_key)

        started = time.monotonic()
        waiter = asyncio.ensure_future(event.wait())
        try:
            # Wait for the event to be set (triggered by announce/core.py
            # wake_yield). The wait is chunked so a long wait keeps reporting
            # progress instead of leaving the socket silent.
            while True:
                remaining = timeout_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    break
                done, _ = await asyncio.wait(
                    {waiter}, timeout=min(_YIELD_PROGRESS_INTERVAL_S, remaining)
                )
                if waiter in done:
                    return "All subagents have completed. Their results have been delivered to you."
                await _publish_yield_progress(
                    self.session_id, len(active), time.monotonic() - started
                )
            logger.warning(
                "sessions_yield timed out after {}s for session {}", timeout_seconds, session_key
            )
            return f"Yield timed out after {timeout_seconds}s. Some subagents may still be running. Use subagents_list to check."
        finally:
            waiter.cancel()
            remove_yield_event(session_key)


#: How often a parked turn reports progress to the session's live sockets.
#: The wait can legitimately last minutes (children run detached); a SILENT
#: socket made an external driver's 60 s idle timeout end the drive while the
#: agent was merely waiting (measured 2026-11-30: a 323 s reviewer wait).
_YIELD_PROGRESS_INTERVAL_S = 15.0


async def _publish_yield_progress(session_id: str, pending: int, waited_s: float) -> None:
    """Best-effort ``subagent_wait`` frame while the turn is parked on yield.

    The frame carries WHAT is being waited for (pending count + elapsed), not a
    bare ping: a liveness ping would mask a genuinely hung turn, while this tells
    the operator (and a driver) that progress is expected.
    """
    if not session_id:
        return
    from runtime import hooks

    broadcast = hooks.resolve(hooks.WS_PUSH)
    if broadcast is None:
        # Compatibility fallback for a process without the server assembly.
        try:
            from runtime.session.ws_push import broadcast_to_session as broadcast
        except ImportError:  # pragma: no cover - runtime always ships it
            return
    try:
        await broadcast(
            session_id,
            {
                "event": "subagent_wait",
                "session_id": session_id,
                "pending": pending,
                "waited_s": round(waited_s, 1),
            },
        )
    except Exception:  # noqa: BLE001 — a progress frame must never break the wait
        logger.debug("sessions_yield: progress frame failed", exc_info=True)


def build_sessions_yield_tool(session_id: str = "") -> BaseTool:
    """Build and return a sessions_yield tool instance."""
    tool = SessionsYieldTool(session_id=session_id)
    tool.handle_tool_error = True
    return tool
