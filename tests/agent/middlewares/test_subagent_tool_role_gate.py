"""SubagentToolRoleGate: metadata-declared EXECUTOR/EXPLORE tool access."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

from agent.middlewares.subagent_tool_role_gate import SubagentToolRoleGate
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit]

SESSION = "gate-child"


def _reset():
    state_register_mem.clear_session(SESSION)


@pytest.fixture(autouse=True)
def _clean_state():
    _reset()
    yield
    _reset()


def _request(tool_name: str, metadata: dict | None = None, args: dict | None = None):
    tool = SimpleNamespace(name=tool_name, metadata=metadata)
    return SimpleNamespace(
        tool=tool,
        tool_call={"name": tool_name, "id": "call-1", "args": args or {}},
        state={"session_id": SESSION},
    )


def _handler(request):
    return ToolMessage(
        content="ok", tool_call_id=request.tool_call["id"], name=request.tool_call["name"]
    )


def test_explore_blocks_executor_only_tool():
    state_register_mem.set_state(SESSION, StateKey.FUNCTIONAL_ROLE, "explore")
    mw = SubagentToolRoleGate()
    req = _request("write_file", {"subagent_roles": ["executor"]})

    out = mw.wrap_tool_call(req, _handler)

    assert isinstance(out, ToolMessage)
    assert out.status == "error"
    assert "Current mode: EXPLORE" in out.content
    assert "write_file" in out.content
    assert "executor" in out.content


def test_executor_runs_all_declared_tools():
    state_register_mem.set_state(SESSION, StateKey.FUNCTIONAL_ROLE, "executor")
    mw = SubagentToolRoleGate()
    req = _request("write_file", {"subagent_roles": ["executor"]})

    out = mw.wrap_tool_call(req, _handler)

    assert isinstance(out, ToolMessage)
    assert out.status != "error"
    assert out.content == "ok"


def test_missing_subagent_roles_fails_open():
    state_register_mem.set_state(SESSION, StateKey.FUNCTIONAL_ROLE, "explore")
    mw = SubagentToolRoleGate()
    req = _request("read_file", {})

    out = mw.wrap_tool_call(req, _handler)

    assert out.content == "ok"


@pytest.mark.parametrize(
    ("tool_name", "args", "blocked"),
    [
        ("lsp_rename", {"dry_run": False}, True),
        ("lsp_rename", {"dry_run": True}, False),
        ("lsp_format", {"write": True}, True),
        ("lsp_format", {"write": False}, False),
    ],
)
def test_explore_blocks_lsp_write_mode_only(tool_name, args, blocked):
    state_register_mem.set_state(SESSION, StateKey.FUNCTIONAL_ROLE, "explore")
    mw = SubagentToolRoleGate()
    req = _request(tool_name, {"subagent_roles": ["executor", "explore"]}, args)

    out = mw.wrap_tool_call(req, _handler)

    assert (out.status == "error") is blocked
    if blocked:
        assert "EXPLORE (read-only)" in out.content


def test_role_switch_changes_gate_behavior():
    mw = SubagentToolRoleGate()
    req = _request("patch_file", {"subagent_roles": ["executor"]})
    state_register_mem.set_state(SESSION, StateKey.FUNCTIONAL_ROLE, "explore")
    assert mw.wrap_tool_call(req, _handler).status == "error"
    state_register_mem.set_state(SESSION, StateKey.FUNCTIONAL_ROLE, "executor")
    assert mw.wrap_tool_call(req, _handler).status != "error"


@pytest.mark.asyncio
async def test_async_wrap_matches_sync_gate():
    state_register_mem.set_state(SESSION, StateKey.FUNCTIONAL_ROLE, "explore")
    mw = SubagentToolRoleGate()
    req = _request("python_repl", {"subagent_roles": ["executor"]})

    async def _ahandler(request):
        return ToolMessage(content="ok", tool_call_id=request.tool_call["id"])

    out = await mw.awrap_tool_call(req, _ahandler)
    assert out.status == "error"
