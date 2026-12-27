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


async def sweep_board_queue() -> None:
    """Reconcile linked board runs/flows and dispatch ready queued tasks."""
    try:
        from agent.tools.board.dispatcher import process_board_queue

        board_stats = await process_board_queue()
        if board_stats.get("dispatched"):
            logger.info("Sweeper: board queue {}", board_stats)
    except Exception:  # noqa: BLE001 - board queue is best-effort in the sweep
        logger.debug("Sweeper: board queue hook skipped", exc_info=True)
