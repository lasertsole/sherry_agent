"""Grep gate: refuse shell grep while ripgrep is available (BOTH chains).

When ripgrep resolves and is usable, any terminal call that invokes
grep/egrep/fgrep - including inside a longer compound command, a pipeline, a
subshell, ``xargs grep`` or ``find -exec grep`` - is refused BEFORE execution
and the returned error tells the agent to use ``rg`` instead. When ripgrep is
unavailable, the gate degrades to pass-through so grep still works. If a
terminal run reports that ``rg`` is missing, the gate goes quiet for this
middleware instance so later grep calls degrade instead of deadlocking.

The class name ``SubagentGrepNudge`` is kept for middleware-order/config
compatibility even though the behaviour is now a block, not an advisory hint.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from loguru import logger

from agent.trajectory_events import record_trajectory_event
from config.features.agent_side.subagent_grep_nudge import SUBAGENT_GREP_NUDGE

from agent.tools.pub_base.grep_detect import grep_search_segments


class SubagentGrepNudge(AgentMiddleware):
    """Block shell grep while ripgrep is usable; degrade to grep when it is not.

    Both the main chain (``include_code_intel=False``) and child chains
    (``include_code_intel=True``) use the SAME block contract: a grep command is
    refused with an error ToolMessage naming the ``rg`` invocation to use. The
    ``include_code_intel``/``code_intel_available`` arguments are retained for
    constructor compatibility; the gate no longer suggests code-intel tools.
    """

    def __init__(
        self, *, code_intel_available: bool = True, include_code_intel: bool = True
    ) -> None:
        super().__init__()
        self._enabled = bool(SUBAGENT_GREP_NUDGE["enabled"])
        self._include_code_intel = bool(include_code_intel)
        self._role_ok = bool(code_intel_available)
        #: In-memory only: None=unprobed; False=degraded to pass-through.
        self._ready: bool | None = None
        self._blocks = 0

    def _is_ready(self) -> bool:
        if self._ready is None:
            self._ready = self._ripgrep_ready()
        return self._ready

    @staticmethod
    def _ripgrep_ready() -> bool:
        """True when a usable ripgrep invocation resolves."""
        return _rg_invocation() is not None

    @staticmethod
    def _commands_text(args: dict[str, Any]) -> str:
        commands = args.get("commands", "")
        if isinstance(commands, list):
            return " && ".join(str(c) for c in commands)
        return str(commands)

    def _blocked_response(
        self, request: ToolCallRequest, command_text: str, segments: list[str]
    ) -> ToolMessage:
        segment = segments[0][:240]
        command = _rg_invocation() or "rg"
        content = (
            "Error: terminal `grep` is blocked because ripgrep (`rg`) is available. "
            f"Detected: `{segment}`. Re-run the search with `rg` instead, e.g. "
            f'`{command} -n "<pattern>" <path>` (use `-g "*.py"` for globs). '
            "Replace every grep/egrep/fgrep in the command with rg; do not retry grep."
        )
        self._blocks += 1
        call_id = str(request.tool_call.get("id", "") or "")
        session_id = str((request.state or {}).get("session_id") or "")
        logger.info(
            "SubagentGrepNudge: blocked grep command ({} segment(s)) for session {}",
            len(segments),
            session_id,
        )
        record_trajectory_event(
            session_id,
            "interception",
            {
                "kind": "grep_blocked",
                "matched_pattern": "grep_detect",
                "command_snippet": command_text[:200],
                "segments": len(segments),
                "block_index": self._blocks,
                "segment": segment,
            },
        )
        return ToolMessage(
            content=content,
            tool_call_id=call_id,
            name="terminal",
            status="error",
        )

    def _degrade_if_rg_missing(self, response: Any) -> None:
        text = _first_text(response)
        if text and _rg_missing(text):
            self._ready = False
            logger.info(
                "SubagentGrepNudge: rg is missing in the terminal environment; "
                "degrading to pass-through for this session"
            )

    def _gate(self, request: ToolCallRequest) -> ToolMessage | None:
        if not self._enabled or not self._is_ready():
            return None
        name = str(request.tool_call.get("name") or "")
        if name != "terminal":
            return None
        command_text = self._commands_text(request.tool_call.get("args", {}) or {})
        segments = grep_search_segments(command_text)
        if not segments:
            return None
        return self._blocked_response(request, command_text, segments)

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        blocked = self._gate(request)
        if blocked is not None:
            return blocked
        response = handler(request)
        if self._enabled and str(request.tool_call.get("name") or "") == "terminal":
            self._degrade_if_rg_missing(response)
        return response

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        blocked = self._gate(request)
        if blocked is not None:
            return blocked
        response = await handler(request)
        if self._enabled and str(request.tool_call.get("name") or "") == "terminal":
            self._degrade_if_rg_missing(response)
        return response


def _first_text(value: Any) -> str:
    """Get the string content of the first ToolMessage in a response."""
    if isinstance(value, ToolMessage):
        return value.content if isinstance(value.content, str) else ""
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_text(item)
            if text:
                return text
    if isinstance(value, Command):
        update = value.update
        if isinstance(update, dict) and update.get("messages") is not None:
            return _first_text(update["messages"])
        if isinstance(update, list):
            return _first_text(update)
    return ""


def _rg_invocation() -> str | None:
    """The ``rg`` token a block message should quote (``rg`` or resolved path)."""
    import os
    import shutil

    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        resolved = resolve_rg()
    except Exception:  # noqa: BLE001 - a probe failure means "no gate", never a crash
        return None
    if not resolved:
        return None
    which = shutil.which("rg")
    if which:
        try:
            if os.path.samefile(which, resolved):
                return "rg"
        except OSError:
            pass
    return str(resolved)


_RG_MISSING_MARKERS = (
    "rg: command not found",  # bash/sh
    "command not found: rg",  # zsh
    'unknown command: "rg"',  # fish
    "unknown command: rg",
    "'rg' is not recognized",  # PowerShell
)


def _rg_missing(text: str) -> bool:
    """True when a terminal result proves ``rg`` is not installed in that shell."""
    lowered = text.lower()
    return any(marker in lowered for marker in _RG_MISSING_MARKERS)


__all__ = ["SubagentGrepNudge"]
