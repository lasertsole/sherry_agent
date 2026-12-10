"""workflow_replay tool surface."""

from __future__ import annotations
from tests.agent.tools._helpers import meta

import json

import pytest

from agent.tools import _MAIN_TOOLS_BUILDERS
from agent.tools.ldw import tool as tool_mod
from agent.tools.ldw.tool import WorkflowReplayTool, build_workflow_replay_tool

pytestmark = [pytest.mark.unit]


def test_tool_is_registered_and_main_only() -> None:
    tool = build_workflow_replay_tool()
    assert isinstance(tool, WorkflowReplayTool)
    assert meta(tool)["scope"] == "main_only"
    assert meta(tool)["idempotent_actions"] == ("status",)
    assert any(
        getattr(builder, "__name__", "") == "build_workflow_replay_tool"
        for builder in _MAIN_TOOLS_BUILDERS
    )


@pytest.mark.asyncio
async def test_status_reports_count_and_script(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_mod,
        "resolve_session_plan_identity",
        lambda _sid: type("I", (), {"key": "k1"})(),
    )
    monkeypatch.setattr(tool_mod, "replay_count", lambda _key: 3)
    monkeypatch.setattr(tool_mod, "find_ldw_script", lambda _key: "scripts/ldw__k1.py")
    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [{"flow_id": "flow-1"}],
    )

    tool = WorkflowReplayTool()
    payload = json.loads(await tool._arun(action="status", session_id="sess"))

    assert payload["ok"] is True
    assert payload["plan_key"] == "k1"
    assert payload["replay_count"] == 3
    assert payload["script"] == "scripts/ldw__k1.py"
    assert payload["has_flow"] is True
    assert payload["flow_id"] == "flow-1"


@pytest.mark.asyncio
async def test_status_prefers_the_goal_aware_key_from_the_flow(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_mod,
        "resolve_session_plan_identity",
        lambda _sid: type("I", (), {"key": "k1"})(),
    )
    seen: list[str] = []
    monkeypatch.setattr(tool_mod, "replay_count", lambda key: seen.append(key) or 0)
    monkeypatch.setattr(tool_mod, "find_ldw_script", lambda _key: None)
    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [{"plan_key": "k-goal", "flow_id": "flow-1"}],
    )

    tool = WorkflowReplayTool()
    payload = json.loads(await tool._arun(action="status", session_id="sess"))

    assert payload["plan_key"] == "k-goal"
    assert seen == ["k-goal"]


@pytest.mark.asyncio
async def test_missing_session_fails_closed() -> None:
    tool = WorkflowReplayTool()
    payload = json.loads(await tool._arun(action="status", session_id=""))
    assert payload == {"ok": False, "error": "no session id"}


@pytest.mark.asyncio
async def test_compile_is_refused_when_flow_extraction_is_off(monkeypatch) -> None:
    """Preset Roles → Advanced: the flow switch blocks LDW compilation, not future replays."""
    monkeypatch.setattr(
        tool_mod,
        "resolve_session_plan_identity",
        lambda _sid: type("I", (), {"key": "k1"})(),
    )
    monkeypatch.setattr("runtime.session.extraction.flow_extraction_enabled", lambda _sid="": False)

    def _knowledge(*_args, **_kwargs):
        raise AssertionError("compile must not read the DAG while the switch is off")

    monkeypatch.setattr(tool_mod, "resolve_plan_knowledge", _knowledge)

    tool = WorkflowReplayTool()
    payload = json.loads(await tool._arun(action="compile", session_id="sess"))

    assert payload["ok"] is False
    assert "flow extraction is disabled" in payload["error"]


@pytest.mark.asyncio
async def test_status_reports_the_flow_switch(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_mod,
        "resolve_session_plan_identity",
        lambda _sid: type("I", (), {"key": "k1"})(),
    )
    monkeypatch.setattr(tool_mod, "replay_count", lambda _key: 0)
    monkeypatch.setattr(tool_mod, "find_ldw_script", lambda _key: None)
    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [{"plan_key": "k1", "flow_id": "flow-1"}],
    )
    monkeypatch.setattr("runtime.session.extraction.flow_extraction_enabled", lambda _sid="": False)

    tool = WorkflowReplayTool()
    payload = json.loads(await tool._arun(action="status", session_id="sess"))

    assert payload["flow_extraction_enabled"] is False


@pytest.mark.asyncio
async def test_replay_marks_degraded_as_ok(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_mod,
        "resolve_session_plan_identity",
        lambda _sid: type("I", (), {"key": "k1"})(),
    )

    async def _replay(*_a, **_k):
        return {"status": "degraded", "plan_key": "k1", "degraded": {"flow_id": "f"}}

    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [{"plan_key": "k1", "flow_id": "flow-1"}],
    )
    monkeypatch.setattr(tool_mod, "replay_plan", _replay)

    tool = WorkflowReplayTool()
    payload = json.loads(await tool._arun(action="replay", session_id="sess"))

    assert payload["ok"] is True
    assert payload["status"] == "degraded"
    assert payload["degraded"]["flow_id"] == "f"


