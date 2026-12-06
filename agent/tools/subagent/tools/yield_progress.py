"""Best-effort progress frames while a turn is parked on ``sessions_yield``.

The wait can legitimately last minutes (children run detached), and a SILENT
socket made an external driver's 60 s recv timeout end the drive while the agent
was merely waiting (measured 2026-11-30: a 323 s reviewer wait). Both the
runtime-injected tool (the one the main agent actually registers) and the
build-time ``SessionsYieldTool`` share this helper, so a future builder swap
cannot silently drop the frames again.

A bare pending COUNT was still not enough (measured 2026-12-07: a 600 s wait
whose two children had already finished the work the parent needed, reported as
``pending: 2`` for forty frames). Each frame therefore also carries the
identity, status and running age of the children being waited on, bounded so a
fan-out cannot inflate it.
"""

from __future__ import annotations

import time
from typing import Any

from loguru import logger

__all__ = [
    "YIELD_PROGRESS_INTERVAL_S",
    "describe_pending_children",
    "publish_yield_progress",
]

#: How often a parked turn reports progress to the session's live sockets.
YIELD_PROGRESS_INTERVAL_S = 15.0

#: How many children one progress frame names (the oldest-first snapshot);
#: ``pending`` still carries the full count.
_WAITED_CHILDREN_LIMIT = 5


def describe_pending_children(
    children: list[Any], *, now: float | None = None, limit: int = _WAITED_CHILDREN_LIMIT
) -> list[dict[str, Any]]:
    """Bounded identity/activity snapshot of the runs a parked turn waits on.

    Reads the record duck-typed (``child_session_key`` / ``task`` /
    ``execution.status`` / ``execution.started_at``) so this module stays a
    leaf. ``started_at`` is the child's monotonic stamp (the same clock as
    ``now``), so ``age_s`` answers "how long has this child been running".
    """
    current = time.monotonic() if now is None else float(now)
    rows: list[dict[str, Any]] = []
    for run in children[: max(0, int(limit))]:
        execution = getattr(run, "execution", None)
        status = getattr(execution, "status", "")
        started = getattr(execution, "started_at", None)
        row: dict[str, Any] = {
            "child": str(getattr(run, "child_session_key", "") or ""),
            "status": str(getattr(status, "value", status) or ""),
            "task": " ".join(str(getattr(run, "task", "") or "").split())[:60],
        }
        if started:
            row["age_s"] = round(max(0.0, current - float(started)), 1)
        rows.append(row)
    return rows


async def publish_yield_progress(
    session_id: str,
    pending: int,
    waited_s: float,
    children: list[dict[str, Any]] | None = None,
) -> None:
    """Push one ``subagent_wait`` frame to the session's sockets.

    The frame carries WHAT is being waited for (pending count, elapsed, and the
    children's identity/status/age when known), not a bare ping: a liveness
    ping would mask a genuinely hung turn, while this tells the operator and a
    driver which child is holding the turn. Never raises — a progress frame must
    not break the wait it reports on.
    """
    if not session_id:
        return
    from runtime import hooks

    broadcast = hooks.resolve(hooks.WS_PUSH)
    if broadcast is None:
        # Compatibility fallback for a process without the server assembly.
        try:
            from runtime.session.ws_push import broadcast_to_session as broadcast
        except ImportError:  # pragma: no cover - runtime always ships it
            return
    payload: dict[str, Any] = {
        "event": "subagent_wait",
        "session_id": session_id,
        "pending": pending,
        "waited_s": round(waited_s, 1),
    }
    if children:
        payload["waited_children"] = children
    try:
        await broadcast(session_id, payload)
    except Exception:  # noqa: BLE001 — a progress frame must never break the wait
        logger.debug("sessions_yield: progress frame failed", exc_info=True)
