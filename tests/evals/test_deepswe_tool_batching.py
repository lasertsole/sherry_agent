"""Unit tests for DeepSWE tool-batching and multi-file-patch metrics."""

from __future__ import annotations

from typing import Any

import pytest

from evals.deepswe import tool_batching
from evals.shared.tool_ledger import ToolCallLedger

pytestmark = [pytest.mark.unit]


def _batch(size: int, names: list[str] | None = None) -> dict[str, Any]:
    return {"batch_size": size, "tool_names": names or []}


def _call(tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"tool_name": tool_name, "args": args or {}}


def test_batch_analysis_reports_size_distribution_and_multi_tool_rate() -> None:
    analysis = tool_batching._batch_analysis(
        [_batch(1), _batch(3, ["a", "b", "c"]), _batch(3), _batch(0)]
    )

    assert analysis["batches"] == 3
    assert analysis["tool_calls"] == 7
    assert analysis["by_size"] == {"1": 1, "3": 2}
    assert analysis["multi_tool_batches"] == 2
    assert analysis["multi_tool_batch_rate"] == pytest.approx(0.6667)
    assert analysis["mean_batch_size"] == pytest.approx(2.3333)
    assert analysis["max_batch_size"] == 3


def test_batch_analysis_without_batches_is_empty_not_zero_division() -> None:
    analysis = tool_batching._batch_analysis([])

    assert analysis["batches"] == 0
    assert analysis["tool_calls"] == 0
    assert analysis["by_size"] == {}
    assert analysis["multi_tool_batch_rate"] is None
    assert analysis["mean_batch_size"] is None
    assert analysis["max_batch_size"] == 0


_MULTI_FILE_PATCH = (
    "*** Begin Patch\n"
    "*** Update File: a.py\n@@\n-a\n+b\n"
    "*** Update File: b.py\n@@\n-c\n+d\n"
    "*** End Patch"
)


def test_patch_analysis_counts_only_actual_multi_file_patch_calls() -> None:
    calls = [
        _call("patch_file", {"file_path": "a.py"}),
        _call(
            "patch_file",
            {"patch": "*** Begin Patch\n*** Update File: a.py\n@@\n-a\n+b\n*** End Patch"},
        ),
        _call("patch_file", {"patch": _MULTI_FILE_PATCH}),
        _call("patch_file", {"patch": ""}),
        _call("read_file", {"file_path": "a.py"}),
    ]

    analysis = tool_batching._patch_analysis(calls)

    assert analysis["patch_file_calls"] == 4
    assert analysis["patch_mode_calls"] == 2
    assert analysis["multi_file_patch_calls"] == 1
    assert analysis["single_file_patch_calls"] == 3
    assert analysis["str_replace_calls"] == 2
    assert analysis["multi_file_patch_rate"] == pytest.approx(0.25)
    assert analysis["multi_file_patch_mode_rate"] == pytest.approx(0.5)


def test_patch_analysis_without_patch_calls_is_empty() -> None:
    analysis = tool_batching._patch_analysis([_call("read_file")])

    assert analysis["patch_file_calls"] == 0
    assert analysis["multi_file_patch_calls"] == 0
    assert analysis["multi_file_patch_rate"] is None


def test_analyze_calls_combines_both_metrics() -> None:
    result = tool_batching.analyze_calls(
        [_batch(2, ["read_file", "patch_file"])],
        [_call("patch_file", {"patch": _MULTI_FILE_PATCH})],
    )

    assert result["batching"]["tool_calls"] == 2
    assert result["batching"]["multi_tool_batches"] == 1
    assert result["multi_file_patch"]["multi_file_patch_calls"] == 1


