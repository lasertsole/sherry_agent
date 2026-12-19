"""Tests for the grep gate (child AND main chains).

When ripgrep resolves and is usable, a terminal call invoking grep/egrep/fgrep
(including inside a longer compound command or a pipeline) is refused BEFORE
execution with an error naming the rg invocation to use. When ripgrep is
unavailable (or a terminal result reports rg missing), the gate degrades to
pass-through so grep still works. Both chains share the same block contract.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any

import asyncio
import shutil
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

import agent.core as agent_core
from agent.middlewares.subagent_grep_nudge import core as nudge_core
from agent.middlewares.subagent_grep_nudge.core import SubagentGrepNudge
from agent.tools.pub_base.grep_detect import grep_search_segments
from agent.tools.pub_base import rg_resolver
from agent.tools.subagent.spawn.core import _build_child_middlewares
from agent.tools.subagent.types.functional_role import FunctionalRole
from config.features.agent_side.subagent_grep_nudge import SUBAGENT_GREP_NUDGE
from runtime import state_register_mem

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_RG_PATH = "/opt/bin/rg"


@pytest.fixture(autouse=True)
def _rg_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default: ripgrep is resolvable at a fake path; override per test."""
    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: _RG_PATH)
    monkeypatch.setattr(shutil, "which", lambda name: None)


@pytest.fixture
def sid(request: pytest.FixtureRequest) -> Iterator[str]:
    value = "grep-gate-" + request.node.name[:32] + "-" + uuid.uuid4().hex[:6]
    yield value
    state_register_mem.clear_session(value)


def _request(
    name: str = "terminal",
    *,
    commands: Any = "grep -rn foo .",
    session_id: str = "gate-test",
    args: dict[str, Any] | None = None,
) -> ToolCallRequest:
    call = {
        "name": name,
        "args": {"commands": commands} if args is None else args,
        "id": "c1",
        "type": "tool_call",
    }
    return ToolCallRequest(
        tool=as_any(call),
        tool_call=as_any(call),
        state={"session_id": session_id, "messages": []},
        runtime=as_any(None),
    )


def _handler(value: Any, calls: list[Any] | None = None) -> Callable[[ToolCallRequest], Any]:
    def handler(request: ToolCallRequest) -> Any:
        if calls is not None:
            calls.append(request)
        return value

    return handler


def _message(content: Any = "raw output", *, name: str = "terminal") -> ToolMessage:
    return ToolMessage(content=content, name=name, tool_call_id="c1", status="success")


# -- detect (pure function) -------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "grep -rn foo .",
        "cd /app && grep -rn foo .",
        "cd /app; ls -la; grep -rn foo . | head -20",
        "pytest -q | grep FAILED",
        "FOO=1 grep -rn x .",
        "X=$(grep -rn a .)",
        "sleep 1 & grep x",
        'for f in a b; do grep -n x "$f"; done',
        "find src -name '*.py' -exec grep -n foo {} +",
        "echo ok | xargs grep -n foo",
        "bash -c 'grep -rn foo .'",
        "bash -lc 'grep -rn foo .'",
        "env FOO=1 grep -rn foo .",
        "timeout 30 grep -rn foo .",
        "sudo -u root grep -rn foo .",
        "nice -n 10 grep -rn foo .",
        "cd /app && python -m pytest -q | grep -E 'FAILED|ERROR' && echo done",
        "/usr/bin/grep -rn foo .",
    ],
)
def test_detects_grep_in_long_and_compound_commands(command: str) -> None:
    hits = grep_search_segments(command)

    assert hits, command
    assert any("grep" in hit for hit in hits)


@pytest.mark.parametrize(
    "command",
    [
        'echo "grep foo"',
        "git grep foo",
        "rg -n foo src/",
        "python grep.py",
        "pytest -q",
        "cmd 2>&1 | grep_out x",
    ],
)
def test_ignores_non_grep_invocations(command: str) -> None:
    assert grep_search_segments(command) == []


def test_detects_two_grep_segments() -> None:
    hits = grep_search_segments("grep -rn a . && cd sub && grep -n b x.py")

    assert len(hits) == 2


def test_list_commands_joined() -> None:
    text = SubagentGrepNudge._commands_text({"commands": ["cd x", "grep -rn y ."]})
    assert grep_search_segments(text) == ["grep -rn y ."]


# -- gate semantics --------------------------------------------------------


def test_blocks_grep_before_execution(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        nudge_core,
        "record_trajectory_event",
        lambda session_id, kind, payload: events.append((session_id, kind, payload)),
    )
    calls: list[Any] = []
    nudge = SubagentGrepNudge()

    out = nudge.wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message("should not run"), calls)
    )

    assert calls == [], "grep must be refused before the terminal handler runs"
    assert isinstance(out, ToolMessage)
    assert out.status == "error"
    assert out.tool_call_id == "c1"
    assert out.name == "terminal"
    assert "blocked" in out.content
    assert "rg" in out.content
    assert _RG_PATH in out.content
    assert events and events[0][1] == "interception"
    assert events[0][2]["kind"] == "grep_blocked"
    assert events[0][2]["segments"] == 1


