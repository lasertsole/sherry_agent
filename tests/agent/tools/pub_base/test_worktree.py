"""Worktree helpers: fail-open creation, cleanup and orphan recovery."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import pytest

from agent.tools.pub_base import worktree as wt

pytestmark = [pytest.mark.unit]


class _Result:
    def __init__(self, rc: int = 0, out: str = "", err: str = "") -> None:
        self.returncode = rc
        self.stdout = out
        self.stderr = err


def test_add_returns_none_without_snapshot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(wt, "shadow_store_root", lambda: tmp_path / "store")
    monkeypatch.setattr(wt, "shadow_head", lambda _root: None)
    assert wt.worktree_add(tmp_path) is None


def test_add_creates_detached_worktree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setattr(wt, "shadow_store_root", lambda: store)
    monkeypatch.setattr(wt, "shadow_head", lambda _root: "abc123")
    calls: list[list[str]] = []

    def _run(args: list[str], **_kw: object) -> _Result:
        calls.append(args)
        return _Result()

    monkeypatch.setattr(wt, "_run_git", _run)
    monkeypatch.setattr(wt, "_link_dependency_dirs", lambda *_a: None)
    created = wt.worktree_add(tmp_path)
    assert created is not None
    assert calls[0][:3] == ["worktree", "add", "--detach"]
    assert calls[0][-1] == "abc123"


def test_add_rolls_back_on_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setattr(wt, "shadow_store_root", lambda: store)
    monkeypatch.setattr(wt, "shadow_head", lambda _root: "abc123")
    monkeypatch.setattr(wt, "_run_git", lambda *_a, **_k: _Result(rc=1, err="bad ref"))
    rolled: list[bool] = []
    monkeypatch.setattr(wt, "_worktree_rollback", lambda *_a: rolled.append(True))
    assert wt.worktree_add(tmp_path) is None
    assert rolled == [True]


def test_add_returns_none_on_git_exception(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setattr(wt, "shadow_store_root", lambda: store)
    monkeypatch.setattr(wt, "shadow_head", lambda _root: "abc123")

    def _boom(*_a: object, **_k: object) -> None:
        raise subprocess.SubprocessError("git missing")

    monkeypatch.setattr(wt, "_run_git", _boom)
    monkeypatch.setattr(wt, "_worktree_rollback", lambda *_a: None)
    assert wt.worktree_add(tmp_path) is None


def test_remove_and_prune_are_best_effort(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setattr(wt, "shadow_store_root", lambda: store)

    def _boom(*_a: object, **_k: object) -> None:
        raise OSError("no git")

    monkeypatch.setattr(wt, "_run_git", _boom)
    wt.worktree_remove(tmp_path / "gone")
    wt.worktree_prune()  # must not raise


def test_orphan_dirs_excludes_symlinks_and_registered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    temp = tmp_path / "tmp"
    temp.mkdir()
    real_dir = temp / "sherry-fork-real"
    real_dir.mkdir()
    symlink = temp / "sherry-fork-link"
    symlink.symlink_to(real_dir, target_is_directory=True)

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp))
    monkeypatch.setattr(wt, "shadow_store_root", lambda: tmp_path / "no-store")
    orphans = wt.worktree_orphan_dirs()
    assert real_dir in orphans
    assert symlink not in orphans


def test_link_dependency_dirs_skips_missing_and_existing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / ".venv").mkdir()
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / ".venv").mkdir()
    monkeypatch.setattr(wt, "_DEP_LINK_NAMES", (".venv", "node_modules"))
    wt._link_dependency_dirs(src, dst)  # missing node_modules + existing .venv -> no-op
    assert not (dst / "node_modules").exists()