def test_analyze_task_merges_main_and_descendants(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = ToolCallLedger()
    ledger.record_batch("main", ["read_file", "patch_file"], 2)
    ledger.record_batch("child", ["terminal"], 1)
    ledger.record("main", "patch_file", {"file_path": "a.py"}, {}, False, 1.0)
    ledger.record("child", "patch_file", {"patch": _MULTI_FILE_PATCH}, {}, False, 1.0)
    monkeypatch.setattr(tool_batching, "_descendant_session_ids", lambda _sid: ["child"])

    result = tool_batching.analyze_task("main", ledger)

    assert result["available"] is True
    assert result["source"] == "tool_node_ledger"
    assert result["main"]["batches"] == 1
    assert result["subagents"] == 1
    assert result["batching"]["batches"] == 2
    assert result["batching"]["tool_calls"] == 3
    assert result["batching"]["multi_tool_batches"] == 1
    assert result["multi_file_patch"]["patch_file_calls"] == 2
    assert result["multi_file_patch"]["patch_mode_calls"] == 1
    assert result["multi_file_patch"]["multi_file_patch_calls"] == 1


def test_ledger_keeps_patch_paths_when_the_patch_body_is_clipped() -> None:
    ledger = ToolCallLedger()
    long_body = "x" * 900
    patch = (
        "*** Begin Patch\n"
        "*** Update File: first.py\n@@\n-" + long_body + "\n+changed\n"
        "*** Update File: second.py\n@@\n-old\n+new\n"
        "*** End Patch"
    )

    ledger.record("main", "patch_file", {"patch": patch}, {}, False, 1.0)
    recorded = ledger.snapshot("main")[0]["args"]

    assert len(recorded["patch"]) == 500
    assert recorded["patch_file_paths"] == ["first.py", "second.py"]
    result = tool_batching.analyze_task("main", ledger)
    assert result["multi_file_patch"]["multi_file_patch_calls"] == 1


def test_analyze_task_is_unavailable_without_a_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_batching, "current", lambda: None)

    result = tool_batching.analyze_task("main")

    assert result["available"] is False
    assert "no tool-call ledger" in result["reason"]
    assert result["batching"] is None
    assert result["multi_file_patch"] is None


def test_analyze_task_is_unavailable_without_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tool_batching, "_descendant_session_ids", lambda _sid: [])

    result = tool_batching.analyze_task("main", ToolCallLedger())

    assert result["available"] is False
    assert "no tool batches or calls" in result["reason"]


def test_summary_ignores_unavailable_tasks_and_rolls_up_counts() -> None:
    results = [
        {
            "tool_batching": {
                "available": True,
                "batching": {
                    "batches": 3,
                    "tool_calls": 8,
                    "multi_tool_batches": 2,
                },
                "multi_file_patch": {"patch_file_calls": 4, "multi_file_patch_calls": 1},
            }
        },
        {
            "tool_batching": {
                "available": True,
                "batching": {
                    "batches": 1,
                    "tool_calls": 1,
                    "multi_tool_batches": 0,
                },
                "multi_file_patch": {"patch_file_calls": 2, "multi_file_patch_calls": 0},
            }
        },
        {"tool_batching": {"available": False, "reason": "not run"}},
    ]

    summary = tool_batching.summary(results)

    assert summary["tasks"] == 3
    assert summary["available_tasks"] == 2
    assert summary["total_batches"] == 4
    assert summary["total_batched_tool_calls"] == 9
    assert summary["multi_tool_batches"] == 2
    assert summary["multi_tool_batch_rate"] == pytest.approx(0.5)
    assert summary["patch_file_calls"] == 6
    assert summary["multi_file_patch_calls"] == 1
    assert "wrap_model_call" in summary["policy"]


def test_summary_line_reports_available_and_unavailable_states() -> None:
    line = tool_batching.summary_line(
        {
            "available": True,
            "batching": {
                "batches": 3,
                "max_batch_size": 4,
                "multi_tool_batch_rate": 0.5,
            },
            "multi_file_patch": {"multi_file_patch_calls": 2},
        }
    )

    assert "batches=3" in line
    assert "max=4" in line
    assert "multi_rate=0.500" in line
    assert "multi_file_patch=2/" in line

    missing = tool_batching.summary_line({"available": False, "reason": "not run"})
    assert "unavailable (not run)" in missing


