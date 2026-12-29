"""Decision merge and scope policy for command interception."""

from __future__ import annotations

from collections import defaultdict

from .parser import ParseResult
from .rules import RuleMatch
from .types import (
    DECISION_RANK,
    RISK_RANK,
    CommandContext,
    Decision,
    DecisionResult,
    Finding,
    RiskTier,
    max_decision,
)

_SUSPICIOUS_REASON = "Suspicious shell construct requires explicit user confirmation"


def _result(
    decision: Decision,
    findings: tuple[Finding, ...],
    parse: ParseResult,
    *,
    risk: RiskTier = RiskTier.NORMAL,
    rule_id: str | None = None,
    heuristic_id: str | None = None,
    segment: str = "",
    reason: str = "",
    rule_source: str | None = None,
    suspicious: bool = False,
) -> DecisionResult:
    return DecisionResult(
        decision=decision,
        risk=risk,
        rule_id=rule_id,
        heuristic_id=heuristic_id,
        matched_segment=segment or parse.raw,
        reason=reason,
        rule_source=rule_source,
        bypass_sandbox=False,
        suspicious=suspicious,
        findings=findings,
    )


def evaluate_policy(
    parse: ParseResult,
    findings: list[Finding],
    rule_matches: list[RuleMatch],
    ctx: CommandContext,
) -> DecisionResult:
    """Combine builtin findings, user rules and context into one decision."""
    frozen = tuple(findings)
    hardline = [f for f in findings if f.risk == RiskTier.HARDLINE]
    if hardline:
        top = max(hardline, key=lambda f: f.risk is RiskTier.HARDLINE)
        return _result(
            Decision.FORBIDDEN,
            frozen,
            parse,
            risk=RiskTier.HARDLINE,
            heuristic_id=top.tag,
            segment=top.segment,
            reason=f"Hardline: {top.reason}. {top.segment}".strip(),
        )

    suspicious = bool(parse.suspicious) or any(f.decision == Decision.PROMPT_USER for f in findings)
    sus = [f for f in findings if f.risk == RiskTier.CRITICAL]
    sus_tags = [f.tag for f in sus] or list(parse.suspicious)

    # Explicit user forbidden rules apply in every mode/scope (like deny_rules).
    for rm in rule_matches:
        if rm.rule.decision == Decision.FORBIDDEN:
            seg = (
                parse.segments[rm.segment_index].raw
                if rm.segment_index < len(parse.segments)
                else parse.raw
            )
            return _result(
                Decision.FORBIDDEN,
                frozen,
                parse,
                risk=RiskTier.CRITICAL,
                rule_id=rm.rule.id,
                segment=seg,
                reason=f"Forbidden by user rule {rm.rule.id}",
                rule_source="user",
                suspicious=suspicious,
            )

    if ctx.approval_mode == "off" or ctx.inherited_yolo:
        top_risk = max(
            (f.risk for f in findings), key=lambda r: RISK_RANK[r], default=RiskTier.NORMAL
        )
        return _result(
            Decision.ALLOW,
            frozen,
            parse,
            risk=top_risk,
            reason="YOLO mode active",
            suspicious=suspicious,
        )

    if ctx.scope != "main":
        critical = [f for f in findings if f.risk == RiskTier.CRITICAL]
        if critical or suspicious:
            top = max(critical, key=lambda f: RISK_RANK[f.risk]) if critical else None
            detail = (
                top.reason
                if top is not None
                else f"Suspicious shell construct(s): {', '.join(parse.suspicious)}"
            )
            return _result(
                Decision.FORBIDDEN,
                frozen,
                parse,
                risk=RiskTier.CRITICAL if critical else RiskTier.NORMAL,
                heuristic_id=top.tag
                if top is not None
                else (parse.suspicious[0] if parse.suspicious else None),
                segment=top.segment if top is not None else parse.raw,
                reason=f"{detail}. Ask the main agent to run this command or obtain user approval.",
                suspicious=suspicious,
            )
        return _result(
            Decision.ALLOW,
            frozen,
            parse,
            reason="non-main normal command allowed",
            suspicious=False,
        )

    # Main scope, non-YOLO.
    if ctx.approval_mode == "confirm_all":
        top_risk = max(
            (f.risk for f in findings), key=lambda r: RISK_RANK[r], default=RiskTier.NORMAL
        )
        return _result(
            Decision.PROMPT_USER if suspicious else Decision.PROMPT,
            frozen,
            parse,
            risk=top_risk,
            reason="Confirm-all mode: every command needs approval",
            suspicious=suspicious,
            segment=parse.raw,
        )

    seg_count = max(len(parse.segments), 1)
    seg_decisions: list[Decision] = [Decision.ALLOW] * seg_count
    seg_findings: dict[int, list[Finding]] = defaultdict(list)
    for f in findings:
        idx = f.segment_index if 0 <= f.segment_index < seg_count else 0
        seg_decisions[idx] = max_decision(seg_decisions[idx], f.decision)
        seg_findings[idx].append(f)

    rules_by_seg: dict[int, list[RuleMatch]] = defaultdict(list)
    for rm in rule_matches:
        idx = rm.segment_index if 0 <= rm.segment_index < seg_count else 0
        rules_by_seg[idx].append(rm)

    for idx in range(seg_count):
        rules = rules_by_seg.get(idx, [])
        has_critical = any(f.risk == RiskTier.CRITICAL for f in seg_findings.get(idx, []))
        has_user_prompt = any(f.decision == Decision.PROMPT_USER for f in seg_findings.get(idx, []))
        if (
            rules
            and any(r.rule.decision == Decision.ALLOW for r in rules)
            and not has_critical
            and not has_user_prompt
        ):
            # A user allow rule may lift a normal heuristic prompt, never
            # hardline/critical/suspicious, and never bypasses the OS sandbox.
            if seg_decisions[idx] == Decision.PROMPT:
                seg_decisions[idx] = Decision.ALLOW
        if any(r.rule.decision == Decision.PROMPT for r in rules):
            seg_decisions[idx] = max_decision(seg_decisions[idx], Decision.PROMPT)

    overall = max_decision(*seg_decisions)
    if overall == Decision.PROMPT_USER:
        tags = sus_tags or list(parse.suspicious)
        reason = f"{_SUSPICIOUS_REASON}: {', '.join(tags)}" if tags else _SUSPICIOUS_REASON
    else:
        reason = ""

    if overall == Decision.ALLOW:
        allow_rule = next(
            (rm for rm in rule_matches if rm.rule.decision == Decision.ALLOW),
            None,
        )
        return _result(
            Decision.ALLOW,
            frozen,
            parse,
            risk=RiskTier.NORMAL,
            rule_id=allow_rule.rule.id if allow_rule else None,
            rule_source="user" if allow_rule else None,
            reason="No dangerous patterns detected",
            suspicious=suspicious,
        )

    # Pick representative finding / rule for audit fields.
    top_finding = max(
        findings,
        key=lambda f: (DECISION_RANK[f.decision], RISK_RANK[f.risk]),
        default=None,
    )
    prompt_rule = next(
        (rm for rm in rule_matches if rm.rule.decision == Decision.PROMPT),
        None,
    )
    if overall == Decision.PROMPT_USER and not suspicious:
        reason = _SUSPICIOUS_REASON
    elif not reason:
        tags = sorted({f.tag for f in findings})
        if tags:
            reason = f"Dangerous pattern(s): {', '.join(tags)}. Requires human approval."
        elif prompt_rule is not None:
            reason = f"Approval required by user rule {prompt_rule.rule.id}"
        else:
            reason = "Approval required"

    if (
        overall == Decision.PROMPT
        and prompt_rule is not None
        and (top_finding is None or top_finding.decision == Decision.ALLOW)
    ):
        return _result(
            overall,
            frozen,
            parse,
            risk=RiskTier.NORMAL,
            rule_id=prompt_rule.rule.id,
            rule_source="user",
            segment=parse.raw,
            reason=reason,
            suspicious=suspicious,
        )
    return _result(
        overall,
        frozen,
        parse,
        risk=top_finding.risk if top_finding is not None else RiskTier.NORMAL,
        heuristic_id=top_finding.tag if top_finding is not None else None,
        segment=top_finding.segment if top_finding is not None else parse.raw,
        reason=reason,
        suspicious=suspicious,
    )
