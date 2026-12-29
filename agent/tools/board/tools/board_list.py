"""board_list tool."""

from __future__ import annotations

import json

from langchain_core.tools import tool

from agent.tools.pub_base import SessionId

from .. import store_sqlite
from ._common import caller_for, check_board_scope, json_error, public_task


@tool("board_list")
def board_list(
    board_id: str,
    column: str | None = None,
    limit: int = 100,
    session_id: SessionId = "",
) -> str:
    """List board tasks, optionally filtered by column."""
    caller = caller_for(session_id)
    err = check_board_scope(caller, board_id)
    if err is not None:
        return err
    try:
        tasks = store_sqlite.list_tasks(board_id, column=column, limit=limit)
        return json.dumps(
            {"ok": True, "board_id": board_id, "tasks": [public_task(t) for t in tasks]},
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001
        return json_error(f"{type(exc).__name__}: {exc}")


board_list.metadata = {  # type: ignore[attr-defined]
    "scope": "both",
    "concurrent_safe": True,
    "idempotent": True,
    "side_effect_scope": "none",
    "subagent_roles": ["executor", "explore"],
}