def test_multi_file_opportunity_counts_batches_with_distinct_single_file_patches() -> None:
    batches = [
        {
            "batch_size": 2,
            "tool_names": ["patch_file", "patch_file"],
            "calls": [
                {"name": "patch_file", "args": {"file_path": "a.go"}},
                {"name": "patch_file", "args": {"file_path": "b.go"}},
            ],
        },
        {
            "batch_size": 2,
            "tool_names": ["patch_file", "patch_file"],
            "calls": [
                {"name": "patch_file", "args": {"file_path": "a.go"}},
                {"name": "patch_file", "args": {"file_path": "a.go"}},
            ],
        },
        {
            "batch_size": 2,
            "tool_names": ["patch_file", "patch_file"],
            "calls": [
                {"name": "patch_file", "args": {"file_path": "a.go"}},
                {"name": "patch_file", "args": {"patch": "*** Begin Patch\n*** End Patch"}},
            ],
        },
    ]

    result = tool_batching.analyze_calls(batches, [])

    assert result["multi_file_patch"]["multi_file_opportunity_batches"] == 1


def test_record_batch_stores_compact_calls() -> None:
    ledger = ToolCallLedger()
    ledger.record_batch(
        "main",
        ["patch_file", "patch_file"],
        2,
        [
            {"name": "patch_file", "args": {"file_path": "a.go", "old_string": "x" * 900}},
            {"name": "patch_file", "args": {"file_path": "b.go"}},
        ],
    )

    calls = ledger.batch_snapshot("main")[0]["calls"]
    assert [call["name"] for call in calls] == ["patch_file", "patch_file"]
    assert len(calls[0]["args"]["old_string"]) == 500


def test_parallel_analysis_measures_real_overlap_from_completion_timestamps() -> None:
    calls = [
        {"ts": 100.0, "duration_ms": 1000.0},
        {"ts": 100.5, "duration_ms": 1000.0},
    ]

    result = tool_batching._parallel_analysis(calls)

    assert result["calls"] == 2
    assert result["parallel_calls"] == 2
    assert result["parallel_call_rate"] == 1.0
    assert result["max_concurrency"] == 2
    assert result["parallel_clusters"] == 1
    assert result["busy_time_ms"] == 2000.0
    assert result["makespan_ms"] == 1500.0
    assert result["concurrency_factor"] == pytest.approx(1.3333)
    assert result["overlap_saved_ms"] == 500.0


def test_parallel_analysis_treats_touching_intervals_as_serial() -> None:
    calls = [
        {"ts": 100.0, "duration_ms": 1000.0},
        {"ts": 101.0, "duration_ms": 1000.0},
    ]

    result = tool_batching._parallel_analysis(calls)

    assert result["parallel_calls"] == 0
    assert result["max_concurrency"] == 1
    assert result["parallel_clusters"] == 0


def test_analyze_task_reports_parallel_execution_for_main_and_subagents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = ToolCallLedger()
    times = iter([100.0, 100.5, 103.0])
    monkeypatch.setattr("evals.shared.tool_ledger.time.time", lambda: next(times))
    ledger.record("main", "terminal", {}, {}, False, 1000.0)
    ledger.record("main", "read_file", {}, {}, False, 1000.0)
    ledger.record("child", "terminal", {}, {}, False, 200.0)
    monkeypatch.setattr(tool_batching, "_descendant_session_ids", lambda _sid: ["child"])

    result = tool_batching.analyze_task("main", ledger)

    assert result["parallel_execution"]["calls"] == 3
    assert result["parallel_execution"]["parallel_calls"] == 2
    assert result["parallel_execution"]["max_concurrency"] == 2
    assert result["parallel_execution"]["main"]["parallel_calls"] == 2
    assert result["parallel_execution"]["subagents"]["calls"] == 1
