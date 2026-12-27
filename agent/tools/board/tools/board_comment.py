"""board_comment tool."""

from __future__ import annotations

from langchain_core.tools import tool

from agent.tools.pub_base import SessionId
from config.features import COORDINATION

from .. import store_sqlite
from ..access import caller_author, ensure_board_access
from ._common import caller_for, json_error, json_ok


@tool("board_comment")
def board_comment(
    board_id: str,
    task_id: str,
    body: str,
    author: str = "",
    session_id: SessionId = "",
) -> str:
    """Append a handoff/decision comment to any card in the same board (never changes task state)."""
    caller = caller_for(session_id)
    err = ensure_board_access(caller, board_id, task_id)
    if err is not None:
        return err
    text = str(body or "").strip()
    if not text:
        return json_error("comment body is required")
    limit = int(COORDINATION["max_text_chars"])
    truncated = len(text) > limit
    if truncated:
        text = text[:limit]
    actor = str(author or "").strip() or caller_author(caller)
    try:
        event_id = store_sqlite.add_task_comment(board_id, task_id, actor, text)
        return json_ok(
            {
                "board_id": board_id,
                "task_id": task_id,
                "event_id": event_id,
                "author": actor,
                "truncated": truncated,
            }
        )
    except Exception as exc:  # noqa: BLE001
        return json_error(f"{type(exc).__name__}: {exc}")


board_comment.metadata = {  # type: ignore[attr-defined]
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "system",
    "subagent_roles": ["executor", "explore"],
}
