"""Worktree drift reminder: warn a fork/subagent when its base is stale."""

from typing import TypedDict


class WorktreeDriftConfig(TypedDict):
    """Worktree-drift reminder switches and caps."""

    enabled: bool
    cooldown_turns: int
    max_paths: int


WORKTREE_DRIFT: WorktreeDriftConfig = {
    "enabled": True,
    "cooldown_turns": 5,
    "max_paths": 10,
}
