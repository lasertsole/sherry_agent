"""Tests for the advisory grep nudge (child AND main chains).

The detector must be conservative (only real file-search segments), and the
nudge must stay advisory: the terminal call runs unchanged, the tool result is
only decorated, and every availability decision lives in instance memory.

Child chains get the code-intel wording; the MAIN chain runs the same
middleware with ``include_code_intel=False``: its hint names ONLY the
ripgrep-backed ``search_files`` (the main agent has no code-intel tools) and
stays silent when ripgrep cannot be resolved.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any

import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

import agent.core as agent_core
from agent.middlewares.subagent_grep_nudge import core as nudge_core
from agent.middlewares.subagent_grep_nudge.core import SubagentGrepNudge
from agent.middlewares.subagent_grep_nudge.detect import grep_search_segments
from agent.tools.pub_base import rg_resolver
from agent.tools.subagent.spawn.core import _build_child_middlewares
from agent.tools.subagent.types.functional_role import FunctionalRole
from config.features.agent_side.subagent_grep_nudge import SUBAGENT_GREP_NUDGE
from runtime import state_register_mem

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_SUFFIX = "[code-intel nudge]"
_MAIN_SUFFIX = "[search nudge]"


@pytest.fixture(autouse=True)
def _probe_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the in-memory probe deterministic; overriding tests patch again."""
    monkeypatch.setattr(nudge_core, "code_intel_ready", lambda: True)


@pytest.fixture
def sid(request: pytest.FixtureRequest) -> Iterator[str]:
    value = "nudge-" + request.node.name[:32] + "-" + uuid.uuid4().hex[:6]
    yield value
    state_register_mem.clear_session(value)


def _request(
    name: str = "terminal",
    *,
    commands: Any = "grep -rn foo .",
    session_id: str = "nudge-test",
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


# ── detect (pure function) ─────────────────────────────────────────────────


def test_detects_recursive_grep() -> None:
    assert grep_search_segments(r"grep -rn 'daemon\|watch' tests/") == [
        r"grep -rn 'daemon\|watch' tests/"
    ]


def test_detects_after_and_operator() -> None:
    assert grep_search_segments("cd x && grep -rn foo .") == ["grep -rn foo ."]


def test_pipe_filtering_allowed() -> None:
    assert grep_search_segments("pytest -q | grep FAILED") == []


def test_stdin_grep_first_segment() -> None:
    assert grep_search_segments("grep -n foo < file") == ["grep -n foo < file"]


def test_quoted_grep_not_detected() -> None:
    assert grep_search_segments('echo "grep foo"') == []


def test_git_grep_allowed() -> None:
    assert grep_search_segments("git grep foo") == []


def test_env_prefix_detected() -> None:
    assert grep_search_segments("FOO=1 grep -rn x .") == ["FOO=1 grep -rn x ."]


def test_bare_background_ampersand_ineligible() -> None:
    assert grep_search_segments("sleep 1 & grep x") == []


def test_redirect_ampersand_not_background() -> None:
    assert grep_search_segments("cmd 2>&1 | grep x") == []


def test_rg_detected_by_default() -> None:
    assert grep_search_segments("rg foo src/") == ["rg foo src/"]


def test_rg_allowed_when_warn_on_rg_off() -> None:
    assert grep_search_segments("rg foo src/", include_rg=False) == []


def test_subshell_grep_allowed() -> None:
    assert grep_search_segments("X=$(grep -rn a .)") == []


def test_unterminated_quote_ineligible() -> None:
    assert grep_search_segments("grep -rn 'a") == []


def test_list_commands_joined() -> None:
    text = SubagentGrepNudge._commands_text({"commands": ["cd x", "grep -rn y ."]})
    assert grep_search_segments(text) == ["grep -rn y ."]


# ── nudge semantics ────────────────────────────────────────────────────────


def test_grep_result_gets_suffix(sid: str) -> None:
    calls: list[Any] = []
    original = _message("raw output")
    nudge = SubagentGrepNudge()

    out = nudge.wrap_tool_call(_request("terminal", session_id=sid), _handler(original, calls))

    assert len(calls) == 1, "the terminal call must run exactly once"
    assert isinstance(out, ToolMessage) and isinstance(out.content, str)
    assert out.content.startswith("raw output")
    assert _SUFFIX in out.content
    assert out.content.index(_SUFFIX) > len("raw output")
    assert (out.tool_call_id, out.name, out.status) == (
        original.tool_call_id,
        original.name,
        original.status,
    )
    assert original.content == "raw output", "the handler's message stays untouched"


def test_never_blocks(sid: str) -> None:
    original = _message("search still works")
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(original)
    )

    assert isinstance(out, ToolMessage) and isinstance(out.content, str)
    assert out.status == "success"
    assert out.content.startswith("search still works")
    assert _SUFFIX in out.content


