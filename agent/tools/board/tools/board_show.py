"""board_show tool."""

from __future__ import annotations

import json

from langchain_core.tools import tool

from agent.tools.pub_base import SessionId
from agent.tools.taskflow.clip import clip_text_head_tail

from .. import store_sqlite
from ..access import ensure_board_access
from ..context import PARENT_PER_DEP_CHARS, _parent_result_text
from ._common import caller_for, json_error, public_task


@tool("board_show")
def board_show(board_id: str, task_id: str, session_id: SessionId = "") -> str:
    """Read one board task (same board, read-only): fields, comments, parents, and attachments."""
    caller = caller_for(session_id)
    err = ensure_board_access(caller, board_id, task_id)
    if err is not None:
        return err
    try:
        task = store_sqlite.get_task(board_id, task_id)
        if task is None:
            return json_error(f"board task not found: {board_id}/{task_id}")
        parents = []
        for parent in store_sqlite.list_direct_parent_tasks(board_id, task_id):
            text = _parent_result_text(parent)
            handoff = (parent.get("metadata") or {}).get("handoff")
            if handoff is not None:
                rendered = json.dumps(handoff, ensure_ascii=False, default=str)
                if len(rendered) > PARENT_PER_DEP_CHARS:
                    handoff = clip_text_head_tail(rendered, PARENT_PER_DEP_CHARS)
            parents.append(
                {
                    "task_id": parent["task_id"],
                    "result": clip_text_head_tail(text, PARENT_PER_DEP_CHARS),
                    "handoff": handoff,
                }
            )
        comments = store_sqlite.list_task_comments(board_id, task_id)
        attachments = store_sqlite.list_task_attachments(board_id, task_id)
        return json.dumps(
            {
                "ok": True,
                "task": public_task(task),
                "comments": comments,
                "attachments": attachments,
                "parents": parents,
            },
            ensure_ascii=False,
            default=str,
        )
    except Exception as exc:  # noqa: BLE001
        return json_error(f"{type(exc).__name__}: {exc}")


board_show.metadata = {  # type: ignore[attr-defined]
    "scope": "both",
    "concurrent_safe": True,
    "idempotent": True,
    "side_effect_scope": "none",
    "subagent_roles": ["executor", "explore"],
}
