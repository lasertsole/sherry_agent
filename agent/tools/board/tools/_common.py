"""Shared helpers for board tools."""

from __future__ import annotations

import json
from typing import Any

from agent.tools.pub_base import tool_error

from ..access import BoardCaller, resolve_board_caller
from ..scope import validate_board_id
from ..types import BoardTask


def json_ok(payload: dict[str, Any]) -> str:
    return json.dumps({"ok": True, **payload}, ensure_ascii=False, default=str)


def json_error(message: str) -> str:
    return tool_error(message)


def caller_for(session_id: str) -> BoardCaller:
    return resolve_board_caller(session_id)


def check_board_scope(caller: BoardCaller, board_id: str) -> str | None:
    try:
        board = validate_board_id(board_id)
    except ValueError as exc:
        return tool_error(str(exc))
    if caller.board_id and board != caller.board_id:
        return tool_error(f"cross-board access denied: caller belongs to {caller.board_id!r}")
    return None


def public_task(task: dict[str, Any]) -> dict[str, Any]:
    base = BoardTask.model_validate(
        {key: task[key] for key in BoardTask.model_fields if key in task}
    ).public_dict()
    base["depends_on"] = list(task.get("depends_on") or [])
    base["metadata"] = dict(task.get("metadata") or {})
    return base
