"""Per-call sandbox grants: network_access approval + extra_writable_roots."""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.tools import ToolException

import agent.tools.pub_base.sandbox as sandbox
import agent.tools.terminal.core as terminal_core
from agent.tools.pub_base.sandbox import (
    NetworkPolicy,
    SandboxPolicy,
    args_approval_digest,
    consume_sandbox_approval,
    record_sandbox_approval,
    resolve_sandbox_grants,
    validate_extra_writable_roots,
)
from agent.tools.terminal import SafeShellTool

pytestmark = [pytest.mark.unit]


class _Backend:
    supports_read_only_subpaths = True

    def __init__(self):
        self.calls = []

    def probe(self):
        return True

    def sandbox_shell(self, cmd):
        return ["/bin/sh", "-c", cmd]

    def wrap(
        self,
        cmd,
        env,
        writable_roots,
        *,
        allow_network=False,
        read_only_subpaths=(),
        network_policy=None,
    ):
        self.calls.append(
            {
                "writable_roots": tuple(writable_roots),
                "network_policy": network_policy,
                "read_only_subpaths": tuple(read_only_subpaths),
            }
        )
        return ["wrapped", *cmd], env


def _setup_terminal(monkeypatch, tmp_path, *, network="inherit"):
    project = tmp_path / "proj"
    (project / ".git" / "hooks").mkdir(parents=True)
    (project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (project / ".sherry").mkdir()
    backend = _Backend()
    monkeypatch.setattr(terminal_core, "get_backend", lambda policy: backend)
    monkeypatch.setattr(terminal_core, "read_policy", lambda: SandboxPolicy.AUTO)
    monkeypatch.setattr(terminal_core, "read_network_policy", lambda: NetworkPolicy(network))
    monkeypatch.setattr(sandbox, "read_policy", lambda: SandboxPolicy.AUTO)
    monkeypatch.setattr(sandbox, "read_network_policy", lambda: NetworkPolicy(network))
    monkeypatch.setattr(
        SafeShellTool,
        "_resolve_cwd",
        lambda self, session_id: str(project),
    )
    monkeypatch.setattr(
        SafeShellTool,
        "_run_wrapped",
        lambda self, argv, env, cwd, **kw: "ran",
    )
    return project, backend


def test_network_access_requires_approval_under_ask(monkeypatch, tmp_path):
    _project, _backend = _setup_terminal(monkeypatch, tmp_path, network="ask")
    tool = SafeShellTool()
    with pytest.raises(ToolException, match="Network access requires main-session"):
        tool._run("echo hi", session_id="s-net-ask", network_access=True)


def test_network_access_denied_policy_fails_closed(monkeypatch, tmp_path):
    _project, _backend = _setup_terminal(monkeypatch, tmp_path, network="deny")
    tool = SafeShellTool()
    with pytest.raises(ToolException, match="denied by SANDBOX_NETWORK=deny"):
        tool._run("echo hi", session_id="s-net-deny", network_access=True)


def test_network_access_allowed_policy_is_redundant(monkeypatch, tmp_path):
    _project, backend = _setup_terminal(monkeypatch, tmp_path, network="allow")
    tool = SafeShellTool()
    assert tool._run("echo hi", session_id="s-net-allow", network_access=True) == "ran"
    assert backend.calls[-1]["network_policy"] is NetworkPolicy.ALLOW


def test_network_access_approved_token_is_consumed_once(monkeypatch, tmp_path):
    _project, backend = _setup_terminal(monkeypatch, tmp_path, network="ask")
    tool = SafeShellTool()
    digest = args_approval_digest("terminal", "echo hi")
    record_sandbox_approval("s-net-once", "network", digest)
    assert tool._run("echo hi", session_id="s-net-once", network_access=True) == "ran"
    assert backend.calls[-1]["network_policy"] is NetworkPolicy.ALLOW
    with pytest.raises(ToolException, match="Network access requires"):
        tool._run("echo hi", session_id="s-net-once", network_access=True)


def test_extra_writable_roots_require_approval_and_merge_bind(monkeypatch, tmp_path):
    _project, backend = _setup_terminal(monkeypatch, tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir()
    tool = SafeShellTool()
    with pytest.raises(ToolException, match="Extra writable roots require"):
        tool._run("echo hi", session_id="s-extra", extra_writable_roots=[str(extra)])
    digest = args_approval_digest("terminal", "echo hi", extra_writable_roots=[str(extra)])
    record_sandbox_approval("s-extra", "extra_roots", digest)
    assert (
        tool._run(
            "echo hi",
            session_id="s-extra",
            extra_writable_roots=[str(extra)],
        )
        == "ran"
    )
    assert extra.resolve() in backend.calls[-1]["writable_roots"]
    # One-shot: the same digest is consumed.
    assert not consume_sandbox_approval("s-extra", "extra_roots", digest)


def test_extra_writable_roots_rejects_subagent_and_off(monkeypatch, tmp_path):
    _project, _backend = _setup_terminal(monkeypatch, tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir()
    tool = SafeShellTool()
    tool.metadata = {**tool.metadata, "caller_scope": "subagent"}
    with pytest.raises(ToolException, match="main-session human approval"):
        tool._run("echo hi", session_id="s-scope", extra_writable_roots=[str(extra)])
    monkeypatch.setattr(sandbox, "read_policy", lambda: SandboxPolicy.OFF)
    with pytest.raises(ValueError, match="SANDBOX_POLICY=off"):
        resolve_sandbox_grants(
            tool_name="terminal",
            session_id="s-off",
            command_text="echo hi",
            scope="main",
            extra_writable_roots=[str(extra)],
        )


@pytest.mark.parametrize("bad", ["relative/path", "/definitely/does/not/exist"])
def test_validate_extra_writable_roots_rejects_bad_paths(bad):
    with pytest.raises(ValueError):
        validate_extra_writable_roots([bad])


def test_validate_extra_writable_roots_rejects_root_home_creds_protected(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for bad in (Path("/"), home, home / ".ssh"):
        with pytest.raises(ValueError):
            validate_extra_writable_roots([str(bad)])
    project = tmp_path / "proj"
    (project / ".git" / "hooks").mkdir(parents=True)
    for bad in (project / ".git", project / ".git" / "hooks", project / ".sherry"):
        with pytest.raises(ValueError):
            validate_extra_writable_roots([str(bad)], project_root=project)
    # Too many roots.
    roots = []
    for i in range(4):
        d = tmp_path / f"d{i}"
        d.mkdir()
        roots.append(str(d))
    with pytest.raises(ValueError, match="at most 3"):
        validate_extra_writable_roots(roots)


def test_extra_writable_roots_adds_protected_subpaths_for_extra_root(monkeypatch, tmp_path):
    _project, backend = _setup_terminal(monkeypatch, tmp_path)
    extra = tmp_path / "repo2"
    (extra / ".git" / "hooks").mkdir(parents=True)
    (extra / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    digest = args_approval_digest("terminal", "echo hi", extra_writable_roots=[str(extra)])
    record_sandbox_approval("s-extra-prot", "extra_roots", digest)
    tool = SafeShellTool()
    assert (
        tool._run("echo hi", session_id="s-extra-prot", extra_writable_roots=[str(extra)]) == "ran"
    )
    ro = backend.calls[-1]["read_only_subpaths"]
    assert (extra / ".git" / "hooks").resolve() in ro
    assert (extra / ".git" / "config").resolve() in ro


def test_hitl_approved_extra_roots_flow_into_terminal_wrap(monkeypatch, tmp_path):
    """Handler approval token is consumed by the tool layer on the same call."""
    from tests.agent.middlewares._typing import as_any, as_runtime, as_state

    from agent.middlewares.humanInTheLoop import strategies
    from agent.middlewares.humanInTheLoop.strategies import (
        ApprovalContext,
        ApprovalOutcome,
        ExtraWritableRootsApprovalHandler,
    )
    from agent.middlewares.humanInTheLoop.types import HITLConfig

    _project, backend = _setup_terminal(monkeypatch, tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir()
    session_id = "s-extra-e2e"

    class _MW:
        config = HITLConfig()

        def _turn_operator(self, _state):
            return "alice"

    monkeypatch.setattr(
        strategies,
        "interrupt",
        lambda request: {"decisions": [{"type": "approve"}]},
    )
    call = {
        "name": "terminal",
        "args": {"commands": "echo hi", "extra_writable_roots": [str(extra)]},
        "id": "call-extra-e2e",
    }
    ctx = ApprovalContext(
        mw=as_any(_MW()),
        state=as_state({}),
        runtime=as_runtime(None),
        session_id=session_id,
        outcome=ApprovalOutcome(),
    )
    assert ExtraWritableRootsApprovalHandler().handle(call, ctx) is False
    assert ctx.outcome.artificial_tool_messages == []

    tool = SafeShellTool()
    assert (
        tool._run(
            "echo hi",
            session_id=session_id,
            extra_writable_roots=[str(extra)],
        )
        == "ran"
    )
    assert extra.resolve() in backend.calls[-1]["writable_roots"]


def test_extra_roots_emit_audit_event(monkeypatch, tmp_path):
    _project, _backend = _setup_terminal(monkeypatch, tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir()
    events: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(
        "agent.trajectory_events.record_trajectory_event",
        lambda sid, kind, payload: events.append((sid, kind, payload)),
    )
    digest = args_approval_digest("terminal", "echo hi", extra_writable_roots=[str(extra)])
    record_sandbox_approval("s-audit-extra", "extra_roots", digest)
    tool = SafeShellTool()
    assert (
        tool._run(
            "echo hi",
            session_id="s-audit-extra",
            extra_writable_roots=[str(extra)],
        )
        == "ran"
    )
    extra_events = [e for e in events if e[1] == "sandbox_extra_roots"]
    assert extra_events and extra_events[0][0] == "s-audit-extra"
    assert extra_events[0][2]["roots"] == [str(extra.resolve())]
