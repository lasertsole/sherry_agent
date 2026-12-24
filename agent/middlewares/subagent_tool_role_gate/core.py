"""Runtime role gate: enforce EXECUTOR / EXPLORE tool access by tool metadata.

Tools declare ``metadata["subagent_roles"]`` (default: both modes). The child
agent registers the full shared tool face for prefix-cache parity, so this gate
turns the mode difference into an execution-time refusal instead of a
registration-time filter.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from loguru import logger

from runtime import StateKey, state_register_db, state_register_mem

_DEFAULT_ALLOWED = ("executor", "explore")


def _session_id(request: ToolCallRequest) -> str:
    state = getattr(request, "state", None)
    session_id = state.get("session_id") if isinstance(state, dict) else None
    return session_id if isinstance(session_id, str) else ""


def _read_current_role(request: ToolCallRequest) -> str | None:
    """Current child run's functional mode (mem hot tier -> durable fallback)."""
    session_id = _session_id(request)
    if not session_id:
        return None
    value = state_register_mem.get_state(session_id, StateKey.FUNCTIONAL_ROLE, None)
    if not value:
        try:
            value = state_register_db.get_state(session_id, StateKey.FUNCTIONAL_ROLE, None)
        except Exception:  # noqa: BLE001 - gate fails open on a read fault
            logger.debug("SubagentToolRoleGate: role DB read failed", exc_info=True)
            value = None
        if value:
            state_register_mem.set_state(session_id, StateKey.FUNCTIONAL_ROLE, value)
    if not value:
        return None
    from agent.tools.subagent.types.functional_role import migrate_role_name

    normalized = migrate_role_name(str(value))
    return normalized if normalized in _DEFAULT_ALLOWED else None


class SubagentToolRoleGate(AgentMiddleware):
    """Refuse tools whose ``metadata["subagent_roles"]`` excludes the current mode."""

    @staticmethod
    def _tool_name(request: ToolCallRequest) -> str:
        return str(
            (request.tool_call or {}).get("name")
            or getattr(getattr(request, "tool", None), "name", "")
            or "unknown"
        )

    def _gate(self, request: ToolCallRequest) -> ToolMessage | None:
        role = _read_current_role(request)
        if not role:
            return None  # no active mode (main / state-less caller): fail-open
        tool = getattr(request, "tool", None)
        metadata = getattr(tool, "metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        allowed = metadata.get("subagent_roles") or _DEFAULT_ALLOWED
        if not isinstance(allowed, (list, tuple, set, frozenset)):
            allowed = _DEFAULT_ALLOWED
        allowed_list = [str(item).lower() for item in allowed]
        name = self._tool_name(request)
        if role not in allowed_list:
            logger.info(
                "SubagentToolRoleGate blocked {} in {} mode (allowed={})",
                name,
                role,
                allowed_list,
            )
            return ToolMessage(
                content=(
                    f"Current mode: {role.upper()}. Tool '{name}' is not available in this mode.\n"
                    f"Tool roles: {', '.join(allowed_list)}\n"
                    "Request the parent agent to switch to EXECUTOR mode to use this tool."
                ),
                tool_call_id=request.tool_call.get("id", ""),
                name=name,
                status="error",
            )
        args = (request.tool_call or {}).get("args") or {}
        if role == "explore" and name in ("lsp_rename", "lsp_format"):
            if name == "lsp_rename":
                blocked = args.get("dry_run", True) is False
            else:
                blocked = args.get("write", False) is True
            if blocked:
                return ToolMessage(
                    content=(
                        f"Current mode: EXPLORE (read-only). Tool '{name}' write mode is not available. "
                        "Use preview parameters (lsp_rename: dry_run=True; lsp_format: write=False)."
                    ),
                    tool_call_id=request.tool_call.get("id", ""),
                    name=name,
                    status="error",
                )
        return None

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        blocked = self._gate(request)
        if blocked is not None:
            return blocked
        return handler(request)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        blocked = self._gate(request)
        if blocked is not None:
            return blocked
        return await handler(request)
