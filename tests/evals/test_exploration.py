"""Unit tests for the cross-agent exploration metric."""

from __future__ import annotations

from typing import Any

import pytest

from evals.deepswe import exploration
from evals.shared.tool_ledger import ToolCallLedger

pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("read_file", {"file_path": "a.py"}, "exploration"),
        ("search_files", {"pattern": "x"}, "exploration"),
        ("explore", {"query": "Foo"}, "exploration"),
        ("skill_view", {"name": "x"}, "exploration"),
        ("write_file", {"file_path": "a.py", "text": ""}, "edit"),
        ("patch_file", {"file_path": "a.py"}, "edit"),
        ("todo", {"action": "replace"}, "orchestration"),
        ("taskflow", {"action": "plan"}, "orchestration"),
        ("taskflow_inspect", {"flow_id": "f"}, "orchestration"),
        ("python_repl", {"query": "print(1)"}, "other"),
    ],
)
def test_classify_tool(name: str, args: dict[str, Any], expected: str) -> None:
    assert exploration.classify_tool(name, args) == expected


@pytest.mark.parametrize(
    ("commands", "expected"),
    [
        (["grep -rn foo ."], "exploration"),
        (["sed -n 1,40p a.py"], "exploration"),
        (["git status --short"], "exploration"),
        (["ls && cat a.py"], "exploration"),
        (["pytest -q"], "verification"),
        (["python -m pytest tests -q"], "verification"),
        (["go test ./..."], "verification"),
        (["npm test"], "verification"),
        (["pytest -q 2>&1 | grep FAILED"], "verification"),
        (["sed -i 's/a/b/' a.py"], "edit"),
        (["grep x f && sed -i 's/a/b/' a.py"], "edit"),
        (["echo hi > out.txt"], "edit"),
        (["git commit -am x"], "edit"),
        (["rm -rf build"], "edit"),
        (["cd repo && grep -rn x ."], "exploration"),
        (["pytest -q 2>&1 | grep FAILED", "cat a.py"], "verification"),
    ],
)
def test_classify_commands(commands: list[str], expected: str) -> None:
    assert exploration.classify_commands({"commands": commands}) == expected


def _call(ts: float, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ts": ts, "tool_name": name, "args": args or {}}


def test_analyze_calls_first_edit_and_rates() -> None:
    calls = [
        _call(1, "read_file"),
        _call(2, "search_files"),
        _call(3, "todo"),
        _call(4, "write_file"),
        _call(5, "pytest"),
        _call(6, "terminal", {"commands": ["grep -rn x ."]}),
    ]

    analysis = exploration.analyze_calls(calls)

    assert analysis["calls"] == 6
    assert analysis["exploration"] == 3
    assert analysis["edit"] == 1
    assert analysis["orchestration"] == 1
    assert analysis["exploration_rate"] == pytest.approx(0.5)
    # share excludes orchestration: 3 / 5
    assert analysis["exploration_share"] == pytest.approx(0.6)
    assert analysis["first_edit"] == {
        "tool": "write_file",
        "ts": 4,
        "call_index": 3,
        "calls_before": 3,
        "exploration_before": 2,
    }


def test_analyze_merges_main_and_descendants(monkeypatch) -> None:
    ledger = ToolCallLedger()
    ledger.record("main", "read_file", {}, {}, False, 1.0)
    ledger.record("child", "terminal", {"commands": ["rg -n x ."]}, {}, False, 1.0)
    ledger.record("child", "write_file", {}, {}, False, 1.0)
    monkeypatch.setattr(
        exploration,
        "_descendants",
        lambda _sid: [
            {"session_id": "child", "depth": 1, "functional_role": "executor", "task_name": "t"}
        ],
    )

    result = exploration.analyze("main", ledger)

    assert result["available"] is True
    assert result["source"] == "tool_node_ledger"
    assert result["main"]["calls"] == 1
    assert result["subagents"][0]["calls"] == 2
    assert result["subagent_calls"] == 2
    assert result["aggregate"]["calls"] == 3
    assert result["aggregate"]["exploration"] == 2
    assert result["aggregate"]["edit"] == 1


def test_analyze_is_unavailable_without_calls(monkeypatch) -> None:
    monkeypatch.setattr(exploration, "_descendants", lambda _sid: [])

    result = exploration.analyze("main", ToolCallLedger())

    assert result["available"] is False
    assert "no observed" in result["reason"]


@pytest.mark.asyncio
async def test_analyze_task_falls_back_to_the_main_trajectory(monkeypatch) -> None:
    async def fake_calls(_sid: str) -> list[dict[str, Any]]:
        return [_call(1, "read_file"), _call(2, "write_file")]

    monkeypatch.setattr(exploration, "_trajectory_calls", fake_calls)
    monkeypatch.setattr("evals.shared.tool_ledger.current", lambda: None)

    result = await exploration.analyze_task("main")

    assert result["available"] is True
    assert result["source"] == "trajectory_main_only"
    assert result["partial"] is True
    assert result["subagents"] == []
    assert result["aggregate"]["exploration_rate"] == pytest.approx(0.5)


def test_summary_rolls_up_rates() -> None:
    rows = [
        {
            "available": True,
            "aggregate": {
                "calls": 10,
                "exploration": 4,
                "exploration_rate": 0.4,
                "first_edit": {"tool": "write_file"},
            },
            "subagent_calls": 3,
        },
        {
            "available": True,
            "aggregate": {"calls": 6, "exploration": 2, "exploration_rate": 0.33},
            "subagent_calls": 0,
        },
    ]

    summary = exploration.summary([{"exploration": rows[0]}, {"exploration": rows[1]}])

    assert summary["tasks"] == 2
    assert summary["total_calls"] == 16
    assert summary["total_exploration_calls"] == 6
    assert summary["total_subagent_calls"] == 3
    assert summary["tasks_with_first_edit"] == 1
    assert summary["mean_exploration_rate"] == pytest.approx(0.365)
