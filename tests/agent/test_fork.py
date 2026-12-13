"""The unified fork entry point: light runs, heavy context, and the tool gate."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage

import agent.fork as fork_mod
import runtime.lane.core as lane_core
from runtime.lane.core import LaneManager, LaneType

pytestmark = [pytest.mark.unit]


class _FakeAgent:
    def __init__(self, reply: str = "done") -> None:
        self.reply = reply
        self.inputs: list[dict[str, Any]] = []

    async def ainvoke(self, input: dict[str, Any]) -> dict[str, Any]:
        self.inputs.append(input)
        return {"messages": [AIMessage(content=self.reply)]}


class _ScriptedModel(GenericFakeChatModel):
    """A real chat model that skips tool binding (scripted answers only)."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:  # noqa: ARG002
        return self


@pytest.fixture()
def isolated_lanes(monkeypatch: pytest.MonkeyPatch):
    fresh = LaneManager()
    monkeypatch.setattr(lane_core, "_manager", fresh)
    lane_core.set_drain_check(None)
    yield fresh
    lane_core.set_drain_check(None)


# ── build_fork_agent: the one construction ─────────────────────────────────


def test_build_fork_agent_wires_the_shared_middleware_stack(monkeypatch):
    from agent.middlewares import IterationBudget, ToolCallNormalize, ToolGuardrails

    captured: dict[str, Any] = {}
    monkeypatch.setattr(fork_mod, "create_agent", lambda **kw: captured.update(kw) or object())

    gate = fork_mod.ForkToolGate(allowed_metadata_key="k")
    fork_mod.build_fork_agent(
        model=object(), system_prompt="sys", tools=[], tool_gate=gate, max_iterations=7
    )

    assert captured["state_schema"] is fork_mod.ForkStateSchema
    assert captured["system_prompt"] == "sys"
    assert "checkpointer" not in captured, "a light fork leaves no checkpoint behind"
    middleware = captured["middleware"]
    assert middleware[0] is gate
    assert [type(entry) for entry in middleware[1:3]] == [ToolCallNormalize, ToolGuardrails]
    assert isinstance(middleware[3], IterationBudget)


def test_build_fork_agent_with_no_gate_has_no_gate_middleware(monkeypatch):
    captured: dict[str, Any] = {}
    monkeypatch.setattr(fork_mod, "create_agent", lambda **kw: captured.update(kw) or object())

    fork_mod.build_fork_agent(model=object(), system_prompt="sys", tools=[], tool_gate=None)

    assert not any(isinstance(entry, fork_mod.ForkToolGate) for entry in captured["middleware"])


# ── ForkToolGate: three modes ─────────────────────────────────────────────


class _Tool:
    def __init__(self, name: str, metadata: dict | None = None) -> None:
        self.name = name
        self.metadata = metadata or {}


def test_gate_name_allow_list_admits_only_those_names():
    gate = fork_mod.ForkToolGate(allowed_tool_names={"read_file"})
    assert gate._is_allowed(_Tool("read_file"), "read_file") is True
    assert gate._is_allowed(_Tool("terminal"), "terminal") is False


def test_gate_metadata_key_is_strict_identity():
    gate = fork_mod.ForkToolGate(allowed_metadata_key="todo_update")
    assert gate._is_allowed(_Tool("todo", {"todo_update": True}), "todo") is True
    assert gate._is_allowed(_Tool("todo", {"todo_update": 1}), "todo") is False
    assert gate._is_allowed(_Tool("terminal"), "terminal") is False


def test_gate_default_rule_is_the_legacy_background_review_tag():
    gate = fork_mod.ForkToolGate()
    assert gate._is_allowed(_Tool("memory", {"background_review": True}), "memory") is True
    assert gate._is_allowed(_Tool("terminal"), "terminal") is False


@pytest.mark.asyncio
async def test_gate_rejects_with_a_tool_error_message():
    gate = fork_mod.ForkToolGate()

    async def _handler(_request):  # pragma: no cover - must not run
        raise AssertionError("the handler must not run for a refused tool")

    result = await gate.awrap_tool_call(
        type(
            "Req",
            (),
            {"tool": _Tool("terminal"), "tool_call": {"name": "terminal", "id": "c1"}},
        )(),
        _handler,
    )
    assert result.status == "error"
    assert result.tool_call_id == "c1"
    assert "not allowed during a background review" in result.content


