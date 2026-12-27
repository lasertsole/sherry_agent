"""Board-binding and spawn-context stamp helpers for subagent spawn."""

from __future__ import annotations

from typing import Any


def resolve_board_binding(
    request: Any, requester_session_key: str
) -> tuple[str | None, str | None]:
    """Resolve explicit board fields first, then inherit from the requester run."""
    from ..registry import get_run_by_child_session_key

    requester_run = get_run_by_child_session_key(requester_session_key)
    board_id = (
        str(request.board_id or "").strip()
        or str(getattr(requester_run, "board_id", None) or "").strip()
        or None
    )
    board_task_id = (
        str(request.board_task_id or "").strip()
        or str(getattr(requester_run, "board_task_id", None) or "").strip()
        or None
    )
    return board_id, board_task_id


def stamp_spawn_context(state: Any, request: Any) -> None:
    """Stamp TaskFlow/expert runtime context after registration."""
    from .core import _stamp_expert_context, _stamp_taskflow_context

    _stamp_taskflow_context(state.child_session_key, request.flow_id, request.step_id)
    _stamp_expert_context(
        state.child_session_key,
        request.expert_id,
        iteration_budget=request.iteration_budget,
        max_output_tokens=request.max_output_tokens_override,
        context_window=request.context_window_override,
    )
