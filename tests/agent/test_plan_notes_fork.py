"""Sandbox verification forks copy parent notes and clean the fork copy."""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

import agent.fork as fork_mod

pytestmark = [pytest.mark.unit]


@pytest.mark.asyncio
async def test_sandbox_fork_copies_parent_notes_and_cleans_fork_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.plan_notes.path import plan_notes_dir
    from agent.tools.plan_notes.tool import _write
    from agent.tools.pub_base import path_utils, shadow_git
    from runtime.session import project_dir, worktree

    monkeypatch.setattr("config.path.APP_HOME", tmp_path, raising=False)
    _write("s1", "findings.md", "PARENT-FINDING")
    monkeypatch.setattr(path_utils, "session_workspace_root", lambda _sid: tmp_path)
    monkeypatch.setattr(shadow_git, "take_snapshot", lambda *_a, **_k: "sha")
    wt_dir = tmp_path / "worktree"
    wt_dir.mkdir()
    monkeypatch.setattr(shadow_git, "worktree_add", lambda *_a, **_k: wt_dir)
    monkeypatch.setattr(shadow_git, "worktree_remove", lambda _d: None)
    monkeypatch.setattr(shadow_git, "clear_session_state", lambda _sid: None)
    monkeypatch.setattr(project_dir, "write_project_dir", lambda sid, d, **_k: None)
    monkeypatch.setattr(worktree, "register_worktree_session", lambda *a, **k: None)
    monkeypatch.setattr(worktree, "clear_worktree_session", lambda _sid: None)
    monkeypatch.setattr(fork_mod, "build_fork_agent", lambda **kw: object())
    seen: dict[str, str] = {}

    async def _run(agent, input_state, lane):  # noqa: ARG001
        seen["content"] = (plan_notes_dir("s1::fork-verify") / "findings.md").read_text(
            encoding="utf-8"
        )
        return "ok", AIMessage(content="ok")

    monkeypatch.setattr(fork_mod, "_run_in_lane", _run)

    result = await fork_mod.fork_agent(
        mode="light",
        session_id="s1",
        task="verify",
        model=object(),
        sandbox=True,
    )

    assert result.session_id == "s1::fork-verify"
    assert seen["content"] == "PARENT-FINDING"
    assert not plan_notes_dir("s1::fork-verify").exists()
    assert (plan_notes_dir("s1") / "findings.md").read_text(encoding="utf-8") == "PARENT-FINDING"
