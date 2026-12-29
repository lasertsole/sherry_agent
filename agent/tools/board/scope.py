"""Board id/task id validation and the active board ContextVar."""

from __future__ import annotations

import re
from contextvars import ContextVar, Token

BOARD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def validate_board_id(board_id: str) -> str:
    value = str(board_id or "").strip()
    if not value or not BOARD_ID_RE.match(value):
        raise ValueError(
            f"invalid board_id {board_id!r}: use lowercase letters, digits, '_' or '-'"
        )
    return value


def validate_task_id(task_id: str) -> str:
    value = str(task_id or "").strip()
    if not value or not TASK_ID_RE.match(value) or ".." in value:
        raise ValueError(
            f"invalid task_id {task_id!r}: use 1-128 chars of letters, digits, '.', '_' or '-'"
        )
    return value


class BoardScope:
    """ContextVar-backed active board id."""

    _current: ContextVar[str | None] = ContextVar("board_scope_current", default=None)

    @classmethod
    def current(cls) -> str | None:
        return cls._current.get()

    @classmethod
    def set(cls, board_id: str) -> Token[str | None]:
        return cls._current.set(validate_board_id(board_id))

    @classmethod
    def reset(cls, token: Token[str | None]) -> None:
        cls._current.reset(token)

    @classmethod
    def require(cls, board_id: str | None = None) -> str:
        value = board_id if board_id is not None else cls.current()
        if not value:
            raise ValueError("board_id is required")
        return validate_board_id(value)
