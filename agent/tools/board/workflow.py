"""Board task state machine (5 columns)."""

from __future__ import annotations

from enum import StrEnum


class BoardColumn(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    BLOCKED = "blocked"
    DONE = "done"
    CANCELLED = "cancelled"


class BoardError(Exception):
    """Base error for board validation/state operations."""


class BoardTransitionError(BoardError):
    """Illegal board column transition."""


TERMINAL_COLUMNS = frozenset({BoardColumn.DONE, BoardColumn.CANCELLED})

#: Kernel transitions (dispatcher/reconciler only).
_KERNEL_TRANSITIONS: dict[BoardColumn, frozenset[BoardColumn]] = {
    BoardColumn.QUEUED: frozenset({BoardColumn.RUNNING, BoardColumn.BLOCKED}),
    BoardColumn.RUNNING: frozenset({BoardColumn.DONE, BoardColumn.BLOCKED, BoardColumn.CANCELLED}),
    BoardColumn.BLOCKED: frozenset({BoardColumn.QUEUED}),
    BoardColumn.DONE: frozenset(),
    BoardColumn.CANCELLED: frozenset(),
}

#: Manual transitions allowed through board_move/user API.
_USER_TRANSITIONS: dict[BoardColumn, frozenset[BoardColumn]] = {
    BoardColumn.BLOCKED: frozenset({BoardColumn.QUEUED, BoardColumn.CANCELLED}),
    BoardColumn.QUEUED: frozenset({BoardColumn.CANCELLED}),
}


def validate_transition(
    current: BoardColumn | str,
    target: BoardColumn | str,
    *,
    kernel: bool = False,
) -> None:
    """Raise :class:`BoardTransitionError` when the transition is not allowed."""
    try:
        source = BoardColumn(str(current))
        dest = BoardColumn(str(target))
    except ValueError as exc:
        raise BoardTransitionError(f"unknown board column: {current!r} -> {target!r}") from exc
    if source == dest:
        return
    allowed = _KERNEL_TRANSITIONS.get(source, frozenset())
    if not kernel:
        allowed = _USER_TRANSITIONS.get(source, frozenset())
    if dest not in allowed:
        mode = "kernel" if kernel else "user"
        raise BoardTransitionError(
            f"illegal {mode} board transition: {source.value} -> {dest.value}"
        )


def is_ready(task: dict, dependency_columns: dict[str, str]) -> bool:
    """A queued task with every dependency done and no active claim is ready."""
    if str(task.get("column") or "") != BoardColumn.QUEUED.value:
        return False
    if task.get("claim_owner") or task.get("run_id"):
        return False
    return all(
        str(dependency_columns.get(dep) or "") == BoardColumn.DONE.value
        for dep in (task.get("depends_on") or [])
    )
