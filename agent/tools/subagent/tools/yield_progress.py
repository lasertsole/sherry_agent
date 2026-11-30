"""Best-effort progress frames while a turn is parked on ``sessions_yield``.

The wait can legitimately last minutes (children run detached), and a SILENT
socket made an external driver's 60 s recv timeout end the drive while the agent
was merely waiting (measured 2026-11-30: a 323 s reviewer wait). Both the
runtime-injected tool (the one the main agent actually registers) and the
build-time ``SessionsYieldTool`` share this helper, so a future builder swap
cannot silently drop the frames again.
"""

from __future__ import annotations

from loguru import logger

__all__ = ["YIELD_PROGRESS_INTERVAL_S", "publish_yield_progress"]

#: How often a parked turn reports progress to the session's live sockets.
YIELD_PROGRESS_INTERVAL_S = 15.0


async def publish_yield_progress(session_id: str, pending: int, waited_s: float) -> None:
    """Push one ``subagent_wait`` frame to the session's sockets.

    The frame carries WHAT is being waited for (pending count + elapsed), not a
    bare ping: a liveness ping would mask a genuinely hung turn, while this tells
    the operator (and a driver) that progress is expected. Never raises — a
    progress frame must not break the wait it reports on.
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
    try:
        await broadcast(
            session_id,
            {
                "event": "subagent_wait",
                "session_id": session_id,
                "pending": pending,
                "waited_s": round(waited_s, 1),
            },
        )
    except Exception:  # noqa: BLE001 — a progress frame must never break the wait
        logger.debug("sessions_yield: progress frame failed", exc_info=True)
