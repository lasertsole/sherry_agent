"""taskflow_cancel: file rollback runs only after a winning CAS."""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

from typing import Any

import pytest

from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools.taskflow_cancel import taskflow_cancel
from agent.tools.taskflow.tools.taskflow_create import taskflow_create

pytestmark = pytest.mark.unit

_MARKER = {"commit": "abc123", "root": "/tmp/project", "boot": "boot-1"}


def _state(marker: dict[str, Any] | None = None) -> dict[str, Any]:
    state: dict[str, Any] = {"description": "rollback probe", "steps": [], "results": []}
    if marker is not None:
        state["start_checkpoint"] = marker
    return state


@pytest.mark.asyncio
async def test_cancel_rolls_back_by_default(isolated_db, monkeypatch):
    calls: list[tuple[str, str, Any]] = []

    async def fake_rollback(flow_id: str, session_id: str, state: dict[str, Any]):
        calls.append((flow_id, session_id, state.get("start_checkpoint")))
        return {
            "restored": True,
            "restored_files": ["a.txt"],
            "removed": ["new.txt"],
            "precise": True,
        }

    monkeypatch.setattr("agent.tools.taskflow.tools._rollback.rollback_flow_files", fake_rollback)
    created = await store_sqlite.create_flow("flow-rb-1", _state(_MARKER), session_id="s1")

    out = await tool_coroutine(taskflow_cancel)(flow_id="flow-rb-1", session_id="s1", reason="stop")

    assert "status=cancelled" in out
    assert "files_rolled_back=1" in out and "files_removed=1" in out
    assert calls == [("flow-rb-1", "s1", _MARKER)]
    flow = await store_sqlite.get_flow("flow-rb-1", "s1")
    assert flow is not None
    assert flow["state"]["start_checkpoint"] == _MARKER
    assert flow["expected_revision"] == created["expected_revision"] + 1


@pytest.mark.asyncio
async def test_cancel_with_rollback_files_false_keeps_files(isolated_db, monkeypatch):
    calls: list[str] = []

    async def fake_rollback(*args, **kwargs):
        calls.append("called")

    monkeypatch.setattr("agent.tools.taskflow.tools._rollback.rollback_flow_files", fake_rollback)
    await store_sqlite.create_flow("flow-rb-2", _state(_MARKER), session_id="s1")

    out = await tool_coroutine(taskflow_cancel)(
        flow_id="flow-rb-2", session_id="s1", rollback_files=False
    )

    assert "status=cancelled" in out
    assert "files_rolled_back" not in out and "file_rollback_skipped" not in out
    assert calls == []


@pytest.mark.asyncio
async def test_conflicting_cancel_does_not_roll_back(isolated_db, monkeypatch):
    calls: list[str] = []

    async def fake_rollback(*args, **kwargs):
        calls.append("called")

    monkeypatch.setattr("agent.tools.taskflow.tools._rollback.rollback_flow_files", fake_rollback)
    await store_sqlite.create_flow("flow-rb-3", _state(_MARKER), session_id="s1")

    out = await tool_coroutine(taskflow_cancel)(
        flow_id="flow-rb-3", session_id="s1", expected_revision=999
    )

    assert out.startswith("Error:")
    assert calls == []


@pytest.mark.asyncio
async def test_rollback_exception_does_not_fail_cancel(isolated_db, monkeypatch):
    async def broken_rollback(*args, **kwargs):
        raise RuntimeError("shadow store gone")

    monkeypatch.setattr("agent.tools.taskflow.tools._rollback.rollback_flow_files", broken_rollback)
    await store_sqlite.create_flow("flow-rb-4", _state(_MARKER), session_id="s1")

    out = await tool_coroutine(taskflow_cancel)(flow_id="flow-rb-4", session_id="s1")

    assert "status=cancelled" in out
    assert "file_rollback_skipped=error:RuntimeError" in out


@pytest.mark.asyncio
async def test_create_stamps_flow_start_checkpoint(isolated_db, monkeypatch):
    marker = dict(_MARKER)

    def fake_checkpoint(session_id: str):
        assert session_id == "s1"
        return marker

    monkeypatch.setattr("agent.tools.pub_base.shadow_git.flow_checkpoint", fake_checkpoint)

    out = await tool_coroutine(taskflow_create)(
        flow_id="flow-rb-5", description="stamped", session_id="s1"
    )

    assert "revision=" in out
    flow = await store_sqlite.get_flow("flow-rb-5", "s1")
    assert flow is not None
    assert flow["state"]["start_checkpoint"] == marker