# ── fork_agent: light ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_light_fork_runs_the_task_with_session_and_extras(monkeypatch):
    agent = _FakeAgent("the answer")
    monkeypatch.setattr(fork_mod, "build_fork_agent", lambda **kw: agent)
    monkeypatch.setattr(fork_mod, "_run_in_lane", _direct_run)

    result = await fork_mod.fork_agent(
        mode="light",
        session_id="sid",
        system_prompt="sys",
        task="do it",
        model=object(),
        tools=[],
        tool_gate=None,
        state_extras={"memory_origin_session": "origin"},
    )

    assert result.fork_mode == "light"
    assert result.session_id == "sid"
    assert result.result_text == "the answer"
    assert isinstance(result.last_message, AIMessage)
    assert agent.inputs[0]["session_id"] == "sid"
    assert agent.inputs[0]["memory_origin_session"] == "origin"
    assert [m.content for m in agent.inputs[0]["messages"]] == ["do it"]


@pytest.mark.asyncio
async def test_light_fork_prefers_an_explicit_message_list(monkeypatch):
    agent = _FakeAgent()
    monkeypatch.setattr(fork_mod, "build_fork_agent", lambda **kw: agent)
    monkeypatch.setattr(fork_mod, "_run_in_lane", _direct_run)
    messages = [HumanMessage("a"), HumanMessage("b")]

    await fork_mod.fork_agent(
        mode="light", session_id="sid", task="ignored", model=object(), tools=[], messages=messages
    )

    assert agent.inputs[0]["messages"] == messages


@pytest.mark.asyncio
async def test_light_fork_requires_a_model():
    with pytest.raises(ValueError):
        await fork_mod.fork_agent(mode="light", session_id="sid", task="x", tools=[])


@pytest.mark.asyncio
async def test_light_fork_owns_the_background_review_lane(isolated_lanes, monkeypatch):
    lane = isolated_lanes.get_lane(LaneType.BACKGROUND_REVIEW)
    seen: dict[str, int] = {}

    class _LaneProbe:
        async def ainvoke(self, input):  # noqa: ARG002
            seen["active"] = lane.active_count
            return {"messages": [AIMessage(content="ok")]}

    monkeypatch.setattr(fork_mod, "build_fork_agent", lambda **kw: _LaneProbe())

    await fork_mod.fork_agent(
        mode="light", session_id="sid", task="x", model=object(), tools=[], lane="background_review"
    )

    assert seen["active"] == 1, "the fork acquires the lane around the whole run"
    assert lane.active_count == 0


@pytest.mark.asyncio
async def test_light_fork_end_to_end_through_create_agent():
    """Smoke: a real scripted chat model drives the assembled graph."""
    model = _ScriptedModel(messages=iter([AIMessage(content="real graph answer")]))

    result = await fork_mod.fork_agent(
        mode="light",
        session_id="sid",
        system_prompt="sys",
        task="ping",
        model=model,
        tools=[],
        lane="main",
    )

    assert result.result_text == "real graph answer"


# ── fork_agent: heavy (inherited context only) ────────────────────────────


@pytest.mark.asyncio
async def test_heavy_fork_cuts_and_marks_the_parent_transcript(monkeypatch):
    parent = [
        HumanMessage("turn 1"),
        AIMessage("answer 1"),
        HumanMessage("turn 2"),
        AIMessage("answer 2"),
    ]

    async def _read(_sid):
        return list(parent)

    monkeypatch.setattr("agent.state_port.read_messages", _read)

    result = await fork_mod.fork_agent(mode="heavy", session_id="parent")

    assert result.fork_mode == "heavy"
    assert result.session_id == "parent"
    assert result.result_text == ""
    assert [m.content for m in result.messages or []] == [
        "turn 1",
        "answer 1",
        "turn 2",
        "answer 2",
    ]
    assert all(m.additional_kwargs.get("side_chat_context") is True for m in result.messages or [])