def test_non_search_terminal_untouched(sid: str) -> None:
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", commands="pytest -q", session_id=sid),
        _handler(_message("tests passed")),
    )

    assert isinstance(out, ToolMessage)
    assert out.content == "tests passed"
    assert _SUFFIX not in out.content


def test_pipe_filter_untouched(sid: str) -> None:
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", commands="pytest -q | grep FAILED", session_id=sid),
        _handler(_message("1 failed")),
    )

    assert isinstance(out, ToolMessage)
    assert out.content == "1 failed"
    assert _SUFFIX not in out.content


def test_role_without_code_intel_silent(sid: str) -> None:
    out = SubagentGrepNudge(code_intel_available=False).wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message())
    )

    assert isinstance(out, ToolMessage)
    assert out.content == "raw output"
    assert _SUFFIX not in out.content


def test_disabled_silent(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(SUBAGENT_GREP_NUDGE, "enabled", False)
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message())
    )

    assert isinstance(out, ToolMessage)
    assert out.content == "raw output"


def test_probe_unavailable_silent(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nudge_core, "code_intel_ready", lambda: False)
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message())
    )

    assert isinstance(out, ToolMessage)
    assert out.content == "raw output"


def test_runtime_unavailable_marker_mutes(sid: str) -> None:
    nudge = SubagentGrepNudge()
    probe = _message('{"available": false, "reason": "not_installed"}', name="explore")
    nudge.wrap_tool_call(
        _request("explore", args={"query": "foo"}, session_id=sid),
        _handler(probe),
    )

    out = nudge.wrap_tool_call(_request("terminal", session_id=sid), _handler(_message()))

    assert isinstance(out, ToolMessage)
    assert out.content == "raw output"
    assert nudge._ready is False
    states = state_register_mem.get_all_states(sid)
    assert not any("nudge" in key.lower() for key in states), states


def test_new_instance_reprobes(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nudge_core, "code_intel_ready", lambda: False)
    old = SubagentGrepNudge()
    old_out = old.wrap_tool_call(_request("terminal", session_id=sid), _handler(_message()))
    assert isinstance(old_out, ToolMessage) and _SUFFIX not in old_out.content

    monkeypatch.setattr(nudge_core, "code_intel_ready", lambda: True)
    fresh = SubagentGrepNudge()
    fresh_out = fresh.wrap_tool_call(_request("terminal", session_id=sid), _handler(_message()))

    assert isinstance(fresh_out, ToolMessage)
    assert _SUFFIX in fresh_out.content


def test_rg_missing_drops_search_files_line(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: None)
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message())
    )

    assert isinstance(out, ToolMessage)
    assert _SUFFIX in out.content
    assert "search_files" not in out.content


def test_commands_list_form_suffixed(sid: str) -> None:
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", commands=["cd x", "grep -rn y ."], session_id=sid),
        _handler(_message()),
    )

    assert isinstance(out, ToolMessage)
    assert _SUFFIX in out.content


def test_non_string_content_untouched(sid: str) -> None:
    original = _message([{"type": "text", "text": "raw output"}])
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(original)
    )

    assert out is original
    assert isinstance(out, ToolMessage)
    assert out.content == [{"type": "text", "text": "raw output"}]


def test_trajectory_event_recorded(sid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, str, dict[str, Any]]] = []

    def spy(session_id: str, kind: str, payload: dict[str, Any]) -> None:
        events.append((session_id, kind, payload))

    monkeypatch.setattr(nudge_core, "record_trajectory_event", spy)
    SubagentGrepNudge().wrap_tool_call(_request("terminal", session_id=sid), _handler(_message()))

    assert len(events) == 1
    assert events[0][0] == sid
    assert events[0][1] == "grep_nudged"
    assert events[0][2]["segments"] == 1
    assert events[0][2]["nudge_index"] == 1
    assert "grep" in events[0][2]["segment"]


def test_suffix_survives_when_result_is_command(sid: str) -> None:
    first = _message("first result")
    second = _message("second result")
    original = Command(update={"messages": [first, "plain text", second]})

    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(original)
    )

    assert isinstance(out, Command) and isinstance(out.update, dict)
    messages = out.update["messages"]
    assert isinstance(messages, list)
    assert isinstance(messages[0], ToolMessage) and _SUFFIX in messages[0].content
    assert messages[1] == "plain text"
    assert isinstance(messages[2], ToolMessage) and _SUFFIX in messages[2].content
    assert first.content == "first result"
    assert second.content == "second result"


