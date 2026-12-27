"""Per-call sandbox grant HITL handlers: network_access + extra_writable_roots."""

from __future__ import annotations

from tests.agent.middlewares._typing import as_any, as_runtime, as_state

from typing import Any

import pytest

from agent.middlewares.humanInTheLoop import strategies
from agent.middlewares.humanInTheLoop.strategies import (
    ApprovalContext,
    ApprovalOutcome,
    ExtraWritableRootsApprovalHandler,
    NetworkAccessApprovalHandler,
)
from agent.middlewares.humanInTheLoop.types import HITLConfig
from agent.tools.pub_base.sandbox import (
    args_approval_digest,
    consume_sandbox_approval,
)

pytestmark = [pytest.mark.unit]


class _MW:
    def __init__(self, operator: str | None = "alice"):
        self.config = HITLConfig()
        self._operator = operator

    def _turn_operator(self, _state):
        return self._operator


def _ctx(session_id: str, *, operator: str | None = "alice") -> ApprovalContext:
    return ApprovalContext(
        mw=as_any(_MW(operator)),
        state=as_state({}),
        runtime=as_runtime(None),
        session_id=session_id,
        outcome=ApprovalOutcome(),
    )


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "args": args, "id": "call-grant"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    monkeypatch.delenv("SANDBOX_NETWORK", raising=False)
    monkeypatch.setenv("SANDBOX_POLICY", "auto")
    monkeypatch.delenv("SHERRY_YOLO_MODE", raising=False)
    yield


def test_network_access_deny_policy_blocks_without_card(monkeypatch):
    monkeypatch.setenv("SANDBOX_NETWORK", "deny")
    handler = NetworkAccessApprovalHandler()
    ctx = _ctx("s-net-deny-policy")
    call = _call("terminal", {"commands": "curl x", "network_access": True})
    assert handler.matches(call, ctx)
    assert handler.handle(call, ctx) is True
    assert ctx.outcome.artificial_tool_messages
    assert "SANDBOX_NETWORK=deny" in ctx.outcome.artificial_tool_messages[0].content


def test_network_access_allow_policy_passes_through(monkeypatch):
    monkeypatch.setenv("SANDBOX_NETWORK", "allow")
    handler = NetworkAccessApprovalHandler()
    ctx = _ctx("s-net-allow-policy")
    call = _call("terminal", {"commands": "curl x", "network_access": True})
    assert handler.handle(call, ctx) is False
    assert ctx.outcome.artificial_tool_messages == []


def test_network_access_ask_approval_records_one_shot_token(monkeypatch):
    monkeypatch.setenv("SANDBOX_NETWORK", "ask")
    captured: list[dict] = []

    def _interrupt(request):
        captured.append(request)
        return {"decisions": [{"type": "approve"}]}

    monkeypatch.setattr(strategies, "interrupt", _interrupt)
    handler = NetworkAccessApprovalHandler()
    ctx = _ctx("s-net-ask-approve")
    args = {"commands": "curl https://example.com", "network_access": True}
    call = _call("terminal", args)
    assert handler.handle(call, ctx) is False
    description = captured[0]["action_requests"][0]["description"]
    assert "curl https://example.com" in description
    digest = args_approval_digest("terminal", "curl https://example.com")
    assert consume_sandbox_approval("s-net-ask-approve", "network", digest)


def test_network_access_ask_headless_auto_denies(monkeypatch):
    monkeypatch.setenv("SANDBOX_NETWORK", "ask")
    handler = NetworkAccessApprovalHandler()
    ctx = _ctx("s-net-headless", operator=None)
    call = _call("python_repl", {"query": "requests.get('https://x')", "network_access": True})
    assert handler.handle(call, ctx) is True
    assert ctx.outcome.artificial_tool_messages
    assert "operator" in ctx.outcome.artificial_tool_messages[0].content.lower()


def test_network_access_reject_blocks_call(monkeypatch):
    monkeypatch.setenv("SANDBOX_NETWORK", "ask")
    monkeypatch.setattr(
        strategies,
        "interrupt",
        lambda request: {"decisions": [{"type": "reject", "message": "no net"}]},
    )
    handler = NetworkAccessApprovalHandler()
    ctx = _ctx("s-net-ask-reject")
    call = _call("terminal", {"commands": "curl x", "network_access": True})
    assert handler.handle(call, ctx) is True
    msg = ctx.outcome.artificial_tool_messages[0].content
    assert "User denied" in msg and "no net" in msg


def test_extra_roots_invalid_request_denied_without_card(monkeypatch):
    handler = ExtraWritableRootsApprovalHandler()
    ctx = _ctx("s-extra-invalid")
    call = _call("terminal", {"commands": "echo hi", "extra_writable_roots": ["relative/path"]})
    assert handler.matches(call, ctx)
    assert handler.handle(call, ctx) is True
    assert "Invalid extra_writable_roots" in ctx.outcome.artificial_tool_messages[0].content


def test_extra_roots_approval_records_token_and_shows_paths(tmp_path, monkeypatch):
    extra = tmp_path / "extra"
    extra.mkdir()
    captured: list[dict] = []

    def _interrupt(request):
        captured.append(request)
        return {"decisions": [{"type": "approve"}]}

    monkeypatch.setattr(strategies, "interrupt", _interrupt)
    handler = ExtraWritableRootsApprovalHandler()
    ctx = _ctx("s-extra-approve")
    args = {"commands": "echo hi", "extra_writable_roots": [str(extra)]}
    call = _call("terminal", args)
    assert handler.handle(call, ctx) is False
    description = captured[0]["action_requests"][0]["description"]
    assert str(extra.resolve()) in description
    digest = args_approval_digest("terminal", "echo hi", extra_writable_roots=[str(extra)])
    assert consume_sandbox_approval("s-extra-approve", "extra_roots", digest)


def test_extra_roots_headless_and_reject_block(tmp_path, monkeypatch):
    extra = tmp_path / "extra"
    extra.mkdir()
    call = _call("terminal", {"commands": "echo hi", "extra_writable_roots": [str(extra)]})

    ctx = _ctx("s-extra-headless", operator=None)
    handler = ExtraWritableRootsApprovalHandler()
    assert handler.handle(call, ctx) is True
    assert ctx.outcome.artificial_tool_messages

    monkeypatch.setattr(
        strategies,
        "interrupt",
        lambda request: {"decisions": [{"type": "reject", "message": "no"}]},
    )
    ctx2 = _ctx("s-extra-reject")
    call2 = _call("terminal", {"commands": "echo hi", "extra_writable_roots": [str(extra)]})
    assert handler.handle(call2, ctx2) is True
    assert "User denied" in ctx2.outcome.artificial_tool_messages[0].content


def test_extra_roots_policy_off_passes_to_tool_layer(monkeypatch, tmp_path):
    monkeypatch.setenv("SANDBOX_POLICY", "off")
    extra = tmp_path / "extra"
    extra.mkdir()
    handler = ExtraWritableRootsApprovalHandler()
    ctx = _ctx("s-extra-off")
    call = _call("terminal", {"commands": "echo hi", "extra_writable_roots": [str(extra)]})
    assert handler.handle(call, ctx) is False
    assert ctx.outcome.artificial_tool_messages == []
