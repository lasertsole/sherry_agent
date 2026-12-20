"""Agent-side producers of trajectory events (the ledger itself is server-side).

``agent/**`` must not import ``server/**``, so the ledger is reached through the
process-level hook registry (``runtime/hooks.py``): the server assembly registers
a recorder, and this module resolves it at call time. Nothing registered (a bare
unit test, an eval process) means the event is dropped — the ledger is
observability, never a dependency.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

__all__ = ["record_experience_event", "record_gate_event", "record_trajectory_event"]


def record_trajectory_event(session_id: str, kind: str, payload: dict[str, Any]) -> None:
    """Append one discrete event to the per-turn trajectory ledger (fail-open)."""
    try:
        from runtime import hooks

        recorder = hooks.resolve(hooks.RECORD_TRAJECTORY_EVENT)
        if recorder is None:
            return
        recorder(session_id, kind, payload)
    except Exception:
        logger.warning(
            "Trajectory event {} dropped (hook failed); audit trail incomplete",
            kind,
            exc_info=True,
        )


def _clip(value: Any, limit: int = 500) -> Any:
    """Bound one payload value (strings clipped; containers JSON-rendered)."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[: limit - 1] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def record_gate_event(
    session_id: str,
    gate: str,
    passed: bool,
    reason: str = "",
    **detail: Any,
) -> None:
    """Record one gate outcome (attempt/pass/fail + reason) for eval diagnostics."""
    payload: dict[str, Any] = {
        "gate": str(gate or ""),
        "passed": bool(passed),
        "reason": _clip(reason),
    }
    payload.update({str(key): _clip(value) for key, value in detail.items()})
    record_trajectory_event(session_id, "gate", payload)


def record_experience_event(
    session_id: str,
    system: str,
    action: str,
    ok: bool,
    reason: str = "",
    **detail: Any,
) -> None:
    """Record one experience-reuse outcome (PTC compile/prefill, LDW replay)."""
    payload: dict[str, Any] = {
        "system": str(system or ""),
        "action": str(action or ""),
        "ok": bool(ok),
        "reason": _clip(reason),
    }
    payload.update({str(key): _clip(value) for key, value in detail.items()})
    record_trajectory_event(session_id, "experience", payload)
