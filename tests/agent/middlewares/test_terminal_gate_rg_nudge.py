"""TerminalGate rg -> code-intel advisory nudge (child profile only)."""

from __future__ import annotations

import asyncio
import shutil
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from agent.middlewares.terminal_gate.core import TerminalGate
from agent.tools.pub_base import rg_resolver
from tests.agent.middlewares._typing import as_any

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_RG_PATH = "/opt/bin/rg"


@pytest.fixture(autouse=True)
def _rg_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: _RG_PATH)
    monkeypatch.setattr(shutil, "which", lambda name: None)


def _request(command: str, *, session_id: str = "nudge-test") -> ToolCallRequest:
    call = {
        "name": "terminal",
        "args": {"commands": command},
        "id": "c-nudge",
        "type": "tool_call",
    }
    return ToolCallRequest(
        tool=as_any(call),
        tool_call=as_any(call),
        state={"session_id": session_id, "messages": []},
        runtime=as_any(None),
    )


def _message(content: Any = "src/a.py:1:def foo", *, status: str = "success") -> ToolMessage:
    return ToolMessage(
        content=content,
        name="terminal",
        tool_call_id="c-nudge",
        status=status,  # type: ignore[arg-type]
    )


def _handler(value: Any, calls: list[Any]) -> Any:
    def handler(request: ToolCallRequest) -> Any:
        calls.append(request)
        return value

    return handler


def _index(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    db = tmp_path / "index.db"
    db.write_bytes(b"nonempty")
    monkeypatch.setenv("SHERRY_CODE_INTEL_DB", str(db))


@pytest.mark.parametrize(
    "command",
    [
        'rg -n "def foo" src/',
        'rg -n "class Client" .',
        'rg -n "foo(" src/',
        'rg -n "import json" .',
        'rg -n "from foo import bar" .',
    ],
)
def test_symbol_rg_result_carries_code_intel_tip(
    command: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _index(monkeypatch, tmp_path)
    calls: list[Any] = []
    original = _message("src/a.py:1:def foo()")

    out = TerminalGate().wrap_tool_call(_request(command), _handler(original, calls))

    assert len(calls) == 1, "rg is advisory: the command must still execute"
    assert out is original
    assert "src/a.py:1:def foo()" in out.content
    assert "explore(" in out.content
    assert "callers(" in out.content


def test_async_twin_adds_the_tip(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _index(monkeypatch, tmp_path)
    calls: list[Any] = []

    async def go() -> Any:
        async def handler(request: ToolCallRequest) -> Any:
            calls.append(request)
            return _message("hit")

        return await TerminalGate().awrap_tool_call(_request('rg -n "def foo" src/'), handler)

    out = asyncio.run(go())

    assert len(calls) == 1
    assert "hit" in out.content
    assert "code-intel" in out.content


def test_main_profile_never_nudges(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _index(monkeypatch, tmp_path)
    calls: list[Any] = []
    original = _message("hit")

    out = TerminalGate(include_code_intel=False).wrap_tool_call(
        _request('rg -n "def foo" src/'), _handler(original, calls)
    )

    assert len(calls) == 1
    assert out is original
    assert "code-intel" not in out.content


def test_missing_index_suppresses_the_tip(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setenv("SHERRY_CODE_INTEL_DB", str(tmp_path / "missing.db"))
    calls: list[Any] = []
    original = _message("hit")

    out = TerminalGate().wrap_tool_call(_request('rg -n "def foo" src/'), _handler(original, calls))

    assert len(calls) == 1
    assert out is original
    assert "code-intel" not in out.content


def test_role_without_code_intel_suppresses_the_tip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _index(monkeypatch, tmp_path)
    calls: list[Any] = []
    original = _message("hit")

    out = TerminalGate(code_intel_available=False).wrap_tool_call(
        _request('rg -n "def foo" src/'), _handler(original, calls)
    )

    assert len(calls) == 1
    assert out is original
    assert "code-intel" not in out.content


def test_plain_text_rg_is_untouched(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _index(monkeypatch, tmp_path)
    calls: list[Any] = []
    original = _message("hit")

    out = TerminalGate().wrap_tool_call(_request("rg -n foo src/"), _handler(original, calls))

    assert len(calls) == 1
    assert out is original
    assert "code-intel" not in out.content


def test_error_result_is_not_nudged(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _index(monkeypatch, tmp_path)
    calls: list[Any] = []
    original = _message("boom", status="error")

    out = TerminalGate().wrap_tool_call(_request('rg -n "def foo" src/'), _handler(original, calls))

    assert len(calls) == 1
    assert out is original
    assert out.content == "boom"


def test_rg_missing_result_is_not_nudged(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _index(monkeypatch, tmp_path)
    calls: list[Any] = []
    original = _message("/bin/bash: line 1: rg: command not found")

    out = TerminalGate().wrap_tool_call(_request('rg -n "def foo" src/'), _handler(original, calls))

    assert len(calls) == 1
    assert out is original
    assert "code-intel" not in out.content
