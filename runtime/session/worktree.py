"""Worktree session registry: which sessions run in a worktree and from what base.

Dual-written (memory + durable DB) so the drift check still works after a
process restart. Everything is fail-open: a broken register read returns None.
"""

from __future__ import annotations

from typing import Any

from runtime.session.state_keys import StateKey
from runtime.session.state_register import state_register_db, state_register_mem

__all__ = [
    "register_worktree_session",
    "read_worktree_session",
    "clear_worktree_session",
]


def register_worktree_session(
    session_id: str, *, source_root: str, base_sha: str, worktree_dir: str
) -> None:
    """Record a worktree-backed session (mem + DB dual write)."""
    values = {
        StateKey.WORKTREE_SOURCE: source_root,
        StateKey.WORKTREE_BASE_SHA: base_sha,
        StateKey.WORKTREE_DIR: worktree_dir,
    }
    for key, value in values.items():
        state_register_mem.set_state(session_id, key, value)
        state_register_db.set_state(session_id, key, value)


def read_worktree_session(session_id: str) -> dict[str, Any] | None:
    """Read the worktree registration, or None when the session is not worktree-backed."""
    source = state_register_mem.get_state(session_id, StateKey.WORKTREE_SOURCE)
    if source is None:
        source = state_register_db.get_state(session_id, StateKey.WORKTREE_SOURCE)
    if not source:
        return None
    base = state_register_mem.get_state(session_id, StateKey.WORKTREE_BASE_SHA)
    if base is None:
        base = state_register_db.get_state(session_id, StateKey.WORKTREE_BASE_SHA)
    directory = state_register_mem.get_state(session_id, StateKey.WORKTREE_DIR)
    if directory is None:
        directory = state_register_db.get_state(session_id, StateKey.WORKTREE_DIR)
    return {
        "source_root": str(source),
        "base_sha": str(base or ""),
        "worktree_dir": str(directory or ""),
    }


def clear_worktree_session(session_id: str) -> None:
    """Drop a session's worktree registration (mem + DB)."""
    for key in (
        StateKey.WORKTREE_SOURCE,
        StateKey.WORKTREE_BASE_SHA,
        StateKey.WORKTREE_DIR,
    ):
        state_register_mem.delete_state(session_id, key)
        state_register_db.delete_state(session_id, key)
