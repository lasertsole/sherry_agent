"""Fail-open audit trail for command-interception decisions."""

from __future__ import annotations

from .types import CommandContext, DecisionResult


def record_decision(result: DecisionResult, ctx: CommandContext, *, source: str = "engine") -> None:
    """Write a ``command_interception`` trajectory event (never raises)."""
    if not ctx.session_id:
        return
    try:
        from agent.trajectory_events import record_trajectory_event

        record_trajectory_event(
            ctx.session_id,
            "command_interception",
            {
                "decision": result.decision.value,
                "risk": result.risk.value,
                "rule_id": result.rule_id,
                "heuristic_id": result.heuristic_id,
                "segment": (result.matched_segment or "")[:200],
                "scope": ctx.scope,
                "platform": ctx.platform,
                "sandboxed": bool(result.decision == "allow" and not result.bypass_sandbox),
                "source": source,
            },
        )
    except Exception:  # noqa: BLE001 - observability must not change a decision
        from loguru import logger

        logger.debug("command_interception audit failed (fail-open)", exc_info=True)
