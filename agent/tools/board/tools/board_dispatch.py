"""board_dispatch tool."""

from __future__ import annotations

import json

from langchain_core.tools import tool

from agent.tools.pub_base import SessionId

from ..dispatcher import dispatch_once
from ..scope import validate_board_id
from ._common import caller_for, check_board_scope, json_error


@tool("board_dispatch")
async def board_dispatch(board_id: str, session_id: SessionId = "") -> str:
    """Dispatch ready queued tasks on a board using the existing subagent spawn path."""
    caller = caller_for(session_id)
    err = check_board_scope(caller, board_id)
    if err is not None:
        return err
    try:
        board = validate_board_id(board_id)
        results = await dispatch_once(board)
        return json.dumps(
            {
                "ok": True,
                "board_id": board,
                "dispatched": sum(1 for r in results if r.status == "dispatched"),
                "results": [
                    {
                        "task_id": r.task_id,
                        "status": r.status,
                        "run_id": r.run_id,
                        "child_session_key": r.child_session_key,
                        "error": r.error,
                    }
                    for r in results
                ],
            },
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001
        return json_error(f"{type(exc).__name__}: {exc}")


board_dispatch.metadata = {  # type: ignore[attr-defined]
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "system",
    "subagent_roles": ["executor", "explore"],
}