@pytest.mark.asyncio
async def test_replay_marks_partial_as_not_ok(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_mod,
        "resolve_session_plan_identity",
        lambda _sid: type("I", (), {"key": "k1"})(),
    )

    async def _replay(*_a, **_k):
        return {"status": "partial", "plan_key": "k1", "failed_steps": ["b"]}

    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [{"plan_key": "k1", "flow_id": "flow-1"}],
    )
    monkeypatch.setattr(tool_mod, "replay_plan", _replay)

    payload = json.loads(await WorkflowReplayTool()._arun(action="replay", session_id="sess"))

    assert payload["ok"] is False
    assert payload["failed_steps"] == ["b"]


@pytest.mark.asyncio
async def test_status_lists_flow_and_todolist_as_independent_items(monkeypatch) -> None:
    monkeypatch.setattr(
        tool_mod,
        "resolve_session_plan_identity",
        lambda _sid: type("I", (), {"key": "k1", "plan_name": "p"})(),
    )
    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [
            {"plan_key": "k-flow", "flow_id": "flow-1"},
            {"plan_key": "k-todo", "flow_id": ""},
        ],
    )
    monkeypatch.setattr("runtime.session.extraction.flow_extraction_enabled", lambda _sid="": True)
    monkeypatch.setattr(
        tool_mod,
        "find_ldw_script",
        lambda key: "scripts/ldw__k-flow.py" if key == "k-flow" else None,
    )
    monkeypatch.setattr(tool_mod, "replay_count", lambda key: 2 if key == "k-flow" else 0)

    payload = json.loads(await WorkflowReplayTool()._arun(action="status", session_id="sess"))

    assert payload["plan_key"] == "k-flow"
    assert payload["has_flow"] is True
    assert payload["flow_id"] == "flow-1"
    assert [item["source"] for item in payload["items"]] == ["flow", "todolist"]
    assert [item["plan_key"] for item in payload["items"]] == ["k-flow", "k-todo"]
    assert [item["replay_count"] for item in payload["items"]] == [2, 0]


@pytest.mark.asyncio
async def test_compile_builds_one_script_per_building_block(monkeypatch) -> None:
    monkeypatch.setattr("runtime.session.extraction.flow_extraction_enabled", lambda _sid="": True)
    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [
            {"plan_key": "k-flow", "flow_id": "flow-1", "steps": [{"step_id": "a"}]},
            {"plan_key": "k-todo", "flow_id": "", "steps": [{"step_id": "todo-1"}]},
        ],
    )
    monkeypatch.setattr(
        tool_mod,
        "compile_plan_to_workflow",
        lambda knowledge: {"plan_key": knowledge["plan_key"]},
    )
    monkeypatch.setattr(
        tool_mod,
        "write_ldw_script",
        lambda key, _meta: f"scripts/ldw__{key}.py",
    )

    payload = json.loads(await WorkflowReplayTool()._arun(action="compile", session_id="sess"))

    assert payload["ok"] is True
    assert payload["plan_key"] == "k-flow"
    assert [item["source"] for item in payload["items"]] == ["flow", "todolist"]
    assert [item["script"] for item in payload["items"]] == [
        "scripts/ldw__k-flow.py",
        "scripts/ldw__k-todo.py",
    ]


@pytest.mark.asyncio
async def test_replay_runs_each_building_block_independently(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []

    async def _replay(_sid, *, plan_key="", flow_id="", **_kwargs):
        seen.append((plan_key, flow_id))
        return {"status": "ok", "plan_key": plan_key}

    monkeypatch.setattr(
        tool_mod,
        "resolve_plan_knowledge",
        lambda _sid, **_kwargs: [
            {"plan_key": "k-flow", "flow_id": "flow-1"},
            {"plan_key": "k-todo", "flow_id": ""},
        ],
    )
    monkeypatch.setattr(tool_mod, "replay_plan", _replay)

    payload = json.loads(await WorkflowReplayTool()._arun(action="replay", session_id="sess"))

    assert seen == [("k-flow", "flow-1"), ("k-todo", "")]
    assert payload["ok"] is True
    assert [item["source"] for item in payload["items"]] == ["flow", "todolist"]


@pytest.mark.asyncio
async def test_compile_without_flow_or_todolist_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr("runtime.session.extraction.flow_extraction_enabled", lambda _sid="": True)
    monkeypatch.setattr(tool_mod, "resolve_plan_knowledge", lambda _sid, **_kwargs: [])

    payload = json.loads(await WorkflowReplayTool()._arun(action="compile", session_id="sess"))

    assert payload["ok"] is False
    assert "no TaskFlow DAG or standalone todolist" in payload["error"]
