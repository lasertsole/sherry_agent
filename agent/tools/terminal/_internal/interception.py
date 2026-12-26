"""Fail-open interception tracing for blocked terminal commands.

Each blocked command writes a fail-open trajectory event plus a counting key
so evals can report "which guard fired how often" per agent. Observability
only: a broken recorder must never turn a blocked command into an allowed one.
"""

from __future__ import annotations

import re

from loguru import logger

#: (kind → first matching pattern name) for the literal regex guard groups.
_INTERCEPTION_PATTERNS: dict[str, tuple[tuple[str, re.Pattern], ...]] = {
    "dangerous_command": (
        ("rm_recursive", re.compile(r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-[a-z]*r)", re.I)),
        ("mkfs", re.compile(r"mkfs", re.I)),
        ("shutdown", re.compile(r"shutdown", re.I)),
        ("reboot", re.compile(r"reboot", re.I)),
    ),
    "hitl_danger": (
        ("git_reset_hard", re.compile(r"git\s+reset\s+--hard", re.I)),
        ("git_checkout_dot", re.compile(r"git\s+checkout\s+(HEAD\s+)?(--\s*)?\.", re.I)),
        ("git_restore_dot", re.compile(r"git\s+restore\s+(\--staged\s+)?\.", re.I)),
        ("git_clean_fd", re.compile(r"git\s+clean\s+-[a-z]*fd", re.I)),
    ),
    "sensitive_file": (
        ("etc_passwd", re.compile(r"/etc/(passwd|shadow|sudoers)", re.I)),
        ("dotenv", re.compile(r"\.env\b", re.I)),
        ("ssh_dir", re.compile(r"\.ssh/", re.I)),
        ("aws_dir", re.compile(r"\.aws/", re.I)),
    ),
}


def _match_interception_pattern(kind: str, joined: str) -> str:
    """First pattern name matching *joined* for *kind*, else ``"unknown"``."""
    for name, pattern in _INTERCEPTION_PATTERNS.get(kind, ()):
        if pattern.search(joined):
            return name
    return "unknown"


def _record_interception(session_id: str, kind: str, joined: str) -> None:
    """Fail-open trace of one blocked command (trajectory + counter key)."""
    try:
        pattern = _match_interception_pattern(kind, joined)
        from agent.trajectory_events import record_trajectory_event

        record_trajectory_event(
            session_id,
            "interception",
            {"kind": kind, "matched_pattern": pattern, "command_snippet": joined[:200]},
        )
        if session_id:
            from runtime import state_register_mem

            key = f"_interception_{kind}_{pattern}"
            current = int(state_register_mem.get_state(session_id, key, 0) or 0)
            state_register_mem.set_state(session_id, key, current + 1)
    except Exception:  # noqa: BLE001 - observability must not change the block
        logger.debug("terminal interception trace failed (fail-open)", exc_info=True)
