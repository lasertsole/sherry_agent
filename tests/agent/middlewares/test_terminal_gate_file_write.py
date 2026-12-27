"""TerminalGate file-write interception (both chains)."""

from __future__ import annotations

import asyncio
import shutil
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from agent.middlewares.terminal_gate.core import TerminalGate
from agent.tools.pub_base import rg_resolver
from config.features.agent_side.terminal_gate import TERMINAL_GATE
from tests.agent.middlewares._typing import as_any

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_RG_PATH = "/opt/bin/rg"


@pytest.fixture(autouse=True)
def _rg_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: _RG_PATH)
    monkeypatch.setattr(shutil, "which", lambda name: None)


def _request(
    commands: Any,
    *,
    name: str = "terminal",
    session_id: str = "write-gate-test",
) -> ToolCallRequest:
    call = {
        "name": name,
        "args": {"commands": commands},
        "id": "c-write",
        "type": "tool_call",
    }
    return ToolCallRequest(
        tool=as_any(call),
        tool_call=as_any(call),
        state={"session_id": session_id, "messages": []},
        runtime=as_any(None),
    )


def _handler(value: Any, calls: list[Any]) -> Any:
    def handler(request: ToolCallRequest) -> Any:
        calls.append(request)
        return value

    return handler


def _message(content: Any = "ok") -> ToolMessage:
    return ToolMessage(content=content, name="terminal", tool_call_id="c-write", status="success")


@pytest.mark.parametrize(
    ("command", "needle"),
    [
        ("sed -i 's/old/new/' file.ts", "sed -i"),
        ('echo "content" > file.ts', "redirection"),
        ("cat > file.ts << EOF\nhi\nEOF", "cat >"),
        ("echo hi | tee file.ts", "tee"),
        ("cp src.ts dst.ts", "cp/mv"),
        ("mv src.ts dst.ts", "cp/mv"),
        ("command > file.ts", "redirection"),
        ("command >> file.ts", "append"),
        ("python -c \"open('f.ts','w').write('x')\"", "python -c"),
        ("python3 -c \"from pathlib import Path; Path('f').write_text('x')\"", "python -c"),
        ("perl -pi -e 's/a/b/' f.ts", "perl -i"),
        ("dd if=/dev/zero of=out.bin count=1", "dd"),
        ("rm file.ts", "rm"),
        ("rm -rf build", "rm"),
        ("truncate -s 0 file.ts", "truncate"),
        ("shred -u file.ts", "shred"),
        ("install -m 644 a b", "install"),
    ],
)
def test_blocks_terminal_file_writes(command: str, needle: str) -> None:
    calls: list[Any] = []

    out = TerminalGate().wrap_tool_call(_request(command), _handler(_message(), calls))

    assert calls == []
    assert isinstance(out, ToolMessage)
    assert out.status == "error"
    assert out.name == "terminal"
    assert needle in out.content
    assert "patch_file" in out.content
    assert "write_file" in out.content


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "cat file.ts",
        "git commit -m 'msg'",
        "git push",
        "pytest -q",
        'echo "hello"',
        "python test.py",
        "rg -n foo src/",
        "command >/dev/null",
        'node -e "const f = (x) => x + 1; console.log(f(1))"',
        'node -e "console.log(1 >= 1)"',
    ],
)
def test_allows_read_only_and_execution_commands(command: str) -> None:
    calls: list[Any] = []
    original = _message("ran")

    out = TerminalGate().wrap_tool_call(_request(command), _handler(original, calls))

    assert len(calls) == 1
    assert out is original


def test_blocks_commands_list_with_file_write() -> None:
    calls: list[Any] = []

    out = TerminalGate().wrap_tool_call(
        _request(["cd /app", "sed -i 's/a/b/' file.ts"]),
        _handler(_message(), calls),
    )

    assert calls == []
    assert isinstance(out, ToolMessage) and out.status == "error"


def test_gate_disabled_allows_file_write(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(TERMINAL_GATE, "terminal_write_gate_enabled", False)
    calls: list[Any] = []
    original = _message("ran")

    out = TerminalGate().wrap_tool_call(
        _request("sed -i 's/a/b/' file.ts"), _handler(original, calls)
    )

    assert len(calls) == 1
    assert out is original


def test_grep_still_blocked_after_extension() -> None:
    calls: list[Any] = []

    out = TerminalGate().wrap_tool_call(
        _request("grep -rn foo ."), _handler(_message("ran"), calls)
    )

    assert calls == []
    assert isinstance(out, ToolMessage) and out.status == "error"
    assert "grep" in out.content and "rg" in out.content


def test_grep_allowed_when_rg_unavailable_but_file_write_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: None)

    calls: list[Any] = []
    grep_out = TerminalGate().wrap_tool_call(
        _request("grep -rn foo ."), _handler(_message("grep ok"), calls)
    )
    assert len(calls) == 1
    assert grep_out.status == "success"

    write_calls: list[Any] = []
    write_out = TerminalGate().wrap_tool_call(
        _request("sed -i 's/a/b/' file.ts"), _handler(_message(), write_calls)
    )
    assert write_calls == []
    assert isinstance(write_out, ToolMessage) and write_out.status == "error"


def test_non_terminal_tool_untouched() -> None:
    calls: list[Any] = []
    original = _message('{"ok": true}')

    out = TerminalGate().wrap_tool_call(
        _request("sed -i 's/a/b/' file.ts", name="patch_file"),
        _handler(original, calls),
    )

    assert len(calls) == 1
    assert out is original


def test_async_twin_blocks_file_write() -> None:
    calls: list[Any] = []

    async def go() -> Any:
        async def handler(_request: ToolCallRequest) -> Any:
            calls.append(_request)
            return _message("ran")

        return await TerminalGate().awrap_tool_call(_request("echo x > file.ts"), handler)

    out = asyncio.run(go())

    assert calls == []
    assert isinstance(out, ToolMessage) and out.status == "error"
