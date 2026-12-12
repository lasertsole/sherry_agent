"""Interception + guardrail event tracing for the evals runtime_trace block."""

from __future__ import annotations

from typing import Any

import pytest

import agent.tools.terminal.core as terminal_core
from langchain_core.tools import ToolException

pytestmark = [pytest.mark.unit]


class _FakeRegister:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], Any] = {}

    def get_state(self, session_id: str, key: str, default: Any = None) -> Any:
        return self.data.get((session_id, key), default)

    def set_state(self, session_id: str, key: str, value: Any) -> bool:
        self.data[(session_id, key)] = value
        return True


@pytest.fixture()
def trace_spy(monkeypatch: pytest.MonkeyPatch):
    """Capture trajectory events + a fake state_register for the counters."""
    events: list[tuple[str, str, dict]] = []
    mem = _FakeRegister()

    def _record(session_id: str, kind: str, payload: dict) -> None:
        events.append((session_id, kind, payload))

    monkeypatch.setattr("agent.trajectory_events.record_trajectory_event", _record)
    monkeypatch.setattr("runtime.state_register_mem", mem)
    return events, mem


@pytest.mark.parametrize(
    ("kind", "command", "expected_pattern"),
    [
        ("dangerous_command", "rm -rf /", "rm_recursive"),
        ("dangerous_command", "mkfs.ext4 /dev/sda", "mkfs"),
        ("hitl_danger", "git reset --hard HEAD", "git_reset_hard"),
        ("hitl_danger", "git checkout -- .", "git_checkout_dot"),
        ("sensitive_file", "cat ~/.ssh/id_rsa", "ssh_dir"),
        ("sensitive_file", "cat /etc/passwd", "etc_passwd"),
        ("grep_blocked", "grep foo", "unknown"),
    ],
)
def test_interception_records_trajectory_and_counter(
    trace_spy, kind: str, command: str, expected_pattern: str
):
    events, mem = trace_spy
    terminal_core._record_interception("sess-1", kind, command)

    assert len(events) == 1
    sid, recorded_kind, payload = events[0]
    assert sid == "sess-1" and recorded_kind == "interception"
    assert payload["kind"] == kind
    assert payload["matched_pattern"] == expected_pattern
    assert payload["command_snippet"] == command[:200]
    assert mem.get_state("sess-1", f"_interception_{kind}_{expected_pattern}") == 1


def test_interception_counter_increments(trace_spy):
    events, mem = trace_spy
    terminal_core._record_interception("sess-1", "dangerous_command", "rm -rf /")
    terminal_core._record_interception("sess-1", "dangerous_command", "rm -rf /tmp/x")
    assert mem.get_state("sess-1", "_interception_dangerous_command_rm_recursive") == 2


def test_check_dangerous_raises_and_traces_with_session(trace_spy):
    events, _mem = trace_spy
    with pytest.raises(ToolException, match="Blocked: unsafe command"):
        terminal_core.SafeShellTool._check_dangerous("rm -rf /", "sess-2")
    assert events[0][0] == "sess-2"
    assert events[0][2]["kind"] == "dangerous_command"


def test_interception_trace_is_fail_open(monkeypatch: pytest.MonkeyPatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("recorder down")

    monkeypatch.setattr("agent.trajectory_events.record_trajectory_event", _boom)
    # Must not raise even though the recorder is broken.
    terminal_core._record_interception("sess-3", "dangerous_command", "rm -rf /")
