"""Read-only aggregated view over the fragmented subagent registry state.

A ``SubagentRun`` currently spans ~10 module-level dicts in this package, each
with its own lock (``memory._runs``, ``task_refs._task_refs``,
``yield_events._yield_events``, ``session_state._HITL_PENDING``,
``generation`` ...). Callers that need the full picture of one run must stitch
those modules together by hand.

This module is the first, non-breaking step toward D24: it centralizes that
stitching into a single read-only entry point WITHOUT relocating any state,
changing any lock, or altering any write path. Owning modules are resolved by
attribute at call time (``module.func``), so existing ``monkeypatch.setattr``
contracts on both functions and module-level dictionaries continue to work.

Private concurrency primitives (``_terminal_locks``, ``_cleanup_generations``,
``_root_work_tasks``) are deliberately NOT read here: exposing them would add
the very cross-module private coupling D19/D24 warn about. Views stay about
public, read-only state aggregation.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..types.registry import SubagentRunRecord
from . import generation, memory, session_state, task_refs, yield_events


@dataclass(frozen=True)
class SubagentRunView:
    """Point-in-time read-only aggregation of one run across registry modules."""

    run: SubagentRunRecord
    has_live_task: bool
    has_yield_event: bool
    is_hitl_pending: bool
    is_superseded: bool


def _aggregate(run: SubagentRunRecord) -> SubagentRunView:
    """Resolve cross-module state for a run; no locks are acquired by this module."""
    return SubagentRunView(
        run=run,
        has_live_task=task_refs.get_task(run.run_id) is not None,
        has_yield_event=yield_events.get_yield_event(run.child_session_key) is not None,
        is_hitl_pending=session_state.is_hitl_pending(run.child_session_key),
        is_superseded=generation.is_superseded_run(run),
    )


def get_run_view(run_id: str) -> SubagentRunView | None:
    """Aggregate the state of one run by ID, or None if no record exists."""
    run = memory.get(run_id)
    return None if run is None else _aggregate(run)


def get_run_view_by_child_session_key(child_session_key: str) -> SubagentRunView | None:
    """Aggregate the latest run for a child session key, or None."""
    run = memory.find_by_child_session_key(child_session_key)
    return None if run is None else _aggregate(run)


def list_run_views() -> list[SubagentRunView]:
    """Aggregate every in-memory run record (snapshot-like read, no lock held here)."""
    return [_aggregate(run) for run in memory.values()]