# ── chain assembly ─────────────────────────────────────────────────────────


def _child_chain(role: FunctionalRole = FunctionalRole.GENERAL) -> list[Any]:
    return _build_child_middlewares(
        auxiliary_llm=None,
        main_llm_context_window=131_072,
        functional_role=role,
    )


def test_child_chain_includes_nudge_last() -> None:
    names = [type(mw).__name__ for mw in _child_chain()]

    assert names[-1] == "SubagentGrepNudge"
    assert names[-2] == "InvalidToolCallRepairMiddleware"
    assert "ExecutionAdvisorGate" not in names


def test_main_chain_includes_nudge_with_rg_only_hint(
    sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The main chain runs the SAME middleware, but only ever suggests terminal `rg`."""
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

    out = nudge.wrap_tool_call(_request("terminal", session_id=sid), _handler(_message()))

    assert isinstance(out, ToolMessage)
    assert _MAIN_SUFFIX in out.content
    assert _SUFFIX not in out.content
    assert "rg -n" in out.content, out.content
    # The main agent has no code-intel tools, and the nudge is terminal-rg-only.
    assert "search_files" not in out.content
    for forbidden in ("explore", "callers", "callees", "ast_grep_search", "lsp_"):
        assert forbidden not in out.content, forbidden


def test_main_mode_is_silent_when_ripgrep_is_missing(
    sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no rg backend there is no command to suggest: no hint."""
    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: None)
    out = SubagentGrepNudge(include_code_intel=False).wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message())
    )

    assert isinstance(out, ToolMessage)
    assert out.content == "raw output"


def test_main_mode_never_hints_an_rg_call(sid: str) -> None:
    """The main hint says "use rg"; an rg call must not receive it."""
    out = SubagentGrepNudge(include_code_intel=False).wrap_tool_call(
        _request("terminal", commands='rg -n "DecodingError" httpx/ | head -20', session_id=sid),
        _handler(_message("hits")),
    )

    assert isinstance(out, ToolMessage)
    assert out.content == "hits"


def test_child_mode_still_hints_an_rg_call(sid: str) -> None:
    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", commands="rg -n foo src/", session_id=sid),
        _handler(_message("hits")),
    )

    assert isinstance(out, ToolMessage)
    assert _SUFFIX in out.content


def test_main_mode_quiets_after_terminal_reports_rg_missing(sid: str) -> None:
    """A container/remote shell without rg must not keep receiving the rg hint."""
    nudge = SubagentGrepNudge(include_code_intel=False)
    missing = _message("/bin/bash: line 8: rg: command not found\n[sherry-eval] exit code: 127")

    out = nudge.wrap_tool_call(
        _request("terminal", commands="rg -n foo src/", session_id=sid),
        _handler(missing),
    )

    assert out is missing
    assert nudge._ready is False

    later = nudge.wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message("grep hits"))
    )
    assert isinstance(later, ToolMessage)
    assert later.content == "grep hits"


def test_child_mode_ignores_terminal_rg_missing(sid: str) -> None:
    """Child hints also name host-side tools, so a shell rg miss must not mute them."""
    nudge = SubagentGrepNudge()
    missing = _message("/bin/bash: line 8: rg: command not found")

    nudge.wrap_tool_call(
        _request("terminal", commands="rg -n foo src/", session_id=sid),
        _handler(missing),
    )

    out = nudge.wrap_tool_call(_request("terminal", session_id=sid), _handler(_message()))

    assert isinstance(out, ToolMessage)
    assert _SUFFIX in out.content


def test_role_flag_passed() -> None:
    researcher = [
        mw for mw in _child_chain(FunctionalRole.RESEARCHER) if isinstance(mw, SubagentGrepNudge)
    ]

    assert len(researcher) == 1 and researcher[0]._role_ok is True
    assert researcher[0]._include_code_intel is True


def test_child_hint_names_terminal_rg_when_resolvable(
    sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    monkeypatch.setattr(rg_resolver, "resolve_rg", lambda: "/opt/bin/rg")
    monkeypatch.setattr(shutil, "which", lambda name: None)

    out = SubagentGrepNudge().wrap_tool_call(
        _request("terminal", session_id=sid), _handler(_message())
    )

    assert isinstance(out, ToolMessage)
    assert _SUFFIX in out.content
    assert "/opt/bin/rg -n" in out.content
    assert "search_files" in out.content
