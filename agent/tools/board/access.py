"""Board caller binding and access checks."""

from __future__ import annotations

from dataclasses import dataclass

from agent.tools.pub_base import tool_error
from agent.tools.subagent.registry.queries import get_run_by_child_session_key
from agent.tools.subagent.spawn.privilege import resolve_caller_session_key

from . import store_sqlite
from .scope import validate_board_id, validate_task_id


@dataclass(frozen=True, slots=True)
class BoardCaller:
    session_key: str
    board_id: str | None
    task_id: str | None


def resolve_board_caller(session_id: str) -> BoardCaller:
    """Resolve the caller's session key and optional board task binding."""
    key = resolve_caller_session_key(session_id)
    run = get_run_by_child_session_key(key) if key else None
    board_id = str(getattr(run, "board_id", None) or "").strip() or None
    task_id = str(getattr(run, "board_task_id", None) or "").strip() or None
    return BoardCaller(session_key=key, board_id=board_id, task_id=task_id)


def caller_author(caller: BoardCaller) -> str:
    """Stable short author label for comments/events."""
    key = caller.session_key or "unknown"
    key = key.removeprefix("agent:main:")
    return key if len(key) <= 40 else f"…{key[-40:]}"


def ensure_board_access(
    caller: BoardCaller,
    board_id: str,
    task_id: str,
    *,
    require_owned_task: bool = False,
) -> str | None:
    """Return an error JSON string when *caller* may not access the card."""
    try:
        board = validate_board_id(board_id)
        tid = validate_task_id(task_id)
    except ValueError as exc:
        return tool_error(str(exc))
    if caller.board_id and board != caller.board_id:
        return tool_error(f"cross-board access denied: caller belongs to {caller.board_id!r}")
    if require_owned_task and caller.board_id and caller.task_id != tid:
        return tool_error("board_attach is limited to the caller's own board task")
    if store_sqlite.get_task(board, tid) is None:
        return tool_error(f"board task not found: {board}/{tid}")
    return None
