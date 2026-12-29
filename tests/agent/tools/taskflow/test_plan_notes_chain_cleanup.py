"""TaskFlow chain-session cleanup also removes retired plan-notes directories."""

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
async def test_cleanup_chain_sessions_removes_notes(monkeypatch):
    from agent.tools.taskflow.tools import _shared

    parent = "parent-session"
    keys = ["chain-child-1", "chain-child-2"]
    for key in keys:
        _write(key, "notes.md", f"from {key}")
        assert plan_notes_dir(key).is_dir()
    _write(parent, "parent.md", "keep parent notes")

    async def _noop_prune(_key: str) -> None:
        return None

    async def _noop_delete(_key: str) -> None:
        return None

    monkeypatch.setattr(
        "agent.checkpointer.async_sqlite_checkpointer.prune_session_checkpoints",
        _noop_prune,
    )
    monkeypatch.setattr(
        "agent.tools.subagent.session.cleanup.delete_subagent_session_for_cleanup",
        _noop_delete,
    )
    monkeypatch.setattr(
        "agent.tools.subagent.registry.memory.find_runs_by_child_session_key",
        lambda _key: [],
    )

    state = {"chain_session_keys": {"c1": keys[0], "c2": keys[1]}}
    cleaned = await _shared.cleanup_flow_chain_sessions(state)

    assert cleaned == 2
    for key in keys:
        assert not plan_notes_dir(key).exists()
    assert plan_notes_dir(parent).is_dir()
