"""Public facade of the unified command-interception engine."""

from __future__ import annotations

from .audit import record_decision
from .heuristics import evaluate_heuristics
from .parser import ParseResult, parse_command
from .policy import evaluate_policy
from .rules import match_rules
from .types import CommandContext, Decision, DecisionResult, Finding, RiskTier


def _parse(command: str, ctx: CommandContext) -> ParseResult:
    return parse_command(command, platform=ctx.platform, shell=ctx.shell)


def _suspicious_findings(parse: ParseResult) -> list[Finding]:
    out: list[Finding] = []
    for sid in parse.suspicious:
        out.append(
            Finding(
                heuristic_id=sid,
                tag=sid,
                decision=Decision.PROMPT_USER,
                risk=RiskTier.CRITICAL,
                reason=f"Suspicious shell construct: {sid}",
                segment=parse.raw,
                segment_index=0 if parse.segments else -1,
            )
        )
    return out


def analyze_command(
    command: str, ctx: CommandContext | None = None
) -> tuple[ParseResult, list[Finding]]:
    """Parse and collect heuristic + suspicious findings (no policy merge)."""
    ctx = ctx or CommandContext()
    text = " && ".join(command) if isinstance(command, list) else command
    parse = _parse(text, ctx)
    findings = evaluate_heuristics(parse, ctx)
    findings.extend(_suspicious_findings(parse))
    return parse, findings


def evaluate_command(
    command: str | list[str],
    ctx: CommandContext | None = None,
    *,
    record_audit: bool = False,
    source: str = "engine",
) -> DecisionResult:
    """Evaluate one shell command and return the merged policy decision."""
    ctx = ctx or CommandContext()
    text = " && ".join(command) if isinstance(command, list) else command
    parse = _parse(text, ctx)
    findings = evaluate_heuristics(parse, ctx)
    findings.extend(_suspicious_findings(parse))
    matches = match_rules(parse, ctx)
    result = evaluate_policy(parse, findings, matches, ctx)
    if record_audit:
        record_decision(result, ctx, source=source)
    return result


def detect_hardline_command(command: str) -> str | None:
    """Compatibility wrapper: return a hardline tag for *command* or None."""
    parse, findings = analyze_command(command)
    for finding in findings:
        if finding.risk == RiskTier.HARDLINE:
            return f"hardline:{finding.tag}"
    # A parser failure still gets the legacy catastrophic-regex fallback.
    if parse.parse_errors or not parse.segments:
        from .heuristics import HARDLINE_PATTERNS

        for pattern in HARDLINE_PATTERNS:
            if pattern.search(command):
                return f"hardline:{pattern.pattern}"
    return None


def detect_dangerous_command(command: str) -> list[tuple[str, str]]:
    """Compatibility wrapper: return ``(id, tag)`` pairs for dangerous findings."""
    _parse_result, findings = analyze_command(command)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for finding in findings:
        if finding.risk == RiskTier.HARDLINE:
            continue
        if finding.tag in seen:
            continue
        seen.add(finding.tag)
        out.append((finding.heuristic_id, finding.tag))
    return out


__all__ = [
    "CommandContext",
    "Decision",
    "DecisionResult",
    "RiskTier",
    "analyze_command",
    "detect_dangerous_command",
    "detect_hardline_command",
    "evaluate_command",
]