@pytest.mark.asyncio
async def test_heavy_fork_honours_a_turn_cut(monkeypatch):
    parent = [
        HumanMessage("turn 1"),
        AIMessage("answer 1"),
        HumanMessage("turn 2"),
        AIMessage("answer 2"),
    ]

    async def _read(_sid):
        return list(parent)

    monkeypatch.setattr("agent.state_port.read_messages", _read)

    result = await fork_mod.fork_agent(mode="heavy", session_id="parent", fork_turn_num=1)

    assert [m.content for m in result.messages or []] == ["turn 1", "answer 1"]


@pytest.mark.asyncio
async def test_heavy_fork_accepts_an_explicit_message_list():
    messages = [HumanMessage("seed")]
    result = await fork_mod.fork_agent(mode="heavy", session_id="parent", messages=messages)
    assert result.messages == messages


async def _direct_run(agent: Any, input_state: dict[str, Any], lane: str) -> tuple[Any, Any]:
    """Run without a lane for the pure-argument tests."""
    res = await agent.ainvoke(input=input_state)
    reply = res["messages"][-1]
    return reply.content, reply


# ── ForkSandboxGate: worktree sandbox constraints ──────────────────────────


class _GateReq:
    """Minimal ToolCallRequest stand-in with the immutable override() API."""

    def __init__(self, name: str, args: dict[str, object] | None = None) -> None:
        self.tool_call = {
            "name": name,
            "args": args or {},
            "id": "c1",
            "type": "tool_call",
        }

    def override(self, **changes: object) -> _GateReq:
        result = _GateReq.__new__(_GateReq)
        for key, value in vars(self).items():
            setattr(result, key, value)
        for key, value in changes.items():
            setattr(result, key, value)
        return result


@pytest.fixture()
def sandbox_gate(tmp_path):
    return fork_mod.ForkSandboxGate(tmp_path)


@pytest.mark.asyncio
async def test_sandbox_gate_rejects_patch_file(sandbox_gate):
    async def _handler(_request):  # pragma: no cover
        raise AssertionError("handler must not run")

    result = await sandbox_gate.awrap_tool_call(_GateReq("patch_file"), _handler)
    assert result.status == "error"
    assert "patch_file is blocked" in result.content


@pytest.mark.asyncio
async def test_sandbox_gate_rejects_write_to_existing_file(sandbox_gate, tmp_path):
    (tmp_path / "existing.py").write_text("x")
    seen = []

    async def _handler(request):
        seen.append(request)
        return "ok"

    result = await sandbox_gate.awrap_tool_call(
        _GateReq("write_file", {"file_path": "existing.py"}), _handler
    )
    assert result.status == "error"
    assert "Cannot modify existing file" in result.content
    assert seen == []


@pytest.mark.asyncio
async def test_sandbox_gate_allows_new_file_in_worktree(sandbox_gate):
    seen = []

    async def _handler(request):
        seen.append(request)
        return "ok"

    result = await sandbox_gate.awrap_tool_call(
        _GateReq("write_file", {"file_path": "test_new.py"}), _handler
    )
    assert result == "ok"
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_sandbox_gate_rejects_outside_read(sandbox_gate):
    async def _handler(_request):  # pragma: no cover
        raise AssertionError("handler must not run")

    result = await sandbox_gate.awrap_tool_call(
        _GateReq("read_file", {"file_path": "../outside.py"}), _handler
    )
    assert result.status == "error"
    assert "restricted to the worktree" in result.content


@pytest.mark.asyncio
async def test_sandbox_gate_forces_terminal_sandbox(monkeypatch, sandbox_gate):
    import agent.tools.pub_base.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "get_backend", lambda _policy: object())
    seen = []

    async def _handler(request):
        seen.append(request)
        return "ok"

    result = await sandbox_gate.awrap_tool_call(
        _GateReq("terminal", {"command": "pytest", "sandbox": False}), _handler
    )
    assert result == "ok"
    assert seen[0].tool_call["args"]["sandbox"] is True


