"""SubagentGrepNudge: every shell text search in a child gets a code-intel hint.

The philosophy matches ExecutionAdvisorGate: advise, never block. The terminal
call runs as usual; a short hint is appended to the tool result — grep's path stays
open. Availability lives in an in-memory attribute (rebuilt on each spawn) and is
never persisted: if code-intel reports itself unavailable, this child goes silent;
the next spawn re-probes and restores hints once it is available again.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from loguru import logger

from agent.trajectory_events import record_trajectory_event
from config.features.agent_side.subagent_grep_nudge import SUBAGENT_GREP_NUDGE

from .availability import code_intel_ready, result_reports_unavailable
from .detect import CODE_INTEL_TOOL_NAMES, _scan_words, grep_search_segments


class SubagentGrepNudge(AgentMiddleware):
    """Advisory grep→dedicated-search hint, on BOTH chains.

    * child chains: the hint names the code-intel tools (explore/callers/...)
      and, when ripgrep resolves, ``search_files``.
    * the MAIN chain (``include_code_intel=False``): the hint names ONLY the
      command-line ``rg`` (terminal ``rg`` instead of ``grep``) — the main
      agent has no code-intel tools, and it runs shell searches itself. Gated
      on ripgrep being resolvable (on PATH, else its absolute resolved path).

    Advisory in both modes: the terminal call runs unchanged and the hint is
    appended to its result; grep is never blocked.
    """

    def __init__(
        self, *, code_intel_available: bool = True, include_code_intel: bool = True
    ) -> None:
        super().__init__()
        self._enabled = bool(SUBAGENT_GREP_NUDGE["enabled"])
        self._warn_on_rg = bool(SUBAGENT_GREP_NUDGE["warn_on_rg"])
        self._include_code_intel = bool(include_code_intel)
        self._role_ok = bool(code_intel_available) if include_code_intel else True
        #: In-memory only: None=unprobed; False=silent for this instance (never persisted).
        self._ready: bool | None = None
        self._nudges = 0

    def _is_ready(self) -> bool:
        if self._ready is None:
            if self._include_code_intel:
                self._ready = self._role_ok and code_intel_ready()
            else:
                self._ready = self._ripgrep_ready()
        return self._ready

    @staticmethod
    def _ripgrep_ready() -> bool:
        """The main-chain gate: is there a ripgrep binary to point shell searches at?"""
        return _rg_invocation() is not None

    @staticmethod
    def _commands_text(args: dict[str, Any]) -> str:
        commands = args.get("commands", "")
        if isinstance(commands, list):
            return " && ".join(str(c) for c in commands)
        return str(commands)

    def _apply(self, request: ToolCallRequest, response: Any) -> Any:
        if not self._enabled or not self._is_ready():
            return response
        name = str(request.tool_call.get("name", ""))
        if name in CODE_INTEL_TOOL_NAMES:
            # Runtime observation: tool reported unavailable → silence this child (in-memory).
            text = _first_text(response)
            if text and result_reports_unavailable(text):
                self._ready = False
                logger.info(
                    "SubagentGrepNudge: code-intel reported unavailable; "
                    "quiet for this child session"
                )
            return response
        if name != "terminal":
            return response
        # The host resolution that armed the hint says nothing about the shell
        # the terminal actually runs in (DeepSWE containers have no ripgrep).
        # One observed miss means the suggestion is not actionable here, so go
        # quiet instead of repeating it on every later grep.
        if not self._include_code_intel:
            text = _first_text(response)
            if text and _rg_missing(text):
                self._ready = False
                logger.info(
                    "SubagentGrepNudge: rg is missing in the terminal environment; "
                    "quiet for this session"
                )
                return response
        # ``warn_on_rg`` is a child-chain knob: there rg still deserves the
        # code-intel hint. The main chain's hint IS "use rg", so flagging an rg
        # call would tell the model to do what it just did (observed in DeepSWE:
        # the rg run right after the first nudge was answered with the hint,
        # and the next call fell back to grep).
        segments = grep_search_segments(
            self._commands_text(request.tool_call.get("args", {}) or {}),
            include_rg=self._warn_on_rg and self._include_code_intel,
        )
        if not segments:
            return response
        self._nudges += 1
        session_id = str((request.state or {}).get("session_id") or "")
        record_trajectory_event(
            session_id,
            "grep_nudged",
            {
                "segments": len(segments),
                "nudge_index": self._nudges,
                "segment": segments[0][:200],
            },
        )
        logger.debug("SubagentGrepNudge: hint appended for {}", segments[0][:120])
        # Return the result unchanged; only append a hint at the end — never blocking.
        return _append_tool_result_suffix(
            response, _nudge_suffix(segments[0], include_code_intel=self._include_code_intel)
        )

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        return self._apply(request, handler(request))

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        return self._apply(request, await handler(request))


_DEF_LIKE_RE = re.compile(r"\b(?:def|class|import|from)\b")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")


def _extract_pattern(segment: str) -> str:
    """Extract the pattern from a grep segment (-e value or first positional arg), best-effort."""
    words = _scan_words(segment) or []
    for i, word in enumerate(words):
        if word == "-e" and i + 1 < len(words):
            return words[i + 1].strip("'\"")
        if word.startswith("-e") and len(word) > 2:
            return word[2:].strip("'\"")
    for word in words[1:]:  # skip the grep command itself
        if not word.startswith("-"):
            return word.strip("'\"")
    return ""


def _rg_invocation() -> str | None:
    """The `rg` token the main-chain hint should quote.

    ``rg`` when the resolved binary is the one PATH resolves to (the normal
    case under ``uv run``), else the absolute resolved path (a server started
    from the venv interpreter without its bin on PATH). ``None`` when no
    ripgrep backend resolves at all — the hint is then suppressed.
    """
    import os
    import shutil

    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        resolved = resolve_rg()
    except Exception:  # noqa: BLE001 - a probe failure means "no hint", never a crash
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


def _nudge_suffix(segment: str, *, include_code_intel: bool = True) -> str:
    """Assemble a short hint based on the pattern shape (~4 lines fixed, never blocking).

    ``include_code_intel=False`` is the MAIN-chain wording: the main agent has no
    code-intel tools, so the hint names only the command-line ``rg`` (terminal
    ripgrep instead of shell grep), never ``search_files`` or code-intel tools.
    """
    if not include_code_intel:
        command = _rg_invocation()
        if not command:
            return ""
        return (
            "\n\n[search nudge] Shell text search detected; use ripgrep instead of grep:\n"
            f'- `{command} -n "<pattern>" <path>` — recursive, respects .gitignore '
            '(`-g "*.py"` to filter by glob)'
        )
    parts = [
        "\n\n[code-intel nudge] Shell text search detected; code-intelligence tools are available:"
    ]
    pattern = _extract_pattern(segment)
    if pattern and _DEF_LIKE_RE.search(pattern):
        parts.append('- `explore(query="<name>")` — definition + source + call paths')
    elif pattern and _IDENTIFIER_RE.fullmatch(pattern):
        parts.append(
            "- `explore(query=...)` / `callers(symbol=...)` / `callees(symbol=...)` "
            "— symbol lookup and call graphs"
        )
    else:
        parts.append("- `ast_grep_search(pattern=...)` — syntax-aware structural search")
    parts.append("- `lsp_find_references(symbol=...)` — when a language server is installed")
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        if resolve_rg():  # cached in-process; costs about one stat
            command = _rg_invocation()
            if command:
                parts.append(
                    f'- `{command} -n "<pattern>" <path>` — terminal ripgrep, faster than grep'
                )
            parts.append(
                "- `search_files(pattern=...)` — ripgrep plain-text search (configs/logs/literals)"
            )
    except Exception:  # noqa: S110 - hint assembly must never fail
        pass
    parts.append(
        "Prefer them for code navigation in ANY repository; terminal search stays fine for raw text."
    )
    return "\n".join(parts)


def _first_text(value: Any) -> str:
    """Get the string content of the first ToolMessage in a response (for sentinel observation)."""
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


def _append_tool_result_suffix(value: Any, suffix: str) -> Any:
    """Append suffix to every ToolMessage's content (same container shapes as _rewrite_tool_messages).

    ToolMessage is a pydantic model: use model_copy(update=...) to keep all fields —
    id/name/status/artifact (the same idiom as ContextEviction._maybe_redact).
    """
    if isinstance(value, ToolMessage):
        if not isinstance(value.content, str):
            return value
        return value.model_copy(update={"content": value.content + suffix})
    if isinstance(value, (list, tuple)):
        rewritten = [_append_tool_result_suffix(item, suffix) for item in value]
        if all(new is old for new, old in zip(rewritten, value, strict=True)):
            return value
        return type(value)(rewritten)
    if isinstance(value, Command):
        update = value.update
        if isinstance(update, dict) and update.get("messages") is not None:
            rewritten = _append_tool_result_suffix(update["messages"], suffix)
            if rewritten is not update["messages"]:
                return replace(value, update={**update, "messages": rewritten})
        elif isinstance(update, list):
            rewritten = _append_tool_result_suffix(update, suffix)
            if rewritten is not update:
                return replace(value, update=rewritten)
    return value
