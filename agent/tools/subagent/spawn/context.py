"""Spawn-context stamp helpers for subagent spawn."""

from __future__ import annotations

from typing import Any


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
