"""DeepSWE code-intel metrics must match the gaia report shape.

The plan wires per-task ``code_intel_usage`` and a top-level
``code_intel_summary`` into the deepswe report. These tests pin the data
shape and the publish line so a future refactor cannot silently drop it.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from evals import external_bench
from evals.deepswe import suite
from evals.shared import score_reporter
from evals.shared.code_intel_tracker import analyze_code_intel

pytestmark = [pytest.mark.unit]


def _result(task_id: str, tool_names: dict[str, int]) -> dict[str, Any]:
    return {
        "id": task_id,
        "tool_names": tool_names,
        "code_intel_usage": analyze_code_intel(task_id, tool_names, []),
    }


def test_deepswe_report_carries_code_intel_summary() -> None:
    """The report dict built by deepswe has the same summary block as gaia."""
    results = [
        _result("t1", {"explore": 3, "lsp_goto_definition": 2, "search_files": 5}),
        _result("t2", {"explore": 1, "read_file": 4}),
    ]

    summary = score_reporter.code_intel_summary(results)

    assert summary["total_code_intel_calls"] == 6
    assert summary["tasks_with_code_intel_calls"] == 2
    assert summary["by_tool"] == {"explore": 4, "lsp_goto_definition": 2}
    assert summary["degraded_rate"] == 0.0


def test_per_task_usage_ignores_non_code_intel_names() -> None:
    usage = analyze_code_intel("t1", {"explore": 2, "unrelated": 99, "search_files": 3}, [])

    assert usage["tool_calls"] == {"explore": 2}
    assert usage["total_code_intel_calls"] == 2
    assert usage["code_intel_available"] is True
    assert usage["lsp_vs_grep_ratio"] == pytest.approx(0.4)


def test_publish_prints_code_intel_summary(
    capsys: pytest.CaptureFixture[str], tmp_path: Any
) -> None:
    """publish() surfaces the summary line without changing its exit code."""
    report: dict[str, Any] = {
        "run_id": "run-1",
        "suite": "deepswe",
        "model": {},
        "aggregate": {"resolve_rate": 0.5, "resolved": 1, "tasks_total": 2},
        "tasks": [{"id": "t1"}, {"id": "t2"}],
        "code_intel_summary": {
            "total_code_intel_calls": 6,
            "tasks_with_code_intel_calls": 2,
            "by_tool": {"explore": 4},
            "degraded_rate": 0.0,
        },
    }

    code = external_bench.publish(
        report, tmp_path, tmp_path / "baseline.json", update_baseline=False
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "[evals] code-intel: total=6" in out
    assert "by_tool=" in out and "explore" in out
    assert json.dumps(report["code_intel_summary"]["by_tool"]) in out


def test_deepswe_suite_wires_both_code_intel_fields() -> None:
    """Guard the source: both the per-task and top-level hooks stay wired."""
    from pathlib import Path

    source = Path(suite.__file__).read_text(encoding="utf-8")
    assert 'result["code_intel_usage"] = analyze_code_intel(' in source
    assert '"code_intel_summary": score_reporter.code_intel_summary(results)' in source
