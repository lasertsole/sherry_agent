"""Command approval and danger-gate policy for the terminal tool.

Extracted from ``SafeShellTool`` so the danger-tag tables, hardline / HITL
blocks, sensitive-file regex and writable-dir guard are one cohesive policy
module instead of seven methods inside a 1k-line ``BaseTool``. The interception
recorder is injected as a callback, keeping ``core``'s monkeypatch targets
bound while letting this module stay independent of the tool class.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from langchain_core.tools import ToolException

from agent.security.command_interception import CommandContext, Decision, RiskTier, evaluate_command
from agent.tools.pub_base.shell_resolver import resolve_windows_bash
from .constants import (
    _BLOCKED_MESSAGE,
    _EXTERNAL_WRITE_EXCLUDE_PREFIXES,
    _EXTERNAL_WRITE_PATTERNS,
    _HITL_DANGER_MESSAGE,
    _HITL_DANGER_REGEX,
    _SENSITIVE_FILE_MESSAGE,
    _SENSITIVE_FILE_PATTERNS,
    WRITABLE_DIRS_WRITE_MESSAGE as _WRITABLE_DIRS_MESSAGE,
)

InterceptionRecorder = Callable[[str, str, str], None]


def terminal_block_tags() -> frozenset[str]:
    """Tags that block a command in every scope (hardline legacy set)."""
    return frozenset({"rm_recursive_force", "rm_recursive", "mkfs", "shutdown_reboot"})


def hitl_danger_tags() -> frozenset[str]:
    """Tags for commands that discard uncommitted work."""
    return frozenset(
        {
            "git_reset_hard",
            "git_checkout_discard_all",
            "git_restore_dot",
            "git_clean_fd",
            "git_clean_force",
        }
    )


def default_command_context(session_id: str = "") -> CommandContext:
    """Main-session context for direct static-guard calls."""
    return CommandContext(
        session_id=session_id,
        scope="main",
        platform="windows" if os.name == "nt" else "posix",
        shell="sh",
        approval_mode="smart",
    )


def check_dangerous(
    joined: str,
    session_id: str = "",
    *,
    record_interception: InterceptionRecorder,
) -> None:
    """Raise on a hardline or legacy terminal-blocked command (all scopes)."""
    result = evaluate_command(joined, default_command_context(session_id))
    tags = {f.tag for f in result.findings}
    if result.risk == RiskTier.HARDLINE or tags & terminal_block_tags():
        record_interception(session_id, "dangerous_command", joined)
        raise ToolException(_BLOCKED_MESSAGE)


def check_hitl_danger(
    joined: str,
    session_id: str = "",
    *,
    record_interception: InterceptionRecorder,
) -> None:
    """Block commands that discard uncommitted work (git reset --hard etc)."""
    result = evaluate_command(joined, default_command_context(session_id))
    tags = {f.tag for f in result.findings}
    if tags & hitl_danger_tags() or _HITL_DANGER_REGEX.search(joined):
        record_interception(session_id, "hitl_danger", joined)
        raise ToolException(_HITL_DANGER_MESSAGE)


def check_command_policy(
    cmd_str: str,
    context: CommandContext,
    *,
    record_interception: InterceptionRecorder,
) -> None:
    """Single tool-layer command gate: hardline, legacy blocks, severity."""
    result = evaluate_command(cmd_str, context, record_audit=True, source="terminal")
    tags = {f.tag for f in result.findings}
    if result.risk == RiskTier.HARDLINE or tags & terminal_block_tags():
        record_interception(context.session_id, "dangerous_command", cmd_str)
        raise ToolException(_BLOCKED_MESSAGE)
    if tags & hitl_danger_tags() or _HITL_DANGER_REGEX.search(cmd_str):
        record_interception(context.session_id, "hitl_danger", cmd_str)
        raise ToolException(_HITL_DANGER_MESSAGE)
    if result.decision == Decision.FORBIDDEN:
        record_interception(context.session_id, "command_forbidden", cmd_str)
        detail = result.reason or "forbidden in this scope"
        raise ToolException(f"Blocked: {detail}")


def check_sensitive_file_access(
    joined: str,
    session_id: str = "",
    *,
    record_interception: InterceptionRecorder,
) -> None:
    """Raise when the command string tries to read a sensitive file.

    Runs after :func:`check_dangerous` and before any spawn. This is a
    mitigation layer (literal regex), not a read barrier — the OS sandbox
    read-shield is the actual barrier.
    """
    for pattern in _SENSITIVE_FILE_PATTERNS:
        if pattern.search(joined):
            record_interception(session_id, "sensitive_file", joined)
            raise ToolException(_SENSITIVE_FILE_MESSAGE)


def check_writable_dir_violation(
    joined: str,
    session_id: str,
    *,
    record_interception: InterceptionRecorder,
) -> None:
    """Reject shell writes outside the caller's frozen writable_dirs.

    Covers the common redirect / cp / mv / tee idioms via literal regex —
    a mitigation (not a barrier) that applies even when the OS sandbox is
    OFF. The scope is looked up from the session's run record by the shared
    helper; a main agent / legacy child has no scope and is unaffected.
    """
    from agent.tools.pub_base.path_utils import (
        is_writable_subpath,
        normalize_writable_dir,
        session_writable_dirs,
    )

    writable_dirs = session_writable_dirs(session_id)
    if not writable_dirs:
        return
    try:
        from runtime.session.project_dir import current_project_dir

        project_root = current_project_dir(session_id)
    except Exception:  # noqa: BLE001 - no root means no meaningful scope
        return
    for pattern in _EXTERNAL_WRITE_PATTERNS:
        for match in pattern.finditer(joined):
            target = match.group(match.lastindex or 0)
            if not target or target in {"/dev/null", "/dev/stdout", "/dev/stderr"}:
                continue
            try:
                target_path = Path(target).expanduser()
                # Shell relative paths resolve against the command's cwd,
                # which is the session project root — not the Sherry
                # process cwd. Resolve there so in-scope relative writes
                # are not falsely rejected.
                resolved = (
                    target_path.resolve()
                    if target_path.is_absolute()
                    else (project_root / target_path).resolve()
                )
            except (OSError, ValueError):
                continue
            resolved_str = str(resolved)
            if any(resolved_str.startswith(ex) for ex in _EXTERNAL_WRITE_EXCLUDE_PREFIXES):
                continue
            if any(
                is_writable_subpath(resolved, normalize_writable_dir(d, project_root))
                for d in writable_dirs
            ):
                continue  # inside an allowed dir
            record_interception(session_id, "writable_dirs_violation", joined)
            shown = ", ".join(str(d) for d in writable_dirs)
            raise ToolException(
                f"Command writes to '{target}' which is outside your writable "
                f"directories ({shown}). {_WRITABLE_DIRS_MESSAGE}"
            )


def command_context_platform_shell() -> tuple[str, str]:
    """Platform and shell choice for the current host (Windows Git Bash first)."""
    platform = "windows" if os.name == "nt" else "posix"
    shell = ("git-bash" if resolve_windows_bash() else "cmd") if platform == "windows" else "sh"
    return platform, shell
