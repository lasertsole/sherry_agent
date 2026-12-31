"""Unit tests for the shared eval JSONL run tracer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.shared.run_trace import RunTrace, emit_tool_calls, emit_tool_results, open_trace

pytestmark = [pytest.mark.unit]


def test_run_trace_writes_ordered_jsonl(tmp_path: Path) -> None:
    trace = open_trace(tmp_path, "suite-x", "run-1")
    assert trace.path == tmp_path / "trace.jsonl"
    trace.emit("run_start", dataset="builtin", count=2)
    trace.emit("task_start", task_id="t1", nested={"path": Path("/tmp/x")})
    trace.close()
    trace.emit("ignored_after_close", value=1)

    lines = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert [line["event"] for line in lines] == ["run_start", "task_start"]
    assert [line["seq"] for line in lines] == [1, 2]
    assert lines[0]["suite"] == "suite-x"
    assert lines[0]["run_id"] == "run-1"
    assert lines[0]["dataset"] == "builtin"
    assert lines[1]["nested"]["path"] == "/tmp/x"


def test_run_trace_fails_open_when_sink_is_unwritable(tmp_path: Path) -> None:
    blocked = tmp_path / "trace.jsonl"
    blocked.mkdir()
    trace = RunTrace(blocked, "suite", "run")
    trace.emit("run_start")
    trace.close()
    assert blocked.is_dir()


def test_emit_tool_calls_copies_process_ledger(tmp_path: Path) -> None:
    from evals.shared import tool_ledger

    ledger = tool_ledger.ToolCallLedger()
    ledger.record("sess-1", "desktop", {"action": "screenshot"}, {}, False, 12.5)
    ledger.record("sess-1", "terminal", {"commands": "false"}, {}, True, 3.0)
    tool_ledger.install(ledger)
    try:
        trace = open_trace(tmp_path, "s", "r")
        assert emit_tool_calls(trace, "sess-1") == 2
        trace.close()
    finally:
        tool_ledger.uninstall()

    lines = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert [line["event"] for line in lines] == ["tool_call", "tool_call"]
    assert lines[0]["tool_name"] == "desktop"
    assert lines[0]["duration_ms"] == 12.5
    assert lines[1]["error"] is True


def test_emit_tool_results_captures_blocked_and_error_messages(tmp_path: Path) -> None:
    from types import SimpleNamespace

    messages = [
        SimpleNamespace(
            tool_calls=[{"id": "c1", "name": "desktop", "args": {"action": "type"}}],
            content="",
            tool_call_id="",
        ),
        SimpleNamespace(
            content="Error: desktop action='type' was declined by the user",
            tool_call_id="c1",
            status="error",
            name="desktop",
            tool_calls=[],
        ),
        SimpleNamespace(
            tool_calls=[{"id": "c2", "name": "read_file", "args": {"file_path": "a.txt"}}],
            content="",
            tool_call_id="",
        ),
        SimpleNamespace(
            content="ok",
            tool_call_id="c2",
            status="success",
            name="read_file",
            tool_calls=[],
        ),
    ]
    trace = open_trace(tmp_path, "s", "r")
    summary = emit_tool_results(trace, "sess-1", messages)
    trace.close()
    assert summary == {"total": 2, "errors": 1, "blocked": 1}
    lines = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert [line["event"] for line in lines] == ["tool_result", "tool_result"]
    assert lines[0]["tool_name"] == "desktop"
    assert lines[0]["error"] is True and lines[0]["blocked"] is True
    assert "declined" in lines[0]["reason"]
    assert lines[1]["status"] == "success" and lines[1]["reason"] == ""
