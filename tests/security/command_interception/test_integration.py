"""Tool-layer + HITL integration: all scopes share the same engine decisions."""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.tools import ToolException

import agent.tools.pub_base.sandbox_guard as sandbox_guard
import agent.tools.terminal.core as terminal_core
from agent.middlewares.humanInTheLoop.approval import ApprovalPipeline
from agent.middlewares.humanInTheLoop.types import HITLConfig
from agent.tools.pub_base.sandbox import SandboxPolicy
from agent.tools.terminal import SafeShellTool

pytestmark = [pytest.mark.unit]


def _tool(metadata: dict | None = None) -> SafeShellTool:
    tool = SafeShellTool()
    tool.handle_tool_error = True
    if metadata:
        tool.metadata = {**tool.metadata, **metadata}
    return tool


def _set_policy(monkeypatch, policy: SandboxPolicy) -> None:
    monkeypatch.setattr(sandbox_guard, "read_policy", lambda: policy)
    monkeypatch.setattr(terminal_core, "read_policy", lambda: policy)


def _no_spawn(monkeypatch) -> list[dict]:
    record: list[dict] = []

    def fake_run(self, *args, **kwargs):
        record.append({"args": args, "kwargs": kwargs})
        return "ran"

    monkeypatch.setattr(SafeShellTool, "_run_with_encoding", fake_run)
    return record


def test_child_critical_is_blocked_before_spawn(monkeypatch):
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    record = _no_spawn(monkeypatch)
    tool = _tool({"caller_scope": "subagent"})

    with pytest.raises(ToolException, match="Blocked:"):
        tool._run("git push --force origin main")
    assert record == []


@pytest.mark.parametrize(
    "command",
    [
        "dd of=/dev/sda if=/dev/zero",
        "chmod 777 /",
        "chown -R root /",
        "sysctl -w x=1",
        "iptables -F",
        "echo $(whoami)",
    ],
)
def test_child_blocks_hardline_and_suspicious(monkeypatch, command):
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    record = _no_spawn(monkeypatch)
    tool = _tool({"caller_scope": "subagent"})

    with pytest.raises(ToolException, match="Blocked"):
        tool._run(command)
    assert record == []


def test_child_inherited_yolo_allows_critical_but_not_hardline(monkeypatch):
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    record = _no_spawn(monkeypatch)
    tool = _tool({"caller_scope": "subagent", "sandbox_operator": True})

    assert tool._run("git push --force origin main") == "ran"
    assert len(record) == 1
    with pytest.raises(ToolException, match="Blocked: unsafe command."):
        tool._run("dd of=/dev/sda if=/dev/zero")
    assert len(record) == 1


def test_child_normal_install_still_runs(monkeypatch):
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    record = _no_spawn(monkeypatch)
    tool = _tool({"caller_scope": "subagent"})

    assert tool._run("pip install requests") == "ran"
    assert len(record) == 1


def test_async_child_critical_is_blocked(monkeypatch):
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    tool = _tool({"caller_scope": "subagent"})
    with pytest.raises(ToolException, match="Blocked:"):
        asyncio.run(tool._arun("git push --force origin main"))


def test_main_long_option_rm_blocked_at_tool_layer(monkeypatch):
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    record = _no_spawn(monkeypatch)
    tool = _tool()
    with pytest.raises(ToolException, match="Blocked: unsafe command."):
        tool._run("rm --recursive --force .git")
    assert record == []


def test_main_quoted_commit_message_is_not_blocked(monkeypatch):
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    record = _no_spawn(monkeypatch)
    tool = _tool()
    assert tool._run('git commit -m "docs: explain rm -rf / danger"') == "ran"
    assert len(record) == 1


def test_approval_pipeline_uses_engine_gap_fixes():
    pipeline = ApprovalPipeline(HITLConfig(), lambda *a: None)
    hard = pipeline.check_command("dd of=/dev/sda if=/dev/zero", "s-hard-gap")
    assert hard.approved is False and hard.decision is not None
    assert "Hardline" in hard.reason

    long_rm = pipeline.check_command("rm --recursive --force .git", "s-long-rm")
    assert long_rm.approved is False and long_rm.decision is None
    assert "rm_recursive_force" in long_rm.reason

    quoted = pipeline.check_command('git commit -m "docs: explain rm -rf / danger"', "s-quoted")
    assert quoted.approved is True

    suspicious = pipeline.check_command("echo $(whoami)", "s-susp")
    assert suspicious.approved is False and suspicious.requires_user is True


def test_guarded_tool_face_inherits_terminal_policy(monkeypatch):
    from agent.tools.ldw.guarded_face import guarded_tool_face

    _set_policy(monkeypatch, SandboxPolicy.OFF)
    record = _no_spawn(monkeypatch)
    raw = _tool({"caller_scope": "subagent", "high_risk": False, "idempotent": False})
    wrapped = guarded_tool_face([raw], "s-ldw")[0]

    out = asyncio.run(wrapped.ainvoke({"commands": "echo $(whoami)"}))
    assert isinstance(out, str) and "Blocked" in out
    assert record == []


def test_ptc_rpc_inherits_terminal_hardline_and_suspicious(tmp_path, monkeypatch):
    from agent.tools.ptc.rpc_server import PtcRpcServer

    monkeypatch.setenv("SHERRY_HIGH_RISK_GUARD_PATH", str(tmp_path / "guard.db"))
    _set_policy(monkeypatch, SandboxPolicy.OFF)
    raw = _tool(
        {
            "caller_scope": "subagent",
            "high_risk": False,
            "idempotent": False,
            "scan_keywords": True,
        }
    )
    server = PtcRpcServer({"terminal": raw}, None, 10, "agent:main:subagent:ptc", scope="root")

    for command in ("chmod 777 /", "dd of=/dev/sda if=/dev/zero", "echo $(whoami)"):
        response = server._dispatch("terminal", {"commands": command})
        assert response["ok"] is True, response
        assert "Blocked" in str(response["result"]), (command, response)


def test_requires_user_blocks_smart_approval(monkeypatch):
    from agent.middlewares.humanInTheLoop.approval import ApprovalResult
    from agent.middlewares.humanInTheLoop.strategies import (
        ApprovalContext,
        ApprovalOutcome,
        TerminalApprovalHandler,
    )
    from agent.middlewares.humanInTheLoop.types import ApprovalMode

    calls: list[str] = []

    class _Approval:
        def check_command(self, command, session_id):
            return ApprovalResult(
                approved=False,
                decision=None,
                reason="Suspicious shell construct",
                pattern_key="command_substitution",
                requires_user=True,
            )

        def smart_approve(self, command):
            calls.append(command)
            from agent.middlewares.humanInTheLoop.types import SmartApprovalResult

            return SmartApprovalResult.APPROVE

    class _MW:
        config = HITLConfig(mode=ApprovalMode.SMART)
        approval = _Approval()

        def _turn_operator(self, state):
            return None

    tool_call = {"name": "terminal", "args": {"commands": "echo $(whoami)"}, "id": "c1"}
    ctx = ApprovalContext(
        mw=_MW(),  # type: ignore[arg-type]
        state={},
        runtime=None,  # type: ignore[arg-type]
        session_id="s-susp",
        outcome=ApprovalOutcome(),
    )
    handled = TerminalApprovalHandler().handle(tool_call, ctx)
    assert handled is True
    assert calls == [], "PROMPT_USER must never consult SMART approval"
    assert ctx.outcome.artificial_tool_messages, "must deny without invoking SMART"
    assert ctx.outcome.artificial_tool_messages[0].status == "error"
