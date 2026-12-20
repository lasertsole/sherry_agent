"""Unified shell-command interception engine.

Pure, dependency-light layer shared by the terminal tool, HITL approval and
subagent/PTC/LDW paths.  See ``AGENTS/session.md`` / ``wiki/sandbox`` for the
mechanism and policy matrix.
"""

from .engine import (
    CommandContext,
    Decision,
    DecisionResult,
    RiskTier,
    analyze_command,
    detect_dangerous_command,
    detect_hardline_command,
    evaluate_command,
)
from .parser import ParseResult, Segment, parse_command
from .rules import clear_rules_cache, load_rules, validate_rules_payload

__all__ = [
    "CommandContext",
    "Decision",
    "DecisionResult",
    "ParseResult",
    "RiskTier",
    "Segment",
    "analyze_command",
    "clear_rules_cache",
    "detect_dangerous_command",
    "detect_hardline_command",
    "evaluate_command",
    "load_rules",
    "parse_command",
    "validate_rules_payload",
]
