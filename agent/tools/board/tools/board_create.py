"""board_create tool."""

from __future__ import annotations


from langchain_core.tools import tool

from agent.tools.pub_base import SessionId

from .. import store_sqlite
from ._common import caller_for, check_board_scope, json_error, json_ok, public_task


@tool("board_create")
def board_create(
    board_id: str,
    title: str,
    body: str = "",
    task_id: str | None = None,
    functional_role: str = "executor",
    expert_id: str | None = None,
    priority: int = 0,
    depends_on: list[str] | None = None,
    session_id: SessionId = "",
) -> str:
    """Create a queued board task (optionally depending on existing tasks in the same board)."""
    caller = caller_for(session_id)
    err = check_board_scope(caller, board_id)
    if err is not None:
        return err
    try:
        task = store_sqlite.create_task(
            board_id,
            title,
            body,
            task_id=task_id,
            functional_role=functional_role,
            expert_id=expert_id,
            priority=priority,
            depends_on=depends_on,
            actor=caller.session_key or "board_create",
        )
        return json_ok({"task": public_task(task)})
    except Exception as exc:  # noqa: BLE001 - tool error contract
        return json_error(f"{type(exc).__name__}: {exc}")


board_create.metadata = {  # type: ignore[attr-defined]
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "system",
    "subagent_roles": ["executor", "explore"],
}
