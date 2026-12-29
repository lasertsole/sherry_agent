"""Tool for yielding the current turn, pausing until all child sub-agents complete."""

import asyncio
import time
from pydantic import BaseModel, Field
from langchain.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from loguru import logger

from config.features import SUBAGENT_INFRA
from ..registry import register_yield_event, remove_yield_event
from .yield_progress import (
    YIELD_PROGRESS_INTERVAL_S as _YIELD_PROGRESS_INTERVAL_S,
)
from .yield_progress import describe_pending_children as _describe_pending_children
from .yield_progress import publish_yield_progress as _publish_yield_progress
from ..registry.queries import list_runs_for_requester
from ..spawn.privilege import resolve_caller_session_key
from ..types.registry import ExecutionStatus


class SessionsYieldSchema(BaseModel):
    reason: str | None = Field(
        default=None, description="Optional reason for yielding (e.g., 'waiting for subagents')."
    )
    timeout_seconds: float = Field(
        default=SUBAGENT_INFRA["sessions_yield_default_timeout_seconds"],
        description=(
            "Maximum seconds to wait for subagent results. Default 300 (5 min); "
            "clamped to the current depth's child timeout."
        ),
    )


class SessionsYieldTool(BaseTool):
    """LLM tool: pause the current turn and auto-resume when all spawned sub-agents complete."""

    name: str = "sessions_yield"
    description: str = (
        "Pause your current turn and wait for all spawned subagents to complete. "
        "You will be automatically resumed when all subagent results have been delivered. "
        "Use after spawning subagents when you want to receive their results before continuing."
    )
    args_schema: ArgsSchema | None = SessionsYieldSchema

    session_id: str = ""

    def _run(self, **kwargs) -> str:
        raise NotImplementedError("Use async version")

    async def _arun(
        self,
        reason: str | None = None,
        timeout_seconds: float = SUBAGENT_INFRA["sessions_yield_default_timeout_seconds"],
    ) -> str:
        session_key = resolve_caller_session_key(self.session_id)
        from ..spawn.plan import resolve_run_timeout_for_requester

        max_child_timeout = resolve_run_timeout_for_requester(session_key)
        timeout_seconds = min(float(timeout_seconds), max_child_timeout)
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
                    self.session_id,
                    len(active),
                    time.monotonic() - started,
                    children=_describe_pending_children(active),
                )
            logger.warning(
                "sessions_yield timed out after {}s for session {}", timeout_seconds, session_key
            )
            return f"Yield timed out after {timeout_seconds}s. Some subagents may still be running. Use subagents_list to check."
        finally:
            waiter.cancel()
            remove_yield_event(session_key)


def build_sessions_yield_tool(session_id: str = "") -> BaseTool:
    """Build and return a sessions_yield tool instance."""
    tool = SessionsYieldTool(session_id=session_id)
    tool.handle_tool_error = True
    return tool
