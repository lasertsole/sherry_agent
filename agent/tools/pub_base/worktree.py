"""Throwaway git worktrees for verification forks.

A verification fork runs in an isolated worktree cut from the project's shadow
git snapshot (``refs/sherry/<hash>`` in the global bare store). The fork can
write new test files there without touching the user's working tree, and the
whole directory is removed in a ``finally`` block. Everything is fail-open: a
missing store, a failed git call or an unlinkable dependency dir yields ``None``
(or a no-op), never a broken fork.

The implementation lives here rather than in ``shadow_git.py`` (already >1k
lines); ``shadow_git`` re-exports the public functions so callers can keep
importing from there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from loguru import logger

from pub.git_head import shadow_head, shadow_store_root

__all__ = [
    "WORKTREE_ADD_TIMEOUT_S",
    "WORKTREE_REMOVE_TIMEOUT_S",
    "worktree_add",
    "worktree_remove",
    "worktree_prune",
    "worktree_orphan_dirs",
]

WORKTREE_ADD_TIMEOUT_S = 120.0
WORKTREE_REMOVE_TIMEOUT_S = 300.0

#: Bulk dirs excluded from shadow snapshots — link them from the source so the
#: worktree can import dependencies without copying GB-scale trees.
_DEP_LINK_NAMES = (".venv", "venv", "node_modules", ".tox", ".nox")


def _run_git(args: list[str], *, store: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    """Run git against the bare shadow store (no GIT_WORK_TREE / GIT_INDEX_FILE)."""
    env = {**os.environ, "GIT_DIR": str(store)}
    env.pop("GIT_WORK_TREE", None)
    env.pop("GIT_INDEX_FILE", None)
    return subprocess.run(
        ["git", *args],
        cwd=str(store),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _link_dependency_dirs(project_root: Path, worktree_dir: Path) -> None:
    """Link dependency dirs from the source project into the worktree (best-effort)."""
    for name in _DEP_LINK_NAMES:
        src = project_root / name
        dst = worktree_dir / name
        if not src.exists() or dst.exists():
            continue
        try:
            if os.name == "nt":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
                    capture_output=True,
                    timeout=15,
                    check=True,
                )
            else:
                os.symlink(src, dst, target_is_directory=True)
        except Exception as exc:  # noqa: BLE001 - best-effort link
            logger.debug("fork worktree: dependency link {} skipped: {}", name, exc)


def _worktree_rollback(store: Path, worktree_dir: Path) -> None:
    """ZCode-style rollback: force-remove, ``rm -rf``, then prune registrations."""
    try:
        _run_git(
            ["worktree", "remove", "--force", str(worktree_dir)],
            store=store,
            timeout=WORKTREE_REMOVE_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    shutil.rmtree(worktree_dir, ignore_errors=True)
    try:
        _run_git(["worktree", "prune"], store=store, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


def worktree_add(project_root: Path, session_id: str = "") -> Path | None:
    """Create a detached worktree from the project's current shadow snapshot.

    Returns the worktree path, or ``None`` if no snapshot exists or git failed
    (fail-open — a missing shadow store must not block verification).
    """
    del session_id  # reserved for per-session ref selection
    store = shadow_store_root()
    if not store.exists():
        return None
    head = shadow_head(project_root)
    if not head:
        return None

    worktree_dir = Path(tempfile.mkdtemp(prefix=f"sherry-fork-{uuid.uuid4().hex[:8]}-"))
    try:
        result = _run_git(
            ["worktree", "add", "--detach", str(worktree_dir), head],
            store=store,
            timeout=WORKTREE_ADD_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("worktree_add failed (fail-open): {}", exc)
        _worktree_rollback(store, worktree_dir)
        return None
    if result.returncode != 0:
        logger.warning("worktree_add failed: {}", (result.stderr or "")[:200])
        _worktree_rollback(store, worktree_dir)
        return None

    _link_dependency_dirs(project_root, worktree_dir)
    return worktree_dir


def worktree_remove(worktree_dir: Path) -> None:
    """Remove a worktree and its directory (best-effort, never raises)."""
    store = shadow_store_root()
    if store.exists():
        try:
            _run_git(
                ["worktree", "remove", "--force", str(worktree_dir)],
                store=store,
                timeout=WORKTREE_REMOVE_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    # Leftover dir (Windows file locks / git already forgot the registration).
    for _attempt in range(3):
        if not worktree_dir.exists():
            break
        shutil.rmtree(worktree_dir, ignore_errors=True)
        if worktree_dir.exists():
            time.sleep(1.0)
    if worktree_dir.exists():
        shutil.rmtree(worktree_dir, ignore_errors=True)
    logger.debug("fork worktree removed: {}", worktree_dir)


def worktree_prune() -> None:
    """Prune stale worktree registrations in the shared store (best-effort)."""
    store = shadow_store_root()
    if not store.exists():
        return
    try:
        _run_git(["worktree", "prune"], store=store, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("worktree prune failed (fail-open): {}", exc)


def worktree_orphan_dirs() -> list[Path]:
    """List unregistered ``sherry-fork-*`` dirs in the temp dir (startup recovery).

    An orphan is guarded by: realpath still under TEMP_DIR, not a symlink, and
    not present in ``git worktree list --porcelain`` (ZCode's orphan guard).
    """
    temp = Path(tempfile.gettempdir())
    candidates = [d for d in temp.glob("sherry-fork-*") if d.is_dir()]

    registered: set[str] = set()
    store = shadow_store_root()
    if store.exists():
        try:
            result = _run_git(["worktree", "list", "--porcelain"], store=store, timeout=15)
            if result.returncode == 0:
                for line in (result.stdout or "").splitlines():
                    if line.startswith("worktree "):
                        registered.add(os.path.normcase(os.path.realpath(line[9:].strip())))
        except (OSError, subprocess.SubprocessError):
            pass

    orphans: list[Path] = []
    for d in candidates:
        if d.is_symlink():
            continue
        real = os.path.realpath(d)
        try:
            Path(real).relative_to(os.path.realpath(temp))
        except ValueError:
            continue
        if os.path.normcase(real) in registered:
            continue
        orphans.append(d)
    return orphans
