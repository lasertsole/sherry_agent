"""Per-task diagnostics block: turns, tools, search, gates, experience."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from evals.deepswe import diagnostics
from evals.shared.event_ledger import EventLedger
from evals.shared.tool_ledger import ToolCallLedger

pytestmark = [pytest.mark.unit]


def _call(ts: float, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ts": ts, "tool_name": name, "args": args or {}}


@pytest.fixture()
def ledgers() -> tuple[ToolCallLedger, EventLedger]:
    return ToolCallLedger(), EventLedger()


def test_analyze_builds_all_sections(monkeypatch, ledgers) -> None:
    tools, events = ledgers
    tools.record("main", "terminal", {"commands": ["rg -n x ."]}, {}, False, 1.0)
    tools.record("main", "terminal", {"commands": ["grep -rn y ."]}, {}, False, 1.0)
    tools.record("main", "terminal", {"commands": ["pytest -q 2>&1 | grep FAILED"]}, {}, False, 1.0)
    tools.record("main", "read_file", {"file_path": "a.py"}, {}, False, 1.0)
    tools.record("main", "write_file", {"file_path": "a.py"}, {}, False, 1.0)
    tools.record("child", "search_files", {"pattern": "x"}, {}, False, 1.0)
    tools.record_model("main")
    tools.record_model("main")
    tools.record_model("child")
    events.record(
        "main", "gate", {"gate": "unresolved_steps", "passed": False, "reason": "blocked"}
    )
    events.record("main", "gate", {"gate": "taskflow_finish", "passed": True, "reason": "finished"})
    events.record("child", "gate", {"gate": "skill_review_judge", "passed": True, "quality": 8})
    events.record("main", "experience", {"system": "ptc", "action": "compile", "ok": True})
    events.record(
        "main",
        "experience",
        {"system": "ldw", "action": "replay", "ok": False, "reason": "below_min_replays"},
    )
    events.record(
        "main",
        "interception",
        {"kind": "grep_blocked", "matched_pattern": "grep_detect", "command_snippet": "grep x"},
    )

    child = SimpleNamespace(
        child_session_key="child",
        completion=SimpleNamespace(judge_verdict="done", judge_feedback="looks good"),
    )
    monkeypatch.setattr(diagnostics, "current_tools", lambda: tools)
    monkeypatch.setattr(diagnostics, "current_events", lambda: events)
    monkeypatch.setattr(diagnostics, "_descendant_records", lambda _sid: [child])

    block = diagnostics.analyze(
        "main",
        cache_health={"available": True, "min_rate": 0.99},
        exploration_result={
            "main": {"calls": 5, "exploration": 3},
            "subagents": [{"session_id": "child", "calls": 1}],
            "aggregate": {"calls": 6, "exploration": 4},
        },
        extraction={"outcome": "produced", "produced": True, "produced_paths": ["x/SKILL.md"]},
        orchestration_gate={"todo": 1, "plan_calls": 1, "blocked": 1},
        continuations=2,
        skills_before=["a"],
        skills_after=["a", "x"],
    )

    assert block["turns"]["main_model_calls"] == 2
    assert block["turns"]["subagent_model_calls"] == 1
    assert block["turns"]["total_model_calls"] == 3
    assert block["turns"]["continuations"] == 2
    assert block["search"] == {
        "rg_segments": 1,
        "grep_segments": 1,
        "pipe_grep_segments": 1,
        "search_files_calls": 1,
        "grep_blocks": 1,
        "rg_share": 0.5,
    }
    assert block["gates"]["orchestration"]["blocked"] == 1
    assert block["gates"]["by_gate"]["unresolved_steps"]["failed"] == 1
    assert block["gates"]["by_gate"]["taskflow_finish"]["passed"] == 1
    assert block["gates"]["completion_judge"]["by_verdict"] == {"done": 1}
    assert block["experience"]["skills"]["loaded"] == []
    assert block["experience"]["skills"]["produced"] == ["x/SKILL.md"]
    assert block["experience"]["ptc"]["ok"] == 1
    assert block["experience"]["ldw"]["failed"] == 1
    assert any("ptc: disabled" in item for item in block["limits"])
    assert diagnostics.summary_line(block).startswith("diag: turns=3")


def test_analyze_is_honest_when_nothing_is_observed(monkeypatch) -> None:
    monkeypatch.setattr(diagnostics, "current_tools", lambda: None)
    monkeypatch.setattr(diagnostics, "current_events", lambda: None)
    monkeypatch.setattr(diagnostics, "_descendant_records", lambda _sid: [])

    block = diagnostics.analyze(
        "main",
        cache_health={"available": False, "reason": "no db"},
        exploration_result=None,
        extraction=None,
        orchestration_gate=None,
    )

    assert block["available"] is False
    assert block["turns"]["total_model_calls"] is None
    assert block["gates"]["completion_judge"]["judged"] == 0
    assert block["limits"]


def test_summary_rolls_up_counts() -> None:
    rows = [
        {
            "diagnostics": {
                "available": True,
                "turns": {"main_tool_calls": 4, "subagent_tool_calls": 2},
                "search": {"rg_segments": 3, "grep_segments": 1},
                "gates": {"by_gate": {"unresolved_steps": {"failed": 2}}},
                "limits": ["ptc: disabled"],
            }
        },
        {
            "diagnostics": {
                "available": True,
                "turns": {"main_tool_calls": 1, "subagent_tool_calls": 0},
                "search": {"rg_segments": 0, "grep_segments": 2},
                "gates": {"by_gate": {"unresolved_steps": {"failed": 1}}},
                "limits": [],
            }
        },
    ]

    summary = diagnostics.summary(rows)

    assert summary["total_tool_calls"] == 7
    assert summary["rg_segments"] == 3
    assert summary["grep_segments"] == 3
    assert summary["gate_failures"] == {"unresolved_steps": 3}
    assert summary["tasks_with_limits"] == 1


def test_blocked_terminal_calls_do_not_count_as_grep_segments(monkeypatch, ledgers) -> None:
    tools, events = ledgers
    tools.record("main", "terminal", {"commands": ["grep -rn x ."]}, {}, True, 1.0)
    tools.record("main", "terminal", {"commands": ["pytest -q | grep FAILED"]}, {}, True, 1.0)
    tools.record("main", "terminal", {"commands": ["rg -n x ."]}, {}, False, 1.0)
    events.record(
        "main",
        "interception",
        {"kind": "grep_blocked", "matched_pattern": "grep_detect", "command_snippet": "grep x"},
    )
    monkeypatch.setattr(diagnostics, "current_tools", lambda: tools)
    monkeypatch.setattr(diagnostics, "current_events", lambda: events)
    monkeypatch.setattr(diagnostics, "_descendant_records", lambda _sid: [])

    block = diagnostics.analyze(
        "main",
        cache_health={"available": True},
        exploration_result=None,
        extraction=None,
        orchestration_gate=None,
    )

    assert block["search"]["rg_segments"] == 1
    assert block["search"]["grep_segments"] == 0
    assert block["search"]["pipe_grep_segments"] == 0
    assert block["search"]["grep_blocks"] == 1
    assert block["search"]["rg_share"] == 1.0


def test_analyze_reports_join_handoff_and_child_metrics(monkeypatch, ledgers) -> None:
    tools, events = ledgers
    events.record(
        "main",
        "join_handoff",
        {
            "flow_id": "flow-1",
            "step_id": "join",
            "deps_count": 2,
            "auto_join": True,
            "handoff_applied": True,
            "upstream_chars": 240,
            "upstream_tokens": 80,
            "deps_with_results": 2,
            "deps_missing_results": 0,
            "task_chars": 400,
            "task_tokens": 120,
        },
    )
    events.record(
        "child-join",
        "first_model_usage",
        {
            "input_tokens": 1000,
            "output_tokens": 20,
            "cache_read_tokens": 600,
            "cache_write_tokens": 100,
            "cache_miss_tokens": 300,
        },
    )
    tools.record("child-join", "read_file", {"file_path": "a.py"}, {}, False, 1.0)
    monkeypatch.setattr(diagnostics, "current_tools", lambda: tools)
    monkeypatch.setattr(diagnostics, "current_events", lambda: events)
    monkeypatch.setattr(diagnostics, "_descendant_records", lambda _sid: [])
    monkeypatch.setattr(
        diagnostics,
        "_join_child_session_key",
        lambda flow_id, step_id: "child-join" if (flow_id, step_id) == ("flow-1", "join") else "",
    )

    block = diagnostics.analyze(
        "main",
        cache_health={"available": True},
        exploration_result={
            "main": {"calls": 1, "exploration": 0},
            "subagents": [
                {
                    "session_id": "child-join",
                    "calls": 5,
                    "first_edit": {"exploration_before": 3, "calls_before": 4},
                }
            ],
            "aggregate": {"calls": 6, "exploration": 3},
        },
        extraction=None,
        orchestration_gate=None,
    )

    join = block["join_handoff"]
    assert join["events"] == 1
    assert join["join_steps"] == 1
    assert join["handoff_applied"] == 1
    assert join["upstream_results_received"] == 1
    assert join["upstream_chars_total"] == 240
    assert join["upstream_tokens_total"] == 80
    record = join["records"][0]
    assert record["child_session_key"] == "child-join"
    assert record["pre_edit_exploration_calls"] == 3
    assert record["pre_edit_calls"] == 4
    assert record["first_turn_input_tokens"] == 1000
    assert record["first_turn_cache_read_tokens"] == 600
    assert record["first_turn_cache_miss_tokens"] == 300


def test_analyze_join_handoff_is_empty_without_join_events(monkeypatch, ledgers) -> None:
    tools, events = ledgers
    monkeypatch.setattr(diagnostics, "current_tools", lambda: tools)
    monkeypatch.setattr(diagnostics, "current_events", lambda: events)
    monkeypatch.setattr(diagnostics, "_descendant_records", lambda _sid: [])

    block = diagnostics.analyze(
        "main",
        cache_health={"available": True},
        exploration_result=None,
        extraction=None,
        orchestration_gate=None,
    )

    assert block["join_handoff"]["events"] == 0
    assert block["join_handoff"]["records"] == []
