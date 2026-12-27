"""Reconcile board rows with existing subagent runs and TaskFlow flows."""

from __future__ import annotations

import time
from typing import Any

from loguru import logger

from . import store_sqlite
from .scope import validate_board_id

_FLOW_DONE = "done"
_FLOW_TERMINAL_NON_DONE = frozenset({"failed", "cancelled"})


def _run_outcome(run: Any) -> tuple[bool, str]:
    """Return ``(is_terminal, ok_or_error)`` for a SubagentRunRecord."""
    from agent.tools.subagent.types.registry import ExecutionStatus, RunOutcomeStatus

    execution = getattr(run, "execution", None)
    if execution is None or execution.status != ExecutionStatus.TERMINAL:
        return False, ""
    outcome = getattr(execution, "outcome", None)
    status = getattr(outcome, "status", None)
    if status == RunOutcomeStatus.OK:
        return True, "ok"
    error = str(getattr(outcome, "error", "") or "")
    return True, error or str(getattr(status, "value", status) or "failed")


def _flow_state(flow_id: str) -> str | None:
    """``done`` / ``blocked`` / ``running`` for a linked flow, or None if absent."""
    try:
        from agent.tools.taskflow.registry.store_sqlite import get_flow_by_id_sync

        flow = get_flow_by_id_sync(flow_id)
    except Exception:  # noqa: BLE001 - flow lookup is best-effort
        logger.debug("board reconcile flow lookup failed for {}", flow_id, exc_info=True)
        return None
    if not flow:
        return None
    status = str(flow.get("status") or "")
    if status == _FLOW_DONE:
        return "done"
    if status in _FLOW_TERMINAL_NON_DONE:
        return "blocked"
    return "running"


def _snapshot_result(run: Any) -> tuple[str | None, dict[str, Any] | None]:
    completion = getattr(run, "completion", None)
    if completion is None:
        return None, None
    return completion.result_text, completion.handoff


async def reconcile_board_tasks(board_id: str | None = None) -> dict[str, int]:
    """Synchronize running board tasks and reclaim expired un-spawned claims."""
    boards = [validate_board_id(board_id)] if board_id else store_sqlite.list_boards()
    stats = {"done": 0, "blocked": 0, "reclaimed": 0, "running": 0}
    from agent.tools.subagent.registry import get_run

    for board in boards:
        for task in store_sqlite.list_running_tasks(board):
            task_id = str(task["task_id"])
            run_id = str(task.get("run_id") or "")
            flow_id = str(task.get("flow_id") or "")
            if flow_id:
                state = _flow_state(flow_id)
                if state == "running":
                    stats["running"] += 1
                    continue
                if state == "blocked":
                    store_sqlite.mark_task_blocked(board, task_id, "flow_failed")
                    stats["blocked"] += 1
                    continue
                if state == "done":
                    result, handoff = (None, None)
                    if run_id:
                        run = get_run(run_id)
                        if run is not None:
                            result, handoff = _snapshot_result(run)
                    store_sqlite.mark_task_done(
                        board, task_id, result=result, handoff=handoff, flow_id=flow_id
                    )
                    stats["done"] += 1
                    continue
            run = get_run(run_id) if run_id else None
            if run is None:
                store_sqlite.mark_task_blocked(board, task_id, "run_missing")
                stats["blocked"] += 1
                continue
            terminal, detail = _run_outcome(run)
            if not terminal:
                stats["running"] += 1
                continue
            if detail == "ok":
                result, handoff = _snapshot_result(run)
                store_sqlite.mark_task_done(
                    board, task_id, result=result, handoff=handoff, flow_id=flow_id or None
                )
                stats["done"] += 1
            else:
                store_sqlite.mark_task_blocked(board, task_id, f"run_{detail}")
                stats["blocked"] += 1
        for task in store_sqlite.list_expired_unspawned_claims(board, now=time.time()):
            task_id = str(task["task_id"])
            if store_sqlite.release_claim(board, task_id, actor="sweeper"):
                store_sqlite.add_task_event(
                    board,
                    task_id,
                    "claim_reclaimed",
                    actor="sweeper",
                    payload={"reason": "claim_ttl_expired"},
                )
                stats["reclaimed"] += 1
    return stats