@pytest.mark.asyncio
async def test_sandbox_gate_terminal_fails_closed_without_backend(monkeypatch, sandbox_gate):
    import agent.tools.pub_base.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "get_backend", lambda _policy: None)

    async def _handler(_request):  # pragma: no cover
        raise AssertionError("handler must not run")

    result = await sandbox_gate.awrap_tool_call(
        _GateReq("terminal", {"command": "pytest"}), _handler
    )
    assert result.status == "error"
    assert "no sandbox backend is available" in result.content


@pytest.mark.asyncio
async def test_sandbox_gate_passes_other_tools(sandbox_gate):
    seen = []

    async def _handler(request):
        seen.append(request)
        return "ok"

    result = await sandbox_gate.awrap_tool_call(_GateReq("code_intel", {"query": "x"}), _handler)
    assert result == "ok"
    assert len(seen) == 1


# ── fork_agent(sandbox=True): worktree lifecycle ───────────────────────────


@pytest.mark.asyncio
async def test_sandbox_fork_falls_back_when_no_project_root(monkeypatch):
    from agent.tools.pub_base import path_utils

    monkeypatch.setattr(path_utils, "session_workspace_root", lambda _sid: None)
    called = {}

    def _build(**kwargs):
        called.update(kwargs)
        return _FakeAgent("ok")

    monkeypatch.setattr(fork_mod, "build_fork_agent", _build)
    result = await fork_mod.fork_agent(
        mode="light",
        session_id="s1",
        task="verify",
        model=_ScriptedModel(messages=iter([AIMessage(content="x")])),
        sandbox=True,
    )
    # No gate when there is no worktree; session id unchanged.
    assert called["extra_middleware"] is None
    assert result.session_id == "s1"
    assert result.result_text == "ok"


@pytest.mark.asyncio
async def test_sandbox_fork_creates_gate_registers_and_cleans_up(monkeypatch, tmp_path):
    from pathlib import Path

    from agent.tools.pub_base import path_utils, shadow_git
    from runtime.session import project_dir

    monkeypatch.setattr(path_utils, "session_workspace_root", lambda _sid: tmp_path)
    monkeypatch.setattr(shadow_git, "take_snapshot", lambda *_a, **_k: "sha")
    wt_dir = tmp_path / "worktree"
    wt_dir.mkdir()
    monkeypatch.setattr(shadow_git, "worktree_add", lambda *_a, **_k: wt_dir)
    removed: list[Path] = []
    monkeypatch.setattr(shadow_git, "worktree_remove", lambda d: removed.append(d))
    cleared: list[str] = []
    monkeypatch.setattr(shadow_git, "clear_session_state", lambda sid: cleared.append(sid) or 1)
    written: list[tuple[str, object]] = []
    monkeypatch.setattr(
        project_dir, "write_project_dir", lambda sid, d, **_k: written.append((sid, d))
    )
    called = {}

    def _build(**kwargs):
        called.update(kwargs)
        return _FakeAgent("verified")

    monkeypatch.setattr(fork_mod, "build_fork_agent", _build)
    result = await fork_mod.fork_agent(
        mode="light",
        session_id="s1",
        task="verify",
        model=_ScriptedModel(messages=iter([AIMessage(content="x")])),
        sandbox=True,
    )
    assert written == [("s1::fork-verify", wt_dir)]
    gate_list = called["extra_middleware"]
    assert gate_list is not None and isinstance(gate_list[0], fork_mod.ForkSandboxGate)
    assert result.session_id == "s1::fork-verify"
    assert result.result_text == "verified"
    assert removed == [wt_dir]
    assert cleared == ["s1::fork-verify"]


@pytest.mark.asyncio
async def test_run_in_lane_declares_no_operator() -> None:
    """A fork is unattended: approval-gated tools must refuse, never suspend."""
    from agent.fork import _run_in_lane
    from agent.middlewares.humanInTheLoop.approval_scope import no_operator_in_scope

    seen: dict[str, bool] = {}

    class _Agent:
        async def ainvoke(self, input: object) -> dict[str, object]:
            seen["inside"] = no_operator_in_scope()
            return {"messages": []}

    await _run_in_lane(_Agent(), {}, "main")

    assert seen["inside"] is True
    # The scope is a context manager: it must not leak past the fork run.
    assert no_operator_in_scope() is False
