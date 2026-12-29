"""Compression serialization filters cross-mode tool noise by run_mode."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent.middlewares.summarization.summary_generation import (
    _filter_summary_messages,
    _serialize_for_summary,
)
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit]


def _role_switch(mode: str) -> HumanMessage:
    return HumanMessage(
        content=f"[Mode: {mode.upper()}]",
        metadata={
            "origin": "internal",
            "internal": True,
            "provenance": "role_switch",
            "run_mode": mode,
        },
    )


def _task(content: str) -> HumanMessage:
    return HumanMessage(content=content, metadata={"origin": "user", "subagent_task": True})


def _messages():
    return [
        _role_switch("executor"),
        _task("first task"),
        AIMessage(
            content="writing file",
            tool_calls=[{"name": "write_file", "args": {"file_path": "src/x.py"}, "id": "c1"}],
        ),
        ToolMessage(content="EXECUTOR-SECRET-RESULT", tool_call_id="c1", status="success"),
        _role_switch("explore"),
        _task("research task"),
        AIMessage(
            content="reading file",
            tool_calls=[{"name": "read_file", "args": {"file_path": "src/y.py"}, "id": "c2"}],
        ),
        ToolMessage(content="EXPLORE-VISIBLE-RESULT", tool_call_id="c2", status="success"),
    ]


def test_other_mode_tool_noise_is_collapsed_and_results_skipped():
    text = _serialize_for_summary(_messages(), current_mode="explore")

    assert "EXECUTOR mode executed: write_file — details omitted" in text
    assert "EXECUTOR-SECRET-RESULT" not in text
    assert "file_path" not in text or "src/x.py" not in text
    assert "[Mode:" not in text
    assert "[User]: first task" in text
    assert "[User]: research task" in text
    assert "reading file" in text
    assert "read_file" in text and "src/y.py" in text
    assert "EXPLORE-VISIBLE-RESULT" in text


def test_executor_mode_keeps_its_own_tools_and_collapses_explore():
    text = _serialize_for_summary(_messages(), current_mode="executor")

    assert "src/x.py" in text
    assert "EXECUTOR-SECRET-RESULT" in text
    assert "EXPLORE mode executed: read_file — details omitted" in text
    assert "EXPLORE-VISIBLE-RESULT" not in text


def test_filter_drops_role_switch_messages():
    role_switch = _role_switch("executor")
    task = _task("first task")
    assert _filter_summary_messages([role_switch, task]) == [task]


def test_current_mode_is_read_from_state_register_when_not_passed():
    sid = "compress-child-mode"
    state_register_mem.clear_session(sid)
    try:
        state_register_mem.set_state(sid, StateKey.FUNCTIONAL_ROLE, "explore")
        text = _serialize_for_summary(_messages(), session_id=sid)
        assert "EXECUTOR mode executed: write_file — details omitted" in text
        assert "EXECUTOR-SECRET-RESULT" not in text
    finally:
        state_register_mem.clear_session(sid)
