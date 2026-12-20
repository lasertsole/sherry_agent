"""Hardline blocklist and dangerous-pattern detection for shell commands.

Compatibility facade over ``agent.security.command_interception``: the regex
tables and logical detection now live in the shared engine, which is argv-aware
and applies hardline to every scope.  The old function names and tables are
re-exported so existing callers, tests and patch targets keep working.
"""

from __future__ import annotations

import re

from agent.security.command_interception.engine import (
    detect_dangerous_command as _engine_detect_dangerous_command,
    detect_hardline_command as _engine_detect_hardline_command,
)
from agent.security.command_interception.heuristics import (
    DANGEROUS_PATTERNS as DANGEROUS_PATTERNS,
    HARDLINE_PATTERNS as HARDLINE_PATTERNS,
)


# ── ClawHub remote-npm execution (explicit human confirmation required) ──
# clawhub's helper shells out to ``npx --yes clawhub@latest`` (remote code);
# the agent reaches it either through the terminal tool's Python helper import
# or by invoking npx directly. Both forms gate on explicit human approval.
CLAWHUB_REMOTE_NPM_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bnpx\b[^\n]*clawhub", re.IGNORECASE),
    re.compile(r"\b(?:run_)?clawhub(?:_command|_runner|@[\w.\-]+)?\b", re.IGNORECASE),
]

CLAWHUB_REMOTE_NPM_TAG = "clawhub_remote_npm"


def detect_clawhub_command(command: str) -> str | None:
    """Check if *command* runs clawhub's remote npm code.

    ClawHub skills are executed through the ``terminal`` tool, which either
    imports the Python helper (``...clawhub.scripts.run_clawhub_command``) or
    shells ``npx --yes clawhub@latest`` directly. Both download and execute
    remote code and therefore require explicit human confirmation.

    Args:
        command: The shell command string to inspect.

    Returns:
        :data:`CLAWHUB_REMOTE_NPM_TAG` if matched, or ``None``.
    """
    for pattern in CLAWHUB_REMOTE_NPM_PATTERNS:
        if pattern.search(command):
            return CLAWHUB_REMOTE_NPM_TAG
    return None


def detect_hardline_command(command: str) -> str | None:
    """Check whether *command* hits the built-in hardline floor.

    Hardline commands are unconditionally denied in every scope and access
    mode.  The engine evaluates parsed argv first (long options, option order,
    wrapper unwrapping, ``-c`` recursion) and falls back to the legacy regexes
    only when parsing fails.
    """
    return _engine_detect_hardline_command(command)


def detect_dangerous_command(command: str) -> list[tuple[str, str]]:
    """Return ``(id, tag)`` pairs for approval-requiring command findings.

    Existing approval tags (``rm_recursive_force``, ``pip_install``,
    ``cloud_metadata_ssrf``, ...) are preserved; argv predicates add long-option
    and argument-order coverage.  Hardline findings are handled by the first
    layer and are not repeated here.
    """
    return _engine_detect_dangerous_command(command)
