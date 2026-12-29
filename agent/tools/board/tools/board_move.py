"""board_move tool."""

from __future__ import annotations

from langchain_core.tools import tool

from agent.tools.pub_base import SessionId

from .. import store_sqlite
from ._common import caller_for, check_board_scope, json_error, json_ok, public_task  # noqa: F401


@tool("board_move")
def board_move(
    board_id: str,
    task_id: str,
    target: str,
    expected_updated_at: float | None = None,
    reason: str = "",
    session_id: SessionId = "",
) -> str:
    """Move a board task between manual columns (blocked->queued requeue, queued/blocked->cancelled)."""
    caller = caller_for(session_id)
    err = check_board_scope(caller, board_id)
    if err is not None:
        return err
    try:
        task = store_sqlite.move_task(
            board_id,
            task_id,
            target,
            expected_updated_at=expected_updated_at,
            actor=caller.session_key or "board_move",
            reason=reason,
        )
        return json_ok({"task": public_task(task)})
    except Exception as exc:  # noqa: BLE001
        return json_error(f"{type(exc).__name__}: {exc}")


board_move.metadata = {  # type: ignore[attr-defined]
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "system",
    "subagent_roles": ["executor", "explore"],
}
