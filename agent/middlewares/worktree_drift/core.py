"""Detect when a worktree-backed session's base is behind the project's latest.

All git reads are fail-open: a missing store, a deleted worktree or a broken git
command yields None (no reminder). A reminder is advisory; it must never break
an agent turn.
"""

from __future__ import annotations

import asyncio
import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage
from loguru import logger

from config.features import WORKTREE_DRIFT
from pub.func.message.system_reminder import system_reminder_metadata, wrap_reminder
from runtime.session.worktree import read_worktree_session

__all__ = [
    "WorktreeDrift",
    "WorktreeDriftReminder",
    "format_worktree_drift",
    "worktree_drift",
]


@dataclass(frozen=True)
class WorktreeDrift:
    base_sha: str
    latest_sha: str
    changed_paths: tuple[str, ...]
    behind: bool


def _worktree_head(worktree_dir: str, fallback: str) -> str:
    if not worktree_dir:
        return fallback
    try:
        result = subprocess.run(
            ["git", "-C", worktree_dir, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return fallback
    value = result.stdout.strip() if result.returncode == 0 else ""
    return value or fallback


def _is_ancestor(store_sha: str, head_sha: str, project_root: Path) -> bool:
    """True when latest is already contained in the worktree HEAD (not behind)."""
    from agent.tools.pub_base.shadow_git import run_shadow

    try:
        result = run_shadow(
            project_root,
            ["merge-base", "--is-ancestor", store_sha, head_sha],
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def worktree_drift(session_id: str) -> WorktreeDrift | None:
    """Return the drift for a worktree-backed session, or None (fail-open)."""
    try:
        info = read_worktree_session(session_id)
        if info is None:
            return None
        from pub.git_head import shadow_head

        project_root = Path(info["source_root"])
        latest = shadow_head(project_root)
        if not latest or not info["base_sha"]:
            return None
        head = _worktree_head(info["worktree_dir"], info["base_sha"])
        if latest == head or _is_ancestor(latest, head, project_root):
            return None
        from agent.tools.pub_base.shadow_git import diff_between_commits_with_status

        entries = diff_between_commits_with_status(
            project_root,
            info["base_sha"],
            latest,
            cap=int(WORKTREE_DRIFT["max_paths"]),
        )
        changed = tuple(path for _status, path, _renamed in entries)
        return WorktreeDrift(
            base_sha=info["base_sha"],
            latest_sha=latest,
            changed_paths=changed,
            behind=True,
        )
    except Exception:  # noqa: BLE001 - advisory reminder, never load-bearing
        logger.debug("worktree_drift failed (fail-open): session={}", session_id)
        return None


def format_worktree_drift(drift: WorktreeDrift) -> str:
    """Render the advisory reminder text."""
    paths = ", ".join(drift.changed_paths) or "(paths unavailable)"
    base = drift.base_sha[:12]
    latest = drift.latest_sha[:12]
    return (
        "[WORKTREE DRIFT — your worktree base is behind the project's latest commit]\n"
        f"Your worktree was cut at {base} and does not include {latest}.\n"
        f"Changed since your base ({len(drift.changed_paths)} file(s)): {paths}\n"
        "Review the difference now and integrate it before finishing:\n"
        f'  terminal("git diff {base}..{latest} --stat")\n'
        "Then cherry-pick your commits (or re-apply your working-tree changes) "
        "onto the latest base. Do not complete work on a stale base."
    )


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class WorktreeDriftReminder(AgentMiddleware):
    """Inject a transient worktree-drift reminder into model requests.

    Request-level (``request.override(messages=...)``) so nothing is written to
    the checkpoint. Cooldown is N model calls per session; identical content is
    not repeated. Fail-open on every error.
    """

    def __init__(self) -> None:
        super().__init__()
        self._state: dict[str, dict[str, Any]] = {}

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        session_id = str((getattr(request, "state", None) or {}).get("session_id") or "")
        if not session_id or not WORKTREE_DRIFT["enabled"]:
            return await handler(request)
        st = self._state.setdefault(session_id, {"turn": 0, "hash": "", "last_turn": 0})
        st["turn"] += 1
        cooldown = int(WORKTREE_DRIFT["cooldown_turns"])
        try:
            drift = await asyncio.to_thread(worktree_drift, session_id)
            if drift is None:
                return await handler(request)
            content = wrap_reminder("worktree_drift", format_worktree_drift(drift))
            digest = _hash(content)
            last = st.get("last_turn", 0)
            elapsed = st["turn"] - last
            # First observation injects immediately; afterwards, respect both
            # the cooldown and the content hash (an unchanged drift is noise).
            if last and (elapsed < cooldown or digest == st["hash"]):
                return await handler(request)
            st["hash"] = digest
            st["last_turn"] = st["turn"]
            reminder = HumanMessage(
                content=content,
                metadata=system_reminder_metadata("worktree_drift"),
            )
            return await handler(request.override(messages=[*request.messages, reminder]))
        except Exception:  # noqa: BLE001 - fail-open
            logger.debug("WorktreeDriftReminder failed (fail-open): {}", session_id)
            return await handler(request)
