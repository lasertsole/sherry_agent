"""Shared types for the unified command-interception engine.

Pure data only: this module (and the package) is a leaf under ``agent.security``
and must not import middlewares, tools, or server modules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Decision(StrEnum):
    """Policy outcome for one shell command.

    Ordering is severity order: ALLOW < PROMPT < PROMPT_USER < FORBIDDEN.
    """

    ALLOW = "allow"
    PROMPT = "prompt"
    PROMPT_USER = "prompt_user"
    FORBIDDEN = "forbidden"


class RiskTier(StrEnum):
    """Risk classification used by the scope policy matrix."""

    HARDLINE = "hardline"
    CRITICAL = "critical"
    NORMAL = "normal"


DECISION_RANK: dict[Decision, int] = {
    Decision.ALLOW: 0,
    Decision.PROMPT: 1,
    Decision.PROMPT_USER: 2,
    Decision.FORBIDDEN: 3,
}

RISK_RANK: dict[RiskTier, int] = {
    RiskTier.NORMAL: 0,
    RiskTier.CRITICAL: 1,
    RiskTier.HARDLINE: 2,
}


def max_decision(*decisions: Decision) -> Decision:
    """Return the most severe decision (ties keep ALLOW when empty)."""
    if not decisions:
        return Decision.ALLOW
    return max(decisions, key=lambda d: DECISION_RANK[d])


@dataclass(frozen=True)
class CommandContext:
    """Context used by the policy matrix.

    ``scope`` is the tool caller scope (``main`` / ``subagent`` / ``background``
    / ``ptc`` / ``ldw``).  ``approval_mode`` mirrors the HITL access mode
    (``smart`` / ``manual`` / ``off`` / ``confirm_all``).  There is deliberately
    no project-trust concept: Sherry has no trust model and never loads rules
    from a project directory.
    """

    session_id: str = ""
    scope: str = "main"
    platform: str = "posix"
    shell: str = "sh"
    approval_mode: str = "smart"
    sandbox_policy: str = "auto"
    sandbox_available: bool = True
    project_trusted: bool = False
    inherited_yolo: bool = False


@dataclass(frozen=True)
class Finding:
    """One heuristic or rule match for a command segment."""

    heuristic_id: str
    tag: str
    decision: Decision
    risk: RiskTier
    reason: str
    segment: str = ""
    segment_index: int = -1


@dataclass(frozen=True)
class DecisionResult:
    """Outcome returned by :func:`evaluate_command`."""

    decision: Decision
    risk: RiskTier
    rule_id: str | None = None
    heuristic_id: str | None = None
    matched_segment: str = ""
    reason: str = ""
    rule_source: str | None = None
    #: Always False in Sherry: explicit allow rules never bypass the OS sandbox.
    bypass_sandbox: bool = False
    suspicious: bool = False
    findings: tuple[Finding, ...] = field(default_factory=tuple)
