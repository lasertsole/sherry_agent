"""Shadow git snapshots in one global bare store, one chain per project.

Every sherry write takes a snapshot through ``GIT_DIR``/``GIT_WORK_TREE``/
``GIT_INDEX_FILE`` isolation. The store is ``APP_HOME/checkpoints/store`` (or
the ``store_dir``/``SHERRY_SHADOW_GIT_DIR`` override); each project owns
``refs/sherry/<hash>``, ``indexes/<hash>`` and ``projects/<hash>.json``. The
user's ``.git`` is never initialized, staged, committed, reset, checked out or
used for a worktree. Snapshots are fail-open: a broken shadow store never blocks
a write.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Iterable, Iterator
from typing import Any

from loguru import logger

from config.features import SHADOW_GIT, SUBAGENT_ISOLATION
from pub.git_head import (
    SHADOW_REF,
    shadow_hash,
    shadow_head,
    shadow_ref,
    shadow_store_root,
)

__all__ = [
    "SHADOW_REF",
    "SnapshotToken",
    "WorkspaceMemento",
    "diff_between_commits",
    "diff_between_commits_with_status",
    "dirty_paths",
    "ensure_checkpoint",
    "floor_for",
    "flow_checkpoint",
    "list_checkpoints",
    "list_restorable_files",
    "new_turn",
    "read_commit_diff",
    "read_commit_files",
    "restore_checkpoint",
    "restore_flow",
    "restore_to_turn",
    "run_shadow",
    "shadow_env",
    "shadow_hash",
    "shadow_head",
    "shadow_index",
    "shadow_meta",
    "shadow_ref",
    "shadow_store",
    "shadow_store_root",
    "ShadowGit",
    "ShadowGitState",
    "get_shadow_git",
    "set_shadow_git",
    "take_snapshot",
    # Worktree helpers live in agent.tools.pub_base.worktree (this module was
    # already >1k lines); re-exported here so callers can import from either.
    "worktree_add",
    "worktree_remove",
    "worktree_prune",
    "worktree_orphan_dirs",
]

_COMMIT_MSG_PREFIX = "sherry|"

#: Bound for the post-restore deletion pass (a runaway diff must not stall the
#: edit turn on thousands of unlinks).
_MAX_RESTORE_DELETIONS = 500


def _root_key(project_root: Path) -> str:
    return str(project_root.resolve())


class ShadowGitState:
    """All mutable process state for shadow-git snapshots, held as one object.

    Replaces ten module-level globals so tests can inject a clean state holder
    through :func:`set_shadow_git` / :meth:`ShadowGitState.reset` instead of
    monkeypatching module attributes.
    """

    def __init__(self) -> None:
        self.boot_id = uuid.uuid4().hex
        #: (session, root) pairs already snapshotted in the current turn.
        self.dedup: set[tuple[str, str]] = set()
        self.turn_counts: dict[str, int] = {}
        self.floors: dict[tuple[str, str], dict[str, Any]] = {}
        self.floors_loaded: set[str] = set()
        self.floors_lock = threading.RLock()
        self.store_lock = threading.RLock()
        self.writers_lock = threading.Lock()
        self.active_writers: dict[str, int] = {}
        self.frozen: set[str] = set()

    def reset(self) -> None:
        """Clear all per-session/per-root bookkeeping (test isolation)."""
        with self.floors_lock, self.writers_lock:
            self.dedup.clear()
            self.turn_counts.clear()
            self.floors.clear()
            self.floors_loaded.clear()
            self.active_writers.clear()
            self.frozen.clear()


class ShadowGit:
    """Shadow-git snapshot engine: one injectable state holder + ordered operations.

    All snapshot/floor/prune/restore logic lives on this class; the module-level
    functions below are thin, signature-preserving forwards to the active
    instance so existing call sites and ``__all__`` stay intact. The boot id is
    process-relative (turn numbers are process-relative counters), so a floor
    persisted by a previous process is discarded on load.
    """

    def __init__(self, state: ShadowGitState | None = None) -> None:
        self.state = state if state is not None else ShadowGitState()

    def shadow_store(self, project_root: Path) -> Path:
        """The GLOBAL shared shadow store (one bare repo for every project)."""
        del project_root  # kept in the signature for call-site compatibility
        return shadow_store_root()

    def shadow_index(self, project_root: Path) -> Path:
        """This project's private git index inside the shared store."""
        return self.shadow_store(project_root) / "indexes" / shadow_hash(project_root)

    def shadow_meta(self, project_root: Path) -> Path:
        """This project's ``projects/<hash>.json`` metadata file."""
        return self.shadow_store(project_root) / "projects" / f"{shadow_hash(project_root)}.json"

    def is_frozen(self, project_root: Path) -> bool:
        """True while the eval teardown has frozen snapshots for this root."""
        with self.state.writers_lock:
            return _root_key(project_root) in self.state.frozen

    def freeze(self, project_root: Path) -> None:
        """Stop new snapshots/restores for this root (idempotent)."""
        with self.state.writers_lock:
            self.state.frozen.add(_root_key(project_root))

    def unfreeze(self, project_root: Path) -> None:
        """Re-allow snapshots/restores for this root (idempotent)."""
        with self.state.writers_lock:
            self.state.frozen.discard(_root_key(project_root))

    def active_writers(self, project_root: Path) -> int:
        """Number of in-flight snapshot/restore operations for this root."""
        with self.state.writers_lock:
            return self.state.active_writers.get(_root_key(project_root), 0)

    def wait_for_idle(self, project_root: Path, *, timeout: float = 5.0) -> bool:
        """Wait until no snapshot/restore is in flight; False on timeout."""
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            if self.active_writers(project_root) == 0:
                return True
            time.sleep(0.01)
        return self.active_writers(project_root) == 0

    @contextmanager
    def _writer(self, project_root: Path) -> Iterator[bool]:
        """Count one writer; yield False when the root is frozen."""
        key = _root_key(project_root)
        with self.state.writers_lock:
            if key in self.state.frozen:
                yield False
                return
            self.state.active_writers[key] = self.state.active_writers.get(key, 0) + 1
        try:
            yield True
        finally:
            with self.state.writers_lock:
                remaining = self.state.active_writers.get(key, 1) - 1
                if remaining > 0:
                    self.state.active_writers[key] = remaining
                else:
                    self.state.active_writers.pop(key, None)

    def _write_exclude(self, store: Path, *, force: bool = False) -> None:
        """Write the shared exclude file (force on init; idempotent afterwards)."""
        info = store / "info"
        info.mkdir(parents=True, exist_ok=True)
        exclude = info / "exclude"
        if not force and exclude.exists():
            try:
                if "sherry shadow-git" in exclude.read_text(encoding="utf-8", errors="ignore"):
                    return
            except OSError:
                pass
        patterns = [
            ".git/",
            *SUBAGENT_ISOLATION["deny_patterns"],
        ]
        exclude.write_text(
            "# sherry shadow-git: never snapshotted (secrets, bulk, repository state)\n"
            + "\n".join(patterns)
            + "\n",
            encoding="utf-8",
        )

    def _migrate_legacy_store(self, project_root: Path) -> None:
        """Import one legacy ``<root>/.sherry/shadow-git`` chain into the shared repo.

        Lazy and fail-open: only called when the project has no
        ``projects/<hash>.json`` yet. The legacy bare repo is kept as
        ``.sherry/shadow-git.migrated`` (never deleted). The legacy ``boot`` value is
        copied verbatim; the next process load discards its floors exactly like any
        other previous-boot floor set.
        """
        if not bool(SHADOW_GIT.get("migrate_legacy", True)):
            return
        root = project_root.resolve()
        meta = self.shadow_meta(root)
        if meta.exists():
            return
        legacy = root / ".sherry" / "shadow-git"
        if not (legacy / "HEAD").exists():
            return

        store = self.shadow_store(root)
        ref = shadow_ref(root)
        try:
            fetch = subprocess.run(
                [
                    "git",
                    "--git-dir",
                    str(store),
                    "fetch",
                    "--no-tags",
                    "--force",
                    str(legacy),
                    f"+refs/heads/main:{ref}",
                ],
                capture_output=True,
                text=True,
                timeout=SHADOW_GIT["git_timeout_s"],
            )
            if fetch.returncode != 0:
                logger.warning(
                    "shadow git: legacy migration fetch failed for {} (fail-open): {}",
                    root,
                    (fetch.stderr or fetch.stdout or "").strip()[:300],
                )
                return

            now = datetime.now(UTC).isoformat(timespec="seconds")
            dates = subprocess.run(
                ["git", "--git-dir", str(store), "log", "--reverse", "--format=%aI", ref],
                capture_output=True,
                text=True,
                timeout=SHADOW_GIT["git_timeout_s"],
            )
            chain_dates = [line.strip() for line in dates.stdout.splitlines() if line.strip()]
            state: dict[str, Any] = {}
            try:
                parsed = json.loads((legacy / "state.json").read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    state = parsed
            except (OSError, ValueError):
                pass
            floors = state.get("floors")
            payload = {
                "workdir": str(root),
                "created_at": chain_dates[0] if chain_dates else now,
                "last_touch": chain_dates[-1] if chain_dates else now,
                "boot": str(state.get("boot") or ""),
                "floors": floors if isinstance(floors, dict) else {},
            }
            meta.parent.mkdir(parents=True, exist_ok=True)
            tmp = meta.with_name(f"{meta.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(meta)

            migrated = legacy.with_name("shadow-git.migrated")
            if migrated.exists():
                logger.info(
                    "shadow git: {} already exists; leaving the legacy store in place",
                    migrated,
                )
            else:
                legacy.rename(migrated)
            logger.info("shadow git: migrated legacy store for {} -> {}", root, ref)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.warning("shadow git: legacy migration failed for {} (fail-open): {}", root, exc)

    def _ensure_store(self, project_root: Path) -> Path:
        """Initialize the shared bare repo once and migrate this root if needed."""
        store = self.shadow_store(project_root)
        with self.state.store_lock:
            if not (store / "HEAD").exists():
                store.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["git", "init", "--bare", "-q", str(store)],
                    capture_output=True,
                    timeout=15,
                )
                subprocess.run(
                    ["git", "--git-dir", str(store), "symbolic-ref", "HEAD", "refs/heads/_default"],
                    capture_output=True,
                    timeout=10,
                )
                (store / "indexes").mkdir(parents=True, exist_ok=True)
                (store / "projects").mkdir(parents=True, exist_ok=True)
                self._write_exclude(store, force=True)
            else:
                # Worktree operations require HEAD to live under refs/heads; a store
                # created by an earlier build may still point at refs/sherry/_default.
                head = subprocess.run(
                    ["git", "--git-dir", str(store), "symbolic-ref", "--quiet", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if head.returncode == 0 and not head.stdout.strip().startswith("refs/heads/"):
                    subprocess.run(
                        [
                            "git",
                            "--git-dir",
                            str(store),
                            "symbolic-ref",
                            "HEAD",
                            "refs/heads/_default",
                        ],
                        capture_output=True,
                        timeout=10,
                    )
                (store / "indexes").mkdir(parents=True, exist_ok=True)
                (store / "projects").mkdir(parents=True, exist_ok=True)
                self._write_exclude(store)
            if not self.shadow_meta(project_root).exists():
                self._migrate_legacy_store(project_root)
        return store

    def shadow_env(self, project_root: Path) -> dict[str, str]:
        root = project_root.resolve()
        store = self.shadow_store(root)
        return {
            "GIT_DIR": str(store),
            "GIT_WORK_TREE": str(root),
            "GIT_INDEX_FILE": str(self.shadow_index(root)),
            "GIT_AUTHOR_NAME": "sherry",
            "GIT_AUTHOR_EMAIL": "sherry@localhost",
            "GIT_COMMITTER_NAME": "sherry",
            "GIT_COMMITTER_EMAIL": "sherry@localhost",
        }

    def run_shadow(
        self, project_root: Path, args: list[str], *, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        self._ensure_store(project_root)
        env = {**os.environ, **self.shadow_env(project_root)}
        return subprocess.run(
            ["git", *args],
            cwd=str(project_root.resolve()),
            env=env,
            capture_output=True,
            text=True,
            timeout=SHADOW_GIT["git_timeout_s"] if timeout is None else timeout,
        )

    def _current_turn(self, session_id: str) -> int:
        return self.state.turn_counts.get(session_id, 0)

    def clear_session_state(self, session_id: str) -> int:
        """Drop one session's in-memory snapshot bookkeeping (session purge).

        The turn counter, the per-turn dedup pairs and the persisted floor entries
        are all keyed by session id; nothing else removes them when a session is
        deleted. The floor is also dropped from each loaded root's in-memory map,
        so the next save of that root rewrites without it (disk rewrite is
        best-effort by design).
        """
        removed = 0
        with self.state.floors_lock:
            if self.state.turn_counts.pop(session_id, None) is not None:
                removed += 1
            for key in [key for key in self.state.dedup if key[0] == session_id]:
                self.state.dedup.discard(key)
                removed += 1
            for key in [key for key in self.state.floors if key[1] == session_id]:
                self.state.floors.pop(key, None)
                removed += 1
        return removed

    def _state_path(self, project_root: Path) -> Path:
        return self.shadow_meta(project_root)

    def _load_floors(self, project_root: Path) -> None:
        """Load this root's persisted floors once (another boot's are stale)."""
        key = _root_key(project_root)
        with self.state.floors_lock:
            if key in self.state.floors_loaded:
                return
            self.state.floors_loaded.add(key)
            try:
                data = json.loads(self._state_path(project_root).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            if not isinstance(data, dict) or data.get("boot") != self.state.boot_id:
                return
            raw = data.get("floors")
            if not isinstance(raw, dict):
                return
            for session_id, entry in raw.items():
                if not isinstance(entry, dict):
                    continue
                try:
                    turn = int(entry.get("turn", -1))
                except (TypeError, ValueError):
                    continue
                self.state.floors[(key, str(session_id))] = {
                    "turn": turn,
                    "tip": str(entry.get("tip") or ""),
                }

    def _save_floors(self, project_root: Path) -> None:
        """Persist floors + project metadata atomically; fail-open."""
        key = _root_key(project_root)
        with self.state.floors_lock:
            floors = {
                sid: dict(entry) for (rk, sid), entry in self.state.floors.items() if rk == key
            }
        now = datetime.now(UTC).isoformat(timespec="seconds")
        payload: dict[str, Any] = {}
        path = self._state_path(project_root)
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                payload.update(existing)
        except (OSError, ValueError):
            pass
        payload["workdir"] = str(project_root.resolve())
        payload.setdefault("created_at", now)
        payload["last_touch"] = now
        payload["boot"] = self.state.boot_id
        payload["floors"] = {
            sid: {"turn": entry.get("turn", -1), "tip": entry.get("tip", "")}
            for sid, entry in floors.items()
            if entry.get("tip")
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            logger.debug("shadow git: floor state write failed (fail-open): {}", exc)

    def _record_floor(self, project_root: Path, session_id: str, turn: int, tip: str) -> None:
        """Remember the chain tip that preceded ``turn`` (first snapshot only)."""
        if not session_id or not tip:
            return
        self._load_floors(project_root)
        key = (_root_key(project_root), session_id)
        with self.state.floors_lock:
            entry = self.state.floors.get(key)
            if entry is not None and int(entry.get("turn", -1)) == turn and entry.get("tip"):
                return
            self.state.floors[key] = {"turn": turn, "tip": tip}
        self._save_floors(project_root)

    def _active_floor_tips(self, project_root: Path) -> list[str]:
        """Tips of floors that still belong to their session's CURRENT turn."""
        self._load_floors(project_root)
        key = _root_key(project_root)
        with self.state.floors_lock:
            entries = [
                (sid, dict(entry)) for (rk, sid), entry in self.state.floors.items() if rk == key
            ]
        tips: list[str] = []
        for session_id, entry in entries:
            tip = str(entry.get("tip") or "").strip()
            if not tip:
                continue
            if int(entry.get("turn", -1)) != self._current_turn(session_id):
                continue
            tips.append(tip)
        return tips

    def floor_for(self, session_id: str, *, project_root: Path | None = None) -> str | None:
        """The chain tip that preceded the session's CURRENT turn, if known.

        Written by the first snapshot of a turn (its parent). It is the rollback
        boundary for editing that turn's message, and :func:`_prune_snapshots`
        never prunes past it. ``None`` when the turn produced no snapshot (nothing
        to roll back), when the session has no project root, or after a restart
        (floors are process-scoped: a previous process's turn numbers cannot be
        trusted, and rolling back to an older turn would be destructive).
        """
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            return None
        root = Path(root).resolve()
        self._load_floors(root)
        with self.state.floors_lock:
            entry = self.state.floors.get((_root_key(root), session_id))
            entry = dict(entry) if entry else None
        if not entry:
            return None
        if int(entry.get("turn", -1)) != self._current_turn(session_id):
            return None
        tip = str(entry.get("tip") or "").strip()
        return tip or None

    def _format_message(self, reason: str, session_id: str) -> str:
        parts = reason.split(":", 2)
        cp_type = parts[0] if parts else "unknown"
        tool = ""
        target = ""
        if cp_type == "before_write" and len(parts) == 3:
            tool, target = parts[1], parts[2]
        elif cp_type in {"pre_restore", "post_restore", "manual"}:
            target = parts[1] if len(parts) > 1 else ""
        else:
            target = reason
        target = target.replace("|", "/")[:300]
        return (
            f"{_COMMIT_MSG_PREFIX}turn={self._current_turn(session_id)}|type={cp_type}"
            f"|tool={tool}|target={target}"
        )

    def _parse_message(self, message: str) -> dict[str, str]:
        if not message.startswith(_COMMIT_MSG_PREFIX):
            return {"type": "unknown", "raw": message}
        fields: dict[str, str] = {}
        for part in message.split("|")[1:]:
            if "=" in part:
                key, value = part.split("=", 1)
                fields[key] = value
        return fields

    def _summary(self, fields: dict[str, str]) -> str:
        cp_type = fields.get("type", "unknown")
        target = fields.get("target", "")
        tool = fields.get("tool", "")
        if cp_type == "before_write":
            return f"before {tool} {target}".strip()
        if cp_type == "pre_restore":
            return "pre-restore (undo point)"
        if cp_type == "post_restore":
            return "post-restore (re-run base)"
        if cp_type == "manual":
            return f"manual: {target}".strip()
        return str(fields.get("raw", "checkpoint"))

    def _prune_snapshots(self, project_root: Path) -> None:
        """Keep the NEWEST ``max_snapshots`` commits, never past a turn floor.

        The cap is a soft cap on HISTORY. A turn in progress may own more than
        ``max_snapshots`` commits (a fan-out child adds one per child, and the
        pre/post-restore pair adds two per edit), so the retained window is
        ``max(max_snapshots, everything since the OLDEST active floor)``. Once the
        turn ends its floor stops matching (``turn`` moved on) and the excess is
        released by the next snapshot's prune.

        A ref can only KEEP a commit and its ancestors, so dropping the OLD end
        means re-rooting its boundary. ``git replace --graft`` does that without
        rewriting: the boundary (and every newer commit) keeps its hash — the tip
        stays valid for isolation baselines, code-intel and explicit restore
        hashes — while ``rev-list``/``log`` stop at it. One tiny commit object per
        prune, no worktree scan.
        """
        ref = shadow_ref(project_root)
        count = self.run_shadow(project_root, ["rev-list", "--count", ref], timeout=10)
        try:
            total = int(count.stdout.strip())
        except ValueError:
            return
        keep = int(SHADOW_GIT["max_snapshots"])
        if total <= keep:
            return
        oldest = self.run_shadow(
            project_root,
            ["rev-list", f"--skip={keep - 1}", "-n1", ref],
            timeout=10,
        )
        boundary = oldest.stdout.strip()
        if not boundary:
            return
        # A floor OLDER than the default boundary means the current turn owns more
        # than ``keep`` commits: keep everything from the floor on.
        boundary = self._older_of(project_root, boundary, *self._active_floor_tips(project_root))
        if not boundary:
            return
        parent = self.run_shadow(
            project_root, ["rev-parse", "--verify", f"{boundary}^"], timeout=10
        )
        if parent.returncode != 0:
            return  # already a root: its history is gone already
        graft = self.run_shadow(project_root, ["replace", "--graft", boundary], timeout=15)
        if graft.returncode != 0:
            logger.debug(
                "shadow git: prune graft failed (fail-open): {}",
                (graft.stderr or graft.stdout or "").strip()[:200],
            )

    def _older_of(self, project_root: Path, *commits: str) -> str:
        """The commit with the MOST commits after it on the project ref (or "")."""
        candidates = [c.strip() for c in commits if c and c.strip()]
        if not candidates:
            return ""
        if len(candidates) == 1:
            # The default boundary comes from rev-list itself: it is on the chain,
            # so no ancestry check / distance measurement is needed.
            return candidates[0]
        ref = shadow_ref(project_root)
        best = ""
        best_distance = 0
        for candidate in candidates:
            ancestor = self.run_shadow(
                project_root, ["merge-base", "--is-ancestor", candidate, ref], timeout=10
            )
            if ancestor.returncode != 0:
                continue
            distance = self.run_shadow(
                project_root, ["rev-list", "--count", f"{candidate}..{ref}"], timeout=10
            )
            try:
                behind = int(distance.stdout.strip())
            except ValueError:
                continue
            if behind > best_distance:
                best, best_distance = candidate, behind
        return best

    def take_snapshot(self, project_root: Path, reason: str, *, session_id: str = "") -> str | None:
        """Take one snapshot and return its commit hash (None on failure/frozen)."""
        root = project_root.resolve()
        with self._writer(root) as allowed:
            if not allowed:
                return None
            return self._take_snapshot_locked(root, reason, session_id=session_id)

    def _take_snapshot_locked(self, root: Path, reason: str, *, session_id: str = "") -> str | None:
        self._ensure_store(root)
        self._save_floors(root)
        add = self.run_shadow(root, ["add", "-A"])
        if add.returncode != 0:
            raise RuntimeError((add.stderr or add.stdout or "git add failed").strip()[:300])
        tree = self.run_shadow(root, ["write-tree"], timeout=10).stdout.strip()
        if not tree:
            raise RuntimeError("git write-tree returned no tree")
        ref = shadow_ref(root)
        parent = self.run_shadow(root, ["rev-parse", "--verify", ref], timeout=10)
        parent_args = ["-p", parent.stdout.strip()] if parent.returncode == 0 else []
        if parent.returncode == 0:
            # The first snapshot of a turn remembers the tip that preceded it: the
            # boundary an edit of that turn rolls back to (and the prune floor).
            self._record_floor(
                root, session_id, self._current_turn(session_id), parent.stdout.strip()
            )
        message = self._format_message(reason, session_id)
        commit = self.run_shadow(
            root,
            ["commit-tree", tree, *parent_args, "-m", message],
            timeout=10,
        )
        sha = commit.stdout.strip()
        if commit.returncode != 0 or not sha:
            raise RuntimeError((commit.stderr or "git commit-tree failed").strip()[:300])
        update = self.run_shadow(root, ["update-ref", ref, sha], timeout=10)
        if update.returncode != 0:
            raise RuntimeError((update.stderr or "git update-ref failed").strip()[:300])
        self._prune_snapshots(root)
        return sha

    def new_turn(self, session_id: str) -> None:
        """Reset the per-turn snapshot dedup (called once at turn start)."""
        if not session_id:
            return
        self.state.turn_counts[session_id] = self.state.turn_counts.get(session_id, 0) + 1
        for key in list(self.state.dedup):
            if key[0] == session_id:
                self.state.dedup.discard(key)

    def diff_changed_paths(self, project_root: Path, *, cap: int = 200) -> list[str]:
        """Project-relative paths whose working tree differs from the last snapshot.

        The shell accounting seam (design: shell writes bypass the file tools, so
        they used to leave no ledger row at all). ``ensure_checkpoint`` has already
        stored the pre-command state, so one ``git diff --name-only`` names exactly
        what the command changed — content comparison, so a ``touch -d`` cannot
        fake it. Fail-open: a missing store, a broken repo or a timeout yields ``[]``.
        """
        root = project_root.resolve()
        try:
            result = self.run_shadow(root, ["diff", "--name-only", shadow_ref(root)], timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("shadow diff failed (fail-open): {}", exc)
            return []
        if result.returncode != 0:
            return []
        paths = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        return paths[:cap]

    def dirty_paths(self, project_root: Path, *, cap: int = 200) -> list[str]:
        """Tracked changes + untracked files relative to the project's snapshot.

        ``git status`` compares against the repo-level HEAD, which is shared (and
        points at the unborn ``refs/heads/_default``), so it cannot answer this
        question in the shared store. Comparing the worktree to the project's own
        ref and adding ``ls-files --others`` is the equivalent, per-project view.
        Fail-open: a missing ref or git failure yields ``[]``.
        """
        root = project_root.resolve()
        try:
            changed = self.run_shadow(root, ["diff", "--name-only", shadow_ref(root)], timeout=10)
            untracked = self.run_shadow(
                root, ["ls-files", "--others", "--exclude-standard"], timeout=10
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("shadow dirty check failed (fail-open): {}", exc)
            return []
        paths: set[str] = set()
        if changed.returncode == 0:
            paths.update(line.strip() for line in changed.stdout.splitlines() if line.strip())
        if untracked.returncode == 0:
            paths.update(line.strip() for line in untracked.stdout.splitlines() if line.strip())
        return sorted(paths)[:cap]

    def _run_shadow_readonly(
        self, project_root: Path, args: list[str], *, timeout: float = 10
    ) -> subprocess.CompletedProcess[str] | None:
        """Run a read-only git command against an EXISTING shadow store.

        Unlike :func:`run_shadow`, this never calls ``_ensure_store``: a read path
        must not create the shared store or rewrite its ``info/exclude`` just to ask
        a question. ``None`` means the store is absent, THIS project has no ref
        (the shared store may belong to another project), or git is unreadable; the
        caller must fall back to its non-shadow behaviour.
        """
        root = project_root.resolve()
        store = self.shadow_store(root)
        if not (store / "HEAD").exists():
            return None
        ref = shadow_ref(root)
        try:
            verify = subprocess.run(
                ["git", "--git-dir", str(store), "show-ref", "--verify", "--quiet", ref],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if verify.returncode != 0:
                return None
            return subprocess.run(
                ["git", *args],
                cwd=str(root),
                env={**os.environ, **self.shadow_env(root)},
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("shadow read-only git failed (fail-open): {}", exc)
            return None

    def diff_between_commits(
        self, project_root: Path, from_sha: str, to_sha: str, *, cap: int = 500
    ) -> list[str]:
        """Project-relative paths that differ between two shadow snapshots.

        READ-ONLY: a missing store or any git failure yields ``[]``; the store is
        never created or mutated. Deleted paths ARE included (git's own semantics);
        callers that need the status use :func:`diff_between_commits_with_status`.
        """
        result = self._run_shadow_readonly(
            project_root, ["diff", "--name-only", f"{from_sha}..{to_sha}"]
        )
        if result is None or result.returncode != 0:
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()][:cap]

    def diff_between_commits_with_status(
        self, project_root: Path, from_sha: str, to_sha: str, *, cap: int = 500
    ) -> list[tuple[str, str, str | None]]:
        """``git diff --name-status`` between two snapshots, as structured entries.

        Returns ``[(status, path, renamed_to), ...]`` where ``status`` is the first
        letter of git's status code (``A``/``M``/``D``/``R``/``C``); ``renamed_to``
        is the new path for ``R``/``C`` and ``None`` otherwise. READ-ONLY and
        fail-open: a missing store, a bad revision or a timeout yields ``[]``.
        """
        result = self._run_shadow_readonly(
            project_root, ["diff", "--name-status", f"{from_sha}..{to_sha}"]
        )
        if result is None or result.returncode != 0:
            return []
        entries: list[tuple[str, str, str | None]] = []
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2 or not parts[0]:
                continue
            status = parts[0][0]
            if status in {"R", "C"} and len(parts) >= 3:
                entries.append((status, parts[1], parts[2]))
            else:
                entries.append((status, parts[1], None))
            if len(entries) >= cap:
                break
        return entries

    def ensure_checkpoint(
        self, session_id: str, *, reason: str = "before_write", project_root: Path | None = None
    ) -> bool:
        """Take at most one snapshot per session/root/turn; fail-open."""
        if not SHADOW_GIT["enabled"] or not session_id:
            return True
        if project_root is None:
            from agent.tools.pub_base.path_utils import session_workspace_root

            root = session_workspace_root(session_id)
            if root is None:
                return True
            project_root = Path(root)
        root = project_root.resolve()
        if self.is_frozen(root):
            return True
        key = (session_id, str(root))
        if key in self.state.dedup:
            return True
        try:
            self.take_snapshot(root, reason, session_id=session_id)
            self.state.dedup.add(key)
            return True
        except Exception as exc:  # noqa: BLE001 - snapshots must never block a write
            logger.warning("shadow git: checkpoint failed for {}: {}", root, exc)
            return False

    def list_checkpoints(
        self, session_id: str, limit: int = 10, skip: int = 0
    ) -> list[dict[str, Any]]:
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = session_workspace_root(session_id)
        if root is None:
            return []
        root = Path(root)
        result = self.run_shadow(
            root,
            [
                "log",
                shadow_ref(root),
                "--date-order",
                f"-n{max(1, min(int(limit), 50))}",
                f"--skip={max(0, int(skip))}",
                "--pretty=format:%H%x1f%h%x1f%aI%x1f%s",
            ],
            timeout=10,
        )
        if result.returncode != 0:
            return []
        checkpoints: list[dict[str, Any]] = []
        for line in result.stdout.splitlines():
            if "\x1f" not in line:
                continue
            full, short, timestamp, message = line.split("\x1f", 3)
            fields = self._parse_message(message)
            checkpoints.append(
                {
                    "hash": short,
                    "full_hash": full,
                    "timestamp": timestamp,
                    "turn": fields.get("turn", "?"),
                    "type": fields.get("type", "unknown"),
                    "tool": fields.get("tool", ""),
                    "target": fields.get("target", ""),
                    "summary": self._summary(fields),
                }
            )
        return checkpoints

    def list_restorable_files(
        self, session_id: str, commit: str, *, project_root: Path | None = None
    ) -> list[str]:
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            return []
        result = self.run_shadow(Path(root), ["ls-tree", "-r", "--name-only", commit], timeout=10)
        return [line for line in result.stdout.splitlines() if line.strip()]

    def restore_checkpoint(
        self,
        session_id: str,
        commit: str,
        *,
        file_path: str | None = None,
        project_root: Path | None = None,
    ) -> dict[str, Any]:
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            raise RuntimeError("shadow git: session has no project directory")
        root = Path(root)
        target = commit.strip()
        if not target or target.startswith("-"):
            raise ValueError("invalid checkpoint hash")
        # Undo the undo: snapshot the current state before changing it.
        self.take_snapshot(root, f"pre_restore:{target}", session_id=session_id)
        path = file_path.strip() if file_path else "."
        if path.startswith("-"):
            raise ValueError("invalid file path")
        result = self.run_shadow(root, ["checkout", target, "--", path], timeout=30)
        if result.returncode != 0:
            raise RuntimeError(
                (result.stderr or result.stdout or "git checkout failed").strip()[:300]
            )
        return {"restored_to": target, "file": file_path or "all"}

    def _delete_new_files_since(self, root: Path, target: str) -> list[str]:
        """Delete worktree files that did not exist in ``target``.

        ``git checkout <commit> -- .`` restores and overwrites, but never deletes:
        a file CREATED during the turn would survive the rollback. The difference
        between the shadow index (last snapshot) and the target tree, plus the
        untracked set, is exactly what appeared after the boundary. Git's own
        exclude rules do the filtering, so ``.git``/``.sherry``/secrets are never
        candidates. Fail-open and bounded.
        """
        tree = self.run_shadow(root, ["ls-tree", "-r", "--name-only", target], timeout=10)
        if tree.returncode != 0:
            return []
        keep = {line.strip() for line in tree.stdout.splitlines() if line.strip()}
        index = self.run_shadow(root, ["ls-files"], timeout=10)
        if index.returncode != 0:
            return []
        indexed = {line.strip() for line in index.stdout.splitlines() if line.strip()}
        others = self.run_shadow(root, ["ls-files", "--others", "--exclude-standard"], timeout=10)
        untracked = (
            {line.strip() for line in others.stdout.splitlines() if line.strip()}
            if others.returncode == 0
            else set()
        )
        doomed = sorted((indexed - keep) | untracked)[:_MAX_RESTORE_DELETIONS]
        return self._unlink_worktree_paths(root, doomed)

    def _unlink_worktree_paths(self, root: Path, doomed: Iterable[str]) -> list[str]:
        """Unlink bounded, root-bound worktree files; fail-open per path."""
        removed: list[str] = []
        for rel in doomed:
            candidate = root / rel
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root):
                continue
            try:
                if resolved.is_file() or resolved.is_symlink():
                    resolved.unlink()
                    removed.append(rel)
            except OSError as exc:
                logger.debug("shadow git: cannot remove {} (fail-open): {}", rel, exc)
        if removed:
            self.run_shadow(root, ["update-index", "--force-remove", "--", *removed], timeout=15)
            for rel in removed:
                parent = (root / rel).parent
                while parent != root and parent.is_dir():
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent
        return removed

    def restore_to_turn(
        self,
        session_id: str,
        before_turn: int,
        *,
        project_root: Path | None = None,
    ) -> dict[str, Any]:
        """Restore the workspace to the start of the session's CURRENT turn.

        This is the file half of an edit-message rewind: the caller has already
        truncated the transcript (that step is the one that can still refuse, so it
        runs first) and :func:`floor_for` names the chain tip that preceded the
        turn.

        Returns ``{"restored": True, "commit": ..., "removed": [...]}`` or
        ``{"restored": False, "reason": ...}`` with ``no_root`` / ``no_checkpoint``
        (nothing was written this turn, or the floor belongs to a previous
        process) / ``frozen`` / ``failed``. NEVER raises: the caller proceeds with
        the transcript edit either way (fail-open).
        """
        try:
            return self._restore_to_turn_impl(session_id, before_turn, project_root=project_root)
        except Exception as exc:  # noqa: BLE001 - a rewind must not fail the edit
            logger.warning("shadow git: restore_to_turn failed: {}", exc)
            return {"restored": False, "reason": "failed"}

    def _restore_to_turn_impl(
        self, session_id: str, before_turn: int, *, project_root: Path | None
    ) -> dict[str, Any]:
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            return {"restored": False, "reason": "no_root"}
        root = Path(root).resolve()
        target = self.floor_for(session_id, project_root=root)
        if target is None:
            return {"restored": False, "reason": "no_checkpoint"}
        if self.is_frozen(root):
            return {"restored": False, "reason": "frozen"}
        with self._writer(root) as allowed:
            if not allowed:
                return {"restored": False, "reason": "frozen"}
            return self._restore_to_commit_locked(root, session_id, target, before_turn)

    def _restore_to_commit_locked(
        self, root: Path, session_id: str, target: str, before_turn: int
    ) -> dict[str, Any]:
        verify = self.run_shadow(root, ["cat-file", "-e", f"{target}^{{commit}}"], timeout=10)
        if verify.returncode != 0:
            return {"restored": False, "reason": "no_checkpoint"}
        # Undo point: the state being replaced becomes a chain commit.
        try:
            self._take_snapshot_locked(
                root, f"pre_restore:edit_turn_{before_turn}", session_id=session_id
            )
        except Exception as exc:  # noqa: BLE001 - the restore is still worth trying
            logger.debug("shadow git: pre-restore snapshot failed (fail-open): {}", exc)
        checkout = self.run_shadow(root, ["checkout", target, "--", "."], timeout=30)
        if checkout.returncode != 0:
            return {
                "restored": False,
                "reason": "failed",
                "detail": (checkout.stderr or checkout.stdout or "").strip()[:300],
            }
        removed = self._delete_new_files_since(root, target)
        # The chain tip must describe the RESTORED tree: the re-run turn's floor is
        # this snapshot, so editing that turn later must not resurrect the files
        # this rollback just removed.
        try:
            self._take_snapshot_locked(
                root, f"post_restore:edit_turn_{before_turn}", session_id=session_id
            )
        except Exception as exc:  # noqa: BLE001 - the rollback itself already landed
            logger.debug("shadow git: post-restore snapshot failed (fail-open): {}", exc)
        return {"restored": True, "commit": target, "removed": removed}

    def flow_checkpoint(
        self, session_id: str, *, project_root: Path | None = None
    ) -> dict[str, Any] | None:
        """Serializable flow-start boundary: commit + workspace + process boot id.

        ``shadow_head`` is a project-wide short hash and carries no proof that the
        restoring process is the one that created the flow. Snapshotting at flow
        creation gives a flow a boundary even before its first write. Fail-open:
        ``None`` means rollback stays disabled for that flow.
        """
        if not SHADOW_GIT["enabled"] or not session_id:
            return None
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            return None
        root = Path(root).resolve()
        try:
            commit = self.take_snapshot(root, "manual:flow_start", session_id=session_id)
        except Exception as exc:  # noqa: BLE001 - flow creation must never fail on a snapshot
            logger.warning("shadow git: flow checkpoint failed (fail-open): {}", exc)
            return None
        if not commit:
            return None
        return {"commit": commit, "root": str(root), "boot": self.state.boot_id}

    def _safe_restore_paths(self, paths: Iterable[str]) -> list[str]:
        """Bounded, project-relative path list for a checkout; reject traversal."""
        safe: list[str] = []
        for raw in paths:
            rel = str(raw or "").strip().replace("\\", "/")
            candidate = Path(rel)
            if not rel or candidate.is_absolute() or ".." in candidate.parts or rel.startswith("-"):
                continue
            safe.append(rel)
            if len(safe) >= _MAX_RESTORE_DELETIONS:
                break
        return safe

    def _delete_flow_new_files(self, root: Path, target: str, paths: Iterable[str]) -> list[str]:
        """Precise counterpart of :func:`_delete_new_files_since`: only *paths*."""
        tree = self.run_shadow(root, ["ls-tree", "-r", "--name-only", target], timeout=10)
        if tree.returncode != 0:
            return []
        keep = {line.strip() for line in tree.stdout.splitlines() if line.strip()}
        return self._unlink_worktree_paths(root, [rel for rel in paths if rel not in keep])

    def restore_flow(
        self,
        session_id: str,
        checkpoint: dict[str, Any] | None,
        *,
        flow_id: str = "",
        paths: Iterable[str] | None = None,
        project_root: Path | None = None,
    ) -> dict[str, Any]:
        """Roll a cancelled flow's file changes back to its start checkpoint.

        ``paths`` (evidence-derived files) selects precise mode; without it the
        whole shadow window is restored. NEVER raises: a rollback problem is
        reported as ``{"restored": False, "reason": ...}`` so cancel still succeeds.
        """
        try:
            return self._restore_flow_impl(
                session_id, checkpoint, flow_id=flow_id, paths=paths, project_root=project_root
            )
        except Exception as exc:  # noqa: BLE001 - a rollback must not fail the cancel
            logger.warning("shadow git: restore_flow failed (fail-open): {}", exc)
            return {"restored": False, "reason": "failed"}

    def _restore_flow_impl(
        self,
        session_id: str,
        checkpoint: dict[str, Any] | None,
        *,
        flow_id: str,
        paths: Iterable[str] | None,
        project_root: Path | None,
    ) -> dict[str, Any]:
        if not isinstance(checkpoint, dict) or not str(checkpoint.get("commit") or "").strip():
            return {"restored": False, "reason": "no_checkpoint"}
        if str(checkpoint.get("boot") or "") != self.state.boot_id:
            return {"restored": False, "reason": "stale_boot"}
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            return {"restored": False, "reason": "no_root"}
        root = Path(root).resolve()
        marker_root = str(checkpoint.get("root") or "")
        if marker_root and Path(marker_root).resolve() != root:
            return {"restored": False, "reason": "wrong_workspace"}
        target = str(checkpoint["commit"]).strip()
        if target.startswith("-"):
            return {"restored": False, "reason": "no_checkpoint"}
        if self.is_frozen(root):
            return {"restored": False, "reason": "frozen"}
        with self._writer(root) as allowed:
            if not allowed:
                return {"restored": False, "reason": "frozen"}
            verify = self.run_shadow(root, ["cat-file", "-e", f"{target}^{{commit}}"], timeout=10)
            if verify.returncode != 0:
                return {"restored": False, "reason": "no_checkpoint"}
            current = shadow_head(root)
            changed = self.diff_between_commits(root, target, current) if current else []
            selected = (
                self._safe_restore_paths(paths)
                if paths is not None
                else self._safe_restore_paths(changed)
            )
            if not selected:
                return {"restored": False, "reason": "no_changes"}
            label = flow_id or target[:8]
            try:
                self._take_snapshot_locked(root, f"pre_restore:flow_{label}", session_id=session_id)
            except Exception as exc:  # noqa: BLE001 - the restore is still worth trying
                logger.debug("shadow git: flow pre-restore snapshot failed (fail-open): {}", exc)
            restored: list[str] = []
            failed: list[str] = []
            for rel in selected:
                checkout = self.run_shadow(root, ["checkout", target, "--", rel], timeout=30)
                if checkout.returncode == 0:
                    restored.append(rel)
                else:
                    failed.append(rel)
            removed = (
                self._delete_flow_new_files(root, target, selected)
                if paths is not None
                else self._delete_new_files_since(root, target)
            )
            try:
                self._take_snapshot_locked(
                    root, f"post_restore:flow_{label}", session_id=session_id
                )
            except Exception as exc:  # noqa: BLE001 - the rollback itself already landed
                logger.debug("shadow git: flow post-restore snapshot failed (fail-open): {}", exc)
            return {
                "restored": True,
                "commit": target,
                "restored_files": restored,
                "removed": removed,
                "failed": failed,
                "precise": paths is not None,
            }

    def read_commit_files(
        self, session_id: str, commit: str, *, project_root: Path | None = None
    ) -> list[dict[str, str]]:
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            return []
        result = self.run_shadow(
            Path(root),
            ["show", "--no-patch", "--name-status", "--format=", commit],
            timeout=10,
        )
        files: list[dict[str, str]] = []
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            status = parts[0][:1]
            if len(parts) >= 3 and status in {"R", "C"}:
                files.append({"status": status, "path": parts[2], "old_path": parts[1]})
            else:
                files.append({"status": status, "path": parts[1], "old_path": ""})
        return files

    def read_commit_diff(
        self, session_id: str, commit: str, path: str, *, project_root: Path | None = None
    ) -> str:
        from agent.tools.pub_base.path_utils import session_workspace_root

        root = project_root or session_workspace_root(session_id)
        if root is None:
            return ""
        result = self.run_shadow(
            Path(root), ["show", "--format=", "--patch", commit, "--", path], timeout=10
        )
        return result.stdout


_default_shadow_git = ShadowGit()


def get_shadow_git() -> ShadowGit:
    """Return the active shadow-git engine (injectable via :func:`set_shadow_git`)."""
    return _default_shadow_git


def set_shadow_git(engine: ShadowGit | None) -> None:
    """Inject an isolated engine, or restore the default one when ``None``."""
    global _default_shadow_git
    _default_shadow_git = engine if engine is not None else ShadowGit()


def shadow_store(project_root: Path) -> Path:
    return get_shadow_git().shadow_store(project_root)


def shadow_index(project_root: Path) -> Path:
    return get_shadow_git().shadow_index(project_root)


def shadow_meta(project_root: Path) -> Path:
    return get_shadow_git().shadow_meta(project_root)


def is_frozen(project_root: Path) -> bool:
    return get_shadow_git().is_frozen(project_root)


def freeze(project_root: Path) -> None:
    return get_shadow_git().freeze(project_root)


def unfreeze(project_root: Path) -> None:
    return get_shadow_git().unfreeze(project_root)


def active_writers(project_root: Path) -> int:
    return get_shadow_git().active_writers(project_root)


def wait_for_idle(project_root: Path, *, timeout: float = 5.0) -> bool:
    return get_shadow_git().wait_for_idle(project_root, timeout=timeout)


def _writer(project_root: Path) -> AbstractContextManager[bool]:
    return get_shadow_git()._writer(project_root)


def _write_exclude(store: Path, *, force: bool = False) -> None:
    return get_shadow_git()._write_exclude(store, force=force)


def _migrate_legacy_store(project_root: Path) -> None:
    return get_shadow_git()._migrate_legacy_store(project_root)


def _ensure_store(project_root: Path) -> Path:
    return get_shadow_git()._ensure_store(project_root)


def shadow_env(project_root: Path) -> dict[str, str]:
    return get_shadow_git().shadow_env(project_root)


def run_shadow(
    project_root: Path, args: list[str], *, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    return get_shadow_git().run_shadow(project_root, args, timeout=timeout)


def _current_turn(session_id: str) -> int:
    return get_shadow_git()._current_turn(session_id)


def clear_session_state(session_id: str) -> int:
    return get_shadow_git().clear_session_state(session_id)


def _state_path(project_root: Path) -> Path:
    return get_shadow_git()._state_path(project_root)


def _load_floors(project_root: Path) -> None:
    return get_shadow_git()._load_floors(project_root)


def _save_floors(project_root: Path) -> None:
    return get_shadow_git()._save_floors(project_root)


def _record_floor(project_root: Path, session_id: str, turn: int, tip: str) -> None:
    return get_shadow_git()._record_floor(project_root, session_id, turn, tip)


def _active_floor_tips(project_root: Path) -> list[str]:
    return get_shadow_git()._active_floor_tips(project_root)


def floor_for(session_id: str, *, project_root: Path | None = None) -> str | None:
    return get_shadow_git().floor_for(session_id, project_root=project_root)


def _format_message(reason: str, session_id: str) -> str:
    return get_shadow_git()._format_message(reason, session_id)


def _parse_message(message: str) -> dict[str, str]:
    return get_shadow_git()._parse_message(message)


def _summary(fields: dict[str, str]) -> str:
    return get_shadow_git()._summary(fields)


def _prune_snapshots(project_root: Path) -> None:
    return get_shadow_git()._prune_snapshots(project_root)


def _older_of(project_root: Path, *commits: str) -> str:
    return get_shadow_git()._older_of(project_root, *commits)


def take_snapshot(project_root: Path, reason: str, *, session_id: str = "") -> str | None:
    return get_shadow_git().take_snapshot(project_root, reason, session_id=session_id)


def _take_snapshot_locked(root: Path, reason: str, *, session_id: str = "") -> str | None:
    return get_shadow_git()._take_snapshot_locked(root, reason, session_id=session_id)


def new_turn(session_id: str) -> None:
    return get_shadow_git().new_turn(session_id)


def diff_changed_paths(project_root: Path, *, cap: int = 200) -> list[str]:
    return get_shadow_git().diff_changed_paths(project_root, cap=cap)


def dirty_paths(project_root: Path, *, cap: int = 200) -> list[str]:
    return get_shadow_git().dirty_paths(project_root, cap=cap)


def _run_shadow_readonly(
    project_root: Path, args: list[str], *, timeout: float = 10
) -> subprocess.CompletedProcess[str] | None:
    return get_shadow_git()._run_shadow_readonly(project_root, args, timeout=timeout)


def diff_between_commits(
    project_root: Path, from_sha: str, to_sha: str, *, cap: int = 500
) -> list[str]:
    return get_shadow_git().diff_between_commits(project_root, from_sha, to_sha, cap=cap)


def diff_between_commits_with_status(
    project_root: Path, from_sha: str, to_sha: str, *, cap: int = 500
) -> list[tuple[str, str, str | None]]:
    return get_shadow_git().diff_between_commits_with_status(
        project_root, from_sha, to_sha, cap=cap
    )


def ensure_checkpoint(
    session_id: str, *, reason: str = "before_write", project_root: Path | None = None
) -> bool:
    return get_shadow_git().ensure_checkpoint(session_id, reason=reason, project_root=project_root)


def list_checkpoints(session_id: str, limit: int = 10, skip: int = 0) -> list[dict[str, Any]]:
    return get_shadow_git().list_checkpoints(session_id, limit, skip)


def list_restorable_files(
    session_id: str, commit: str, *, project_root: Path | None = None
) -> list[str]:
    return get_shadow_git().list_restorable_files(session_id, commit, project_root=project_root)


def restore_checkpoint(
    session_id: str,
    commit: str,
    *,
    file_path: str | None = None,
    project_root: Path | None = None,
) -> dict[str, Any]:
    return get_shadow_git().restore_checkpoint(
        session_id, commit, file_path=file_path, project_root=project_root
    )


def _delete_new_files_since(root: Path, target: str) -> list[str]:
    return get_shadow_git()._delete_new_files_since(root, target)


def _unlink_worktree_paths(root: Path, doomed: Iterable[str]) -> list[str]:
    return get_shadow_git()._unlink_worktree_paths(root, doomed)


def restore_to_turn(
    session_id: str,
    before_turn: int,
    *,
    project_root: Path | None = None,
) -> dict[str, Any]:
    return get_shadow_git().restore_to_turn(session_id, before_turn, project_root=project_root)


def _restore_to_turn_impl(
    session_id: str, before_turn: int, *, project_root: Path | None
) -> dict[str, Any]:
    return get_shadow_git()._restore_to_turn_impl(
        session_id, before_turn, project_root=project_root
    )


def _restore_to_commit_locked(
    root: Path, session_id: str, target: str, before_turn: int
) -> dict[str, Any]:
    return get_shadow_git()._restore_to_commit_locked(root, session_id, target, before_turn)


def flow_checkpoint(session_id: str, *, project_root: Path | None = None) -> dict[str, Any] | None:
    return get_shadow_git().flow_checkpoint(session_id, project_root=project_root)


def _safe_restore_paths(paths: Iterable[str]) -> list[str]:
    return get_shadow_git()._safe_restore_paths(paths)


def _delete_flow_new_files(root: Path, target: str, paths: Iterable[str]) -> list[str]:
    return get_shadow_git()._delete_flow_new_files(root, target, paths)


def restore_flow(
    session_id: str,
    checkpoint: dict[str, Any] | None,
    *,
    flow_id: str = "",
    paths: Iterable[str] | None = None,
    project_root: Path | None = None,
) -> dict[str, Any]:
    return get_shadow_git().restore_flow(
        session_id, checkpoint, flow_id=flow_id, paths=paths, project_root=project_root
    )


def _restore_flow_impl(
    session_id: str,
    checkpoint: dict[str, Any] | None,
    *,
    flow_id: str,
    paths: Iterable[str] | None,
    project_root: Path | None,
) -> dict[str, Any]:
    return get_shadow_git()._restore_flow_impl(
        session_id, checkpoint, flow_id=flow_id, paths=paths, project_root=project_root
    )


def read_commit_files(
    session_id: str, commit: str, *, project_root: Path | None = None
) -> list[dict[str, str]]:
    return get_shadow_git().read_commit_files(session_id, commit, project_root=project_root)


def read_commit_diff(
    session_id: str, commit: str, path: str, *, project_root: Path | None = None
) -> str:
    return get_shadow_git().read_commit_diff(session_id, commit, path, project_root=project_root)


# -- Memento facade (design audit M12) ---------------------------------------
#
# The Originator is the workspace; a SnapshotToken is the immutable Memento.
# The facade DELEGATES to the functions above — snapshotting, floors, pruning
# and the git plumbing are untouched, so the chain semantics and every existing
# call site stay identical. It is additive: new callers may use a token instead
# of passing bare hashes around, old ones need not change.


@dataclass(frozen=True, slots=True)
class SnapshotToken:
    """Immutable identity of one workspace snapshot.

    ``commit`` is the shadow-git commit hash (never a mutable ref), and
    ``project_root`` pins the token to the workspace it was taken from — a
    restore validates the pair, so a token cannot be replayed against another
    project's tree. ``turn`` / ``reason`` / ``session_id`` describe the moment
    the token was minted; re-saving always mints a new token.
    """

    commit: str
    project_root: Path
    turn: int
    reason: str
    session_id: str = ""

    @property
    def short_commit(self) -> str:
        """The abbreviated hash ``list_checkpoints`` reports."""
        return self.commit[:7]

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe view (diagnostics / logs); the token itself stays opaque."""
        return {
            "commit": self.commit,
            "project_root": str(self.project_root),
            "turn": self.turn,
            "reason": self.reason,
            "session_id": self.session_id,
        }


class WorkspaceMemento:
    """Save/restore facade over one workspace's shadow snapshots.

    ``save()`` takes a snapshot and returns its :class:`SnapshotToken`;
    ``restore(token)`` rolls the workspace (or one file) back to it. ``floor()``
    exposes the current turn's rollback boundary as a token and
    ``restore_turn()`` rewinds the turn's file changes. Every method is a thin
    call into the module-level primitives — no git logic lives here.
    """

    def __init__(self, project_root: Path | str, *, session_id: str = "") -> None:
        self._root = Path(project_root).resolve()
        self._session_id = session_id

    @property
    def project_root(self) -> Path:
        return self._root

    def save(
        self, reason: str = "manual", *, session_id: str | None = None
    ) -> SnapshotToken | None:
        """Snapshot the workspace; ``None`` when frozen or nothing was saved."""
        sid = self._session_id if session_id is None else session_id
        commit = take_snapshot(self._root, reason, session_id=sid)
        if not commit:
            return None
        return SnapshotToken(
            commit=commit,
            project_root=self._root,
            turn=_current_turn(sid),
            reason=reason,
            session_id=sid,
        )

    def restore(self, token: SnapshotToken, *, file_path: str | None = None) -> dict[str, Any]:
        """Restore the whole workspace (or one ``file_path``) to *token*."""
        self._validate(token)
        return restore_checkpoint(
            token.session_id,
            token.commit,
            file_path=file_path,
            project_root=self._root,
        )

    def floor(self, session_id: str | None = None) -> SnapshotToken | None:
        """The chain tip that preceded the session's CURRENT turn, as a token."""
        sid = self._session_id if session_id is None else session_id
        tip = floor_for(sid, project_root=self._root)
        if not tip:
            return None
        return SnapshotToken(
            commit=tip,
            project_root=self._root,
            turn=_current_turn(sid),
            reason="floor",
            session_id=sid,
        )

    def restore_turn(self, before_turn: int, *, session_id: str | None = None) -> dict[str, Any]:
        """Rewind the workspace to the start of the current turn (file half)."""
        sid = self._session_id if session_id is None else session_id
        return restore_to_turn(sid, before_turn, project_root=self._root)

    def _validate(self, token: SnapshotToken) -> None:
        """Refuse a token minted for another workspace (fail closed, no git)."""
        if token.project_root != self._root:
            raise ValueError(f"snapshot token belongs to {token.project_root}, not {self._root}")


# Re-export the worktree helpers defined in the sibling module. Kept here so
# existing/future callers can use `from ...shadow_git import worktree_*` as the
# design doc specifies, without growing this already-oversized module further.
from agent.tools.pub_base.worktree import (  # noqa: E402
    worktree_add as worktree_add,
    worktree_orphan_dirs as worktree_orphan_dirs,
    worktree_prune as worktree_prune,
    worktree_remove as worktree_remove,
)
