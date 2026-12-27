"""Board Dispatcher: claim ready tasks and hand them to the existing spawn path."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from . import store_sqlite
from .context import compose_board_task_prompt
from .scope import validate_board_id, validate_task_id
from .workflow import is_ready

DEFAULT_REQUESTER_SESSION_KEY = "agent:main:session:board-dispatcher"


@dataclass(frozen=True, slots=True)
class DispatchResult:
    board_id: str
    task_id: str
    status: str
    run_id: str | None = None
    child_session_key: str | None = None
    error: str = ""


async def _default_spawn(**kwargs: Any) -> Any:
    from agent.tools.subagent import spawn_subagent_direct

    return await spawn_subagent_direct(**kwargs)


def _value(result: Any, key: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(key, default)
    return getattr(result, key, default)


async def dispatch_once(
    board_id: str,
    *,
    spawn_fn: Callable[..., Awaitable[Any]] | None = None,
    requester_session_key: str = DEFAULT_REQUESTER_SESSION_KEY,
    limit: int = 50,
    task_id: str | None = None,
) -> list[DispatchResult]:
    """Claim and spawn ready tasks for one board, optionally narrowed to one task."""
    board = validate_board_id(board_id)
    only_task = validate_task_id(task_id) if task_id else None
    spawn = spawn_fn or _default_spawn
    tasks = store_sqlite.list_tasks(board, limit=500)
    columns = {str(t["task_id"]): str(t["column"]) for t in tasks}
    ready = [t for t in tasks if is_ready(t, columns)][: max(1, min(int(limit), 500))]
    if only_task is not None:
        ready = [t for t in ready if str(t["task_id"]) == only_task][:1]
    results: list[DispatchResult] = []
    for task in ready:
        task_id = str(task["task_id"])
        owner = f"dispatcher-{uuid.uuid4().hex[:12]}"
        if not store_sqlite.claim_task(board, task_id, owner):
            continue
        try:
            prompt = compose_board_task_prompt(board, task_id, str(task.get("body") or ""))
            result = await spawn(
                task=prompt,
                requester_session_key=requester_session_key,
                functional_role_hint=str(task.get("functional_role") or "executor"),
                expert_id=task.get("expert_id") or None,
                board_id=board,
                board_task_id=task_id,
            )
            status = str(_value(result, "status", "") or "")
            child_key = str(_value(result, "child_session_key", "") or "")
            run_id = str(_value(result, "run_id", "") or "")
            if status != "accepted" or not child_key or not run_id:
                error = str(_value(result, "error", "") or f"spawn status={status!r}")
                store_sqlite.mark_task_blocked(board, task_id, f"spawn failed: {error}")
                results.append(DispatchResult(board, task_id, "blocked", error=error))
                continue
            store_sqlite.mark_task_running(
                board,
                task_id,
                run_id,
                flow_id=task.get("flow_id"),
                session_id=child_key,
            )
            results.append(
                DispatchResult(
                    board, task_id, "dispatched", run_id=run_id, child_session_key=child_key
                )
            )
        except Exception as exc:  # noqa: BLE001 - one task failure must not stop the batch
            logger.warning("board dispatch failed for {}/{}: {}", board, task_id, exc)
            try:
                store_sqlite.mark_task_blocked(board, task_id, f"dispatch error: {exc}")
            except Exception:  # noqa: BLE001 - already blocked/conflict; release best-effort
                store_sqlite.release_claim(board, task_id)
            results.append(
                DispatchResult(board, task_id, "blocked", error=f"{type(exc).__name__}: {exc}")
            )
    return results


async def process_board_queue() -> dict[str, int]:
    """Sweeper hook: reconcile existing boards, then dispatch ready queued tasks."""
    if not store_sqlite.board_tables_exist():
        return {"boards": 0, "dispatched": 0}
    from .reconcile import reconcile_board_tasks

    boards = store_sqlite.list_boards()
    dispatched = 0
    for board in boards:
        await reconcile_board_tasks(board)
        results = await dispatch_once(board)
        dispatched += sum(1 for r in results if r.status == "dispatched")
    return {"boards": len(boards), "dispatched": dispatched}
