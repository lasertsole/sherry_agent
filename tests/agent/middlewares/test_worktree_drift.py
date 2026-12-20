"""Worktree drift: registry, detection, formatting and reminder middleware."""

from __future__ import annotations


import pytest

from agent.middlewares.worktree_drift import core as wd
import agent.middlewares.worktree_drift.core as _wd_core
from runtime.session.state_keys import StateKey
from runtime.session.state_register import state_register_db
from runtime.session.worktree import (
    clear_worktree_session,
    read_worktree_session,
    register_worktree_session,
)

pytestmark = [pytest.mark.unit]

SID = "s-drift-test"


@pytest.fixture(autouse=True)
def _clean():
    clear_worktree_session(SID)
    yield
    clear_worktree_session(SID)


def test_registry_roundtrip_and_clear():
    assert read_worktree_session(SID) is None
    register_worktree_session(SID, source_root="/proj", base_sha="abc", worktree_dir="/tmp/wt")
    info = read_worktree_session(SID)
    assert info == {"source_root": "/proj", "base_sha": "abc", "worktree_dir": "/tmp/wt"}
    # Durable mirror also has it.
    assert state_register_db.get_state(SID, StateKey.WORKTREE_SOURCE) == "/proj"
    clear_worktree_session(SID)
    assert read_worktree_session(SID) is None


def test_drift_none_without_registration():
    assert wd.worktree_drift("never-registered-session") is None


def test_drift_none_when_shadow_head_missing(monkeypatch):
    register_worktree_session(SID, source_root="/proj", base_sha="abc", worktree_dir="/tmp/wt")
    monkeypatch.setattr("pub.git_head.shadow_head", lambda _root: None)
    assert wd.worktree_drift(SID) is None


def test_drift_none_when_ancestor(monkeypatch):
    register_worktree_session(SID, source_root="/proj", base_sha="abc", worktree_dir="/tmp/wt")
    monkeypatch.setattr("pub.git_head.shadow_head", lambda _root: "latest")
    monkeypatch.setattr(_wd_core, "_worktree_head", lambda _dir, _fb: "latest")
    assert wd.worktree_drift(SID) is None  # latest == head


def test_drift_reports_behind_with_changed_paths(monkeypatch):
    register_worktree_session(SID, source_root="/proj", base_sha="abc", worktree_dir="/tmp/wt")
    monkeypatch.setattr("pub.git_head.shadow_head", lambda _root: "latestsha")
    monkeypatch.setattr(_wd_core, "_worktree_head", lambda _dir, _fb: "abc")
    monkeypatch.setattr(_wd_core, "_is_ancestor", lambda *_a: False)
    import agent.tools.pub_base.shadow_git as sg

    monkeypatch.setattr(
        sg,
        "diff_between_commits_with_status",
        lambda *_a, **_k: [("M", "src/x.py", None), ("A", "tests/t.py", None)],
    )
    drift = wd.worktree_drift(SID)
    assert drift is not None and drift.behind
    assert drift.changed_paths == ("src/x.py", "tests/t.py")
    text = wd.format_worktree_drift(drift)
    assert "WORKTREE DRIFT" in text
    assert "src/x.py" in text
    assert "git diff abc..latestsha --stat" in text


def test_drift_fail_open_on_exception(monkeypatch):
    register_worktree_session(SID, source_root="/proj", base_sha="abc", worktree_dir="/tmp/wt")

    def _boom(*_a, **_k):
        raise RuntimeError("git exploded")

    monkeypatch.setattr("pub.git_head.shadow_head", _boom)
    assert wd.worktree_drift(SID) is None


class _ModelReq:
    def __init__(self, session_id: str) -> None:
        self.state = {"session_id": session_id}
        self.messages: list = []

    def override(self, **changes):
        result = _ModelReq.__new__(_ModelReq)
        for k, v in vars(self).items():
            setattr(result, k, v)
        for k, v in changes.items():
            setattr(result, k, v)
        return result


@pytest.mark.asyncio
async def test_middleware_no_session_passthrough():
    mw = wd.WorktreeDriftReminder()
    req = _ModelReq("")
    seen = []

    async def handler(request):
        seen.append(request)
        return "ok"

    assert await mw.awrap_model_call(req, handler) == "ok"
    assert seen == [req]


@pytest.mark.asyncio
async def test_middleware_injects_once_then_cooldown(monkeypatch):
    from config.features import WORKTREE_DRIFT

    monkeypatch.setitem(WORKTREE_DRIFT, "enabled", True)
    monkeypatch.setitem(WORKTREE_DRIFT, "cooldown_turns", 5)
    drift = wd.WorktreeDrift("a" * 40, "b" * 40, ("src/x.py",), True)
    monkeypatch.setattr(wd, "worktree_drift", lambda _sid: drift)
    mw = wd.WorktreeDriftReminder()
    injected = []

    async def handler(request):
        injected.append(len(request.messages))
        return "ok"

    req = _ModelReq("sess-mw")
    for _ in range(4):
        assert await mw.awrap_model_call(req, handler) == "ok"
    # First call injects one reminder message; the next 3 are cooled down.
    assert injected == [1, 0, 0, 0]


@pytest.mark.asyncio
async def test_middleware_fail_open(monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("detector down")

    monkeypatch.setattr(wd, "worktree_drift", _boom)
    mw = wd.WorktreeDriftReminder()
    req = _ModelReq("sess-fail")
    seen = []

    async def handler(request):
        seen.append(request)
        return "ok"

    assert await mw.awrap_model_call(req, handler) == "ok"
    assert seen == [req]
