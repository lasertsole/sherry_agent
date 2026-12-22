"""Terminal gate: refuse shell grep and terminal file writes (BOTH chains).

When ripgrep resolves and is usable, any terminal call that invokes
grep/egrep/fgrep - including inside a longer compound command, a pipeline, a
subshell, ``xargs grep`` or ``find -exec grep`` - is refused BEFORE execution
and the returned error tells the agent to use ``rg`` instead. When ripgrep is
unavailable, the grep gate degrades to pass-through so grep still works. If a
terminal run reports that ``rg`` is missing, the gate goes quiet for this
middleware instance so later grep calls degrade instead of deadlocking.

The same middleware also blocks terminal commands that edit/delete files
(``sed -i``, ``>``/``>>``, ``tee``, ``cp``/``mv``, ``rm``, ...) and directs the
agent to ``patch_file`` / ``write_file`` so edits go through revision tracking,
evidence collection, read-before-write licenses and writable-directory checks.
Finally, on a child agent whose code-intel index exists, an rg symbol search
(definition/import/call pattern) still runs but its result carries a short
code-intel tip (``explore`` / ``callers`` / ``callees`` / ``impact``); plain
text searches are untouched.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from loguru import logger

from agent.trajectory_events import record_trajectory_event
from agent.tools.pub_base.grep_detect import grep_search_segments
from config.features.agent_side.terminal_gate import TERMINAL_GATE

#: rg invocations that look like symbol exploration rather than plain text
#: search. These are ADVISORY only (rg still runs): attach a code-intel tip
#: after the result so the model can switch to explore/callers next time.
_RG_SYMBOL_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\brg\b[^\n]*\b(?:def|class|function|func|fn)\s+\w+"),
    re.compile(r"\brg\b[^\n]*\b\w+\s*\("),
    re.compile(r"\brg\b[^\n]*\b(?:from\s+\w+\s+import|import\s+\w+)"),
]

_FILE_WRITE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\bsed\b[^;&|\n]*?(?:\s|^)-{1,2}(?:[a-zA-Z]*i|in-place)\b"),
        "sed -i (in-place edit)",
    ),
    (re.compile(r"\bperl\b[^;&|\n]*?\s-[^\s]*i\b"), "perl -i (in-place edit)"),
    (re.compile(r">>\s*(?!/dev/null\b)[^&|>\s]"), "append redirection >>"),
    (re.compile(r"(?<![\w-])>\s*(?!/dev/null\b)[^&|>\s]"), "output redirection >"),
    (re.compile(r"\btee\s+[^|]"), "tee (write to file)"),
    (re.compile(r"\bdd\b[^\n]*?\bof="), "dd of= (write to file)"),
    (re.compile(r"\b(?:cp|mv)\s+"), "cp/mv (copy or move file)"),
    (re.compile(r"\bcat\s*>"), "cat > (overwrite file)"),
    (re.compile(r"\bprintf\s+.*>\s*[^&|]"), "printf > (write to file)"),
    (re.compile(r"\becho\s+.*>\s*[^&|]"), "echo > (write to file)"),
    (
        re.compile(
            r"\bpython3?\s+-c\b[^\n]*?(?:\bopen\s*\([^)]*['\"][wax]|\bwrite_text\s*\(|\bwrite_bytes\s*\()"
        ),
        "python -c open(...,'w') (write to file)",
    ),
    (re.compile(r"\bawk\b.*>\s*[^&|]"), "awk > (write to file)"),
    (re.compile(r"\b(?:ed|ex)\b\s+/"), "ed/ex (line editor)"),
    (re.compile(r"\binstall\b\s+-m\b"), "install -m (copy with permissions)"),
    (re.compile(r"\btruncate\b\s+-s\b"), "truncate -s (shrink/extend file)"),
    (re.compile(r"\bshred\b\s+-"), "shred (secure delete)"),
    (re.compile(r"\brm\s+(?:-[^\s]+\s+)*[^\s-]"), "rm (delete file)"),
]


class TerminalGate(AgentMiddleware):
    """Block shell grep (use rg) and terminal file writes (use patch_file/write_file).

    Both the main chain (``include_code_intel=False``) and child chains use the
    SAME contract: grep is refused while ripgrep is usable (degrading to
    pass-through when rg is unavailable), and terminal file writes are refused
    with guidance to use ``patch_file``/``write_file``. The
    ``include_code_intel``/``code_intel_available`` arguments are retained for
    constructor compatibility.
    """

    def __init__(
        self, *, code_intel_available: bool = True, include_code_intel: bool = True
    ) -> None:
        super().__init__()
        self._enabled = bool(TERMINAL_GATE["enabled"])
        self._include_code_intel = bool(include_code_intel)
        self._role_ok = bool(code_intel_available)
        #: In-memory only: None=unprobed; False=degraded to pass-through.
        self._ready: bool | None = None
        self._blocks = 0
        self._write_blocks = 0

    def _is_ready(self) -> bool:
        if self._ready is None:
            self._ready = self._ripgrep_ready()
        return self._ready

    @staticmethod
    def _is_terminal(request: ToolCallRequest) -> bool:
        return str(request.tool_call.get("name") or "") == "terminal"

    def _code_intel_ready(self, session_id: str = "") -> bool:
        """True when this child has code-intel tools backed by an existing index.

        Main carries ``include_code_intel=False`` (no code-intel tools), so the
        nudge is child-only. A non-empty, non-empty-file DB is required so the
        suggestion never sends a child into a slow first-time index build.
        """
        if not self._include_code_intel or not self._role_ok:
            return False
        try:
            override = os.environ.get("SHERRY_CODE_INTEL_DB", "").strip()
            if override:
                db = Path(override).expanduser()
            else:
                from agent.tools.code_intel.roots import (
                    index_db_for_root,
                    resolve_root,
                    root_for_call,
                )
                from config.features.agent_side import CODE_INTEL
                from config.path import CODE_INTEL_DIR

                root = root_for_call(None, session_id, resolve_root())
                db = Path(
                    index_db_for_root(
                        root,
                        CODE_INTEL["code_intel_index_db_path"],
                        CODE_INTEL_DIR,
                    )
                )
            return db.is_file() and db.stat().st_size > 0
        except Exception:
            return False

    @staticmethod
    def _rg_nudge_text(command: str) -> str | None:
        if not command.strip():
            return None
        for pattern in _RG_SYMBOL_PATTERNS:
            if pattern.search(command):
                return (
                    "Tip: for symbol navigation, use code-intel instead of rg + read_file:\n"
                    '- `explore("symbol_name")` — definition + call paths\n'
                    '- `callers("symbol_name")` — who calls this symbol\n'
                    '- `callees("symbol_name")` — what it calls\n'
                    '- `impact("symbol_name")` — blast radius of modifying it\n'
                    "These use the prebuilt symbol index and are faster than rg + read_file."
                )
        return None

    def _maybe_append_rg_nudge(self, request: ToolCallRequest, response: Any) -> Any:
        if not self._is_terminal(request):
            return response
        command = self._commands_text(request.tool_call.get("args", {}) or {})
        nudge = self._rg_nudge_text(command)
        if not nudge:
            return response
        session_id = str((request.state or {}).get("session_id") or "")
        if not self._code_intel_ready(session_id):
            return response
        text = _first_text(response)
        if text and _rg_missing(text):
            return response
        if not _append_nudge(response, nudge):
            return response
        return response

    @staticmethod
    def _ripgrep_ready() -> bool:
        """True when a usable ripgrep invocation resolves."""
        return _rg_invocation() is not None

    @staticmethod
    def _commands_text(args: Any) -> str:
        if isinstance(args, str):
            return args
        if not isinstance(args, dict):
            return ""
        value = args.get("commands")
        if value is None:
            value = args.get("command", "")
        if isinstance(value, list):
            return " && ".join(str(c) for c in value)
        return str(value or "")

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
            "TerminalGate: blocked grep command ({} segment(s)) for session {}",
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

    def _write_blocked_response(
        self, request: ToolCallRequest, command_text: str, description: str
    ) -> ToolMessage:
        self._write_blocks += 1
        call_id = str(request.tool_call.get("id", "") or "")
        session_id = str((request.state or {}).get("session_id") or "")
        logger.info(
            "TerminalGate: blocked terminal file write ({}) for session {}",
            description,
            session_id,
        )
        record_trajectory_event(
            session_id,
            "interception",
            {
                "kind": "terminal_write_blocked",
                "matched_pattern": description,
                "command_snippet": command_text[:300],
                "block_index": self._write_blocks,
            },
        )
        content = (
            f"Error: terminal file-write command blocked: {description}.\n"
            "Use `patch_file` (modify existing files) or `write_file` (create new files).\n"
            "Terminal file edits bypass revision tracking, evidence collection, and scope checks.\n\n"
            "- Replace text: read_file -> patch_file\n"
            "- Create file: write_file\n"
            "- Append: read_file -> write_file with full content\n\n"
            f"Command: {command_text[:300]}"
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
                "TerminalGate: rg is missing in the terminal environment; "
                "degrading grep gate to pass-through for this session"
            )

    def _check_grep(self, request: ToolCallRequest, command_text: str) -> ToolMessage | None:
        if not self._enabled or not self._is_ready():
            return None
        segments = grep_search_segments(command_text)
        if not segments:
            return None
        return self._blocked_response(request, command_text, segments)

    def _check_file_write(self, request: ToolCallRequest, command_text: str) -> ToolMessage | None:
        for pattern, description in _FILE_WRITE_PATTERNS:
            if pattern.search(command_text):
                return self._write_blocked_response(request, command_text, description)
        return None

    def _gate(self, request: ToolCallRequest) -> ToolMessage | None:
        name = str(request.tool_call.get("name") or "")
        if name != "terminal":
            return None
        command_text = self._commands_text(request.tool_call.get("args", {}) or {})
        if not command_text.strip():
            return None
        blocked = self._check_grep(request, command_text)
        if blocked is not None:
            return blocked
        if bool(TERMINAL_GATE.get("terminal_write_gate_enabled", True)):
            return self._check_file_write(request, command_text)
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
        response = handler(request)
        if self._enabled and self._is_terminal(request):
            self._degrade_if_rg_missing(response)
        return self._maybe_append_rg_nudge(request, response)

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
        if self._enabled and self._is_terminal(request):
            self._degrade_if_rg_missing(response)
        return self._maybe_append_rg_nudge(request, response)


def _append_nudge(response: Any, nudge: str) -> bool:
    """Append *nudge* to a successful terminal ToolMessage (or Command result)."""
    if isinstance(response, ToolMessage):
        if response.status == "error":
            return False
        content = response.content
        if isinstance(content, str):
            if nudge in content:
                return False
            response.content = f"{content}\n\n{nudge}" if content else nudge
            return True
        if isinstance(content, list):
            content_at = [
                (str(part.get("text", "")) if isinstance(part, dict) else str(part))
                for part in content
            ]
            if nudge in "\n".join(content_at):
                return False
            content.append({"type": "text", "text": nudge})
            return True
        return False
    if isinstance(response, Command):
        update = response.update
        if isinstance(update, dict) and update.get("messages") is not None:
            messages = update["messages"]
        else:
            messages = update
        if isinstance(messages, (list, tuple)):
            for message in reversed(messages):
                if isinstance(message, ToolMessage):
                    return _append_nudge(message, nudge)
    return False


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


__all__ = ["TerminalGate"]
