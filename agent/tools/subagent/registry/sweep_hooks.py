"""Best-effort optional hooks run at the end of each sweeper cycle."""

from __future__ import annotations

from loguru import logger


async def sweep_taskflow_watchdog() -> None:
    """NOTICE-only detection of stale heartbeats and retry deadlocks."""
    try:
        from agent.tools.taskflow.watchdog import sweep_and_notify

        watchdog = await sweep_and_notify()
        if watchdog.get("alerts"):
            logger.info("Sweeper: TaskFlow watchdog {}", watchdog)
    except Exception:  # noqa: BLE001 - watchdog is best-effort, never blocks a sweep
        logger.debug("TaskFlow watchdog sweep skipped", exc_info=True)
