"""Subagent cleanup removes the private plan-notes directory."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.tools.plan_notes.path import plan_notes_dir
from agent.tools.plan_notes.tool import _write

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated_app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from config import path as config_path

    monkeypatch.setattr(config_path, "APP_HOME", tmp_path)


@pytest.mark.asyncio
async def test_finalize_cleanup_removes_child_plan_notes(monkeypatch):
    import agent.tools.subagent.registry.lifecycle as lifecycle
    from agent.tools.subagent.types.registry import SubagentRunRecord

    run = SubagentRunRecord(
        run_id="run-notes-cleanup",
        child_session_key="agent:main:subagent:notes",
        requester_session_key="main",
        task="explore",
        cleanup="delete",
    )
    _write(run.child_session_key, "findings.md", "keep until cleanup")
    assert plan_notes_dir(run.child_session_key).is_dir()

    removed_keys: list[str] = []

    async def _fake_delete(session_key: str) -> None:
        removed_keys.append(session_key)

    monkeypatch.setattr(lifecycle, "get_run", lambda _rid: run)
    monkeypatch.setattr(
        "agent.tools.subagent.session.cleanup.delete_subagent_session_for_cleanup",
        _fake_delete,
    )
    monkeypatch.setattr("agent.tools.subagent.registry.update_run", lambda *args, **kwargs: None)

    await lifecycle._finalize_cleanup(run, "delivered")

    assert removed_keys == [run.child_session_key]
    assert not plan_notes_dir(run.child_session_key).exists()