def test_blocks_grep_inside_long_compound_command(sid: str) -> None:
    calls: list[Any] = []
    nudge = SubagentGrepNudge()
    command = "cd /app && git status --short && grep -rn target src/ | head -30"

    out = nudge.wrap_tool_call(
        _request("terminal", commands=command, session_id=sid),
        _handler(_message("ran"), calls),
    )

    assert calls == []
    assert isinstance(out, ToolMessage)
    assert out.status == "error"
    assert "grep -rn target src/" in out.content


def test_blocks_piped_grep(sid: str) -> None:
    calls: list[Any] = []
    nudge = SubagentGrepNudge()

    out = nudge.wrap_tool_call(
        _request("terminal", commands="pytest -q | grep FAILED", session_id=sid),
        _handler(_message("ran"), calls),
    )

    assert calls == []
    assert isinstance(out, ToolMessage)
    assert out.status == "error"


def test_blocks_grep_on_both_main_and_child_profiles(sid: str) -> None:
    for nudge in (
        SubagentGrepNudge(include_code_intel=False),
        SubagentGrepNudge(code_intel_available=True),
        SubagentGrepNudge(code_intel_available=False),
    ):
        calls: list[Any] = []
        out = nudge.wrap_tool_call(
            _request("terminal", session_id=sid), _handler(_message("ran"), calls)
        )
        assert calls == []
        assert isinstance(out, ToolMessage) and out.status == "error"


def test_rg_call_passes_through_unchanged(sid: str) -> None:
    calls: list[Any] = []
    original = _message("rg hits")
    nudge = SubagentGrepNudge()

    out = nudge.wrap_tool_call(
        _request("terminal", commands="rg -n foo src/", session_id=sid),
        _handler(original, calls),
    )

    assert len(calls) == 1
    assert out is original
    assert nudge._ready is True


def test_degrades_to_grep_when_ripgrep_missing(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: None)
    calls: list[Any] = []
    original = _message("grep hits")
    nudge = SubagentGrepNudge()

    out = nudge.wrap_tool_call(_request("terminal", session_id=sid), _handler(original, calls))

    assert len(calls) == 1
    assert out is original
    assert out.status == "success"
    assert nudge._ready is False


def test_disabled_passes_grep(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(SUBAGENT_GREP_NUDGE, "enabled", False)
    calls: list[Any] = []
    original = _message("grep hits")

    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(original, calls)
    )

    assert len(calls) == 1
    assert out is original


def test_terminal_rg_missing_degrades_future_grep(sid: str) -> None:
    nudge = SubagentGrepNudge()
    missing = _message("/bin/bash: line 8: rg: command not found")

    out = nudge.wrap_tool_call(
        _request("terminal", commands="rg -n foo src/", session_id=sid),
        _handler(missing),
    )
    assert out is missing
    assert nudge._ready is False

    calls: list[Any] = []
    grep_result = _message("grep hits")
    later = nudge.wrap_tool_call(_request("terminal", session_id=sid), _handler(grep_result, calls))
    assert len(calls) == 1
    assert later is grep_result


def test_non_terminal_tool_untouched(sid: str) -> None:
    calls: list[Any] = []
    original = _message('{"matches": []}', name="search_files")

    out = SubagentGrepNudge().wrap_tool_call(
        _request("search_files", args={"pattern": "grep foo"}, session_id=sid),
        _handler(original, calls),
    )

    assert len(calls) == 1
    assert out is original


def test_commands_list_form_blocked(sid: str) -> None:
    calls: list[Any] = []

    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", commands=["cd x", "grep -rn y ."], session_id=sid),
        _handler(_message(), calls),
    )

    assert calls == []
    assert isinstance(out, ToolMessage) and out.status == "error"


def test_async_twin_blocks_grep(sid: str) -> None:
    calls: list[Any] = []

    async def go() -> Any:
        async def handler(_request: ToolCallRequest) -> Any:
            calls.append(_request)
            return _message("ran")

        return await SubagentGrepNudge().awrap_tool_call(
            _request("terminal", session_id=sid), handler
        )

    out = asyncio.run(go())

    assert calls == []
    assert isinstance(out, ToolMessage) and out.status == "error"


# -- chain assembly --------------------------------------------------------


def _child_chain(role: FunctionalRole = FunctionalRole.GENERAL) -> list[Any]:
    return _build_child_middlewares(
        auxiliary_llm=None,
        main_llm_context_window=131_072,
        functional_role=role,
    )


def test_child_chain_includes_gate_last() -> None:
    names = [type(mw).__name__ for mw in _child_chain()]

    assert names[-1] == "SubagentGrepNudge"
    assert names[-2] == "InvalidToolCallRepairMiddleware"
    assert "ExecutionAdvisorGate" not in names


def test_main_chain_includes_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHERRY_EVAL_EXECUTION_ADVISOR", "0")
    chain = agent_core._build_middlewares(
        fallback_chain=None,
        auxiliary_llm=None,
        main_llm_context_window=131_072,
        compression_trigger_ratio=0.8,
    )

    names = [type(mw).__name__ for mw in chain]
    assert names[-1] == "SubagentGrepNudge"
    nudge = chain[-1]
    assert isinstance(nudge, SubagentGrepNudge)
    assert nudge._include_code_intel is False


def test_role_flag_passed() -> None:
    researcher = [
        mw for mw in _child_chain(FunctionalRole.RESEARCHER) if isinstance(mw, SubagentGrepNudge)
    ]

    assert len(researcher) == 1 and researcher[0]._role_ok is True
    assert researcher[0]._include_code_intel is True
