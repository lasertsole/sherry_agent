"""Unit tests for the SaaS / workspace / MiuLife eval suites."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.saas_workspace import suite as saas_suite
from evals.saas_workspace.fixtures import (
    BENCH_SUITES,
    BUILTIN_TASKS,
    load_dataset,
)

pytestmark = [pytest.mark.unit]

_METRICS = {
    "completion_rate",
    "state_consistency_rate",
    "resume_rate",
    "version_lineage_accuracy",
    "chinese_understanding_accuracy",
    "context_recall@1",
    "context_recall@3",
    "context_recall@5",
}


def _record() -> dict:
    """One dataset record with a Chinese intent and version lineage."""
    return {
        "task_id": "ds-1",
        "bench": "miulife",
        "description": "dataset task",
        "completed": True,
        "state_consistent": True,
        "resume_required": False,
        "resumed": False,
        "gold_artifacts": ["a.md"],
        "retrieved_artifacts": ["a.md"],
        "gold_lineage": ["v1", "v2"],
        "predicted_lineage": ["v1", "v2"],
        "gold_intent": "同步日历",
        "predicted_intent": "同步日历",
    }


def test_recall_and_chinese_intent_normalization() -> None:
    assert saas_suite._recall_at_k(("b", "a"), ("a",), 1) == 0.0
    assert saas_suite._recall_at_k(("b", "a"), ("a",), 2) == 1.0
    assert saas_suite._norm_intent("同步日历， 并通知！") == saas_suite._norm_intent(
        "同步日历并通知"
    )


def test_load_dataset_validates_bench(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    path.write_text(json.dumps(_record()) + "\n", encoding="utf-8")
    tasks = load_dataset(path)
    assert tasks[0].bench == "miulife"
    assert tasks[0].gold_intent == "同步日历"

    broken = _record()
    broken["bench"] = "unknown"
    path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown bench"):
        load_dataset(path)


def test_run_eval_reports_all_planned_metrics() -> None:
    for bench in BENCH_SUITES:
        tasks = tuple(task for task in BUILTIN_TASKS if task.bench == bench)
        assert len(tasks) >= 8
        result = saas_suite.run_eval(tasks)
        assert set(result["metrics"]) == _METRICS
        assert result["metrics"]["completion_rate"] == pytest.approx(6 / 8)
        assert result["metrics"]["state_consistency_rate"] == pytest.approx(6 / 8)
        assert len(result["cases"]) == len(tasks)

    saas = tuple(task for task in BUILTIN_TASKS if task.bench == "saas")
    assert saas_suite.run_eval(saas)["metrics"]["resume_rate"] == pytest.approx(2 / 3)
    workspace = tuple(task for task in BUILTIN_TASKS if task.bench == "workspace")
    assert saas_suite.run_eval(workspace)["metrics"]["version_lineage_accuracy"] == pytest.approx(
        5 / 7
    )
    miulife = tuple(task for task in BUILTIN_TASKS if task.bench == "miulife")
    assert saas_suite.run_eval(miulife)["metrics"][
        "chinese_understanding_accuracy"
    ] == pytest.approx(6 / 8)


def test_three_entry_points_write_separate_reports(tmp_path: Path) -> None:
    reports = [
        saas_suite.saas_bench_suite(results_dir=tmp_path / "saas"),
        saas_suite.workspace_bench_suite(results_dir=tmp_path / "workspace"),
        saas_suite.miulife_bench_suite(results_dir=tmp_path / "miulife"),
    ]
    for bench, report in zip(BENCH_SUITES, reports):
        suite_name = BENCH_SUITES[bench]
        assert report["suite"] == suite_name
        assert report["bench"] == bench
        payload = json.loads((tmp_path / bench / "eval_report.json").read_text(encoding="utf-8"))
        assert payload["aggregate"]["cases_total"] == 8


def test_unified_cli_bench_selector(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = saas_suite.main(["--bench", "workspace"], results_dir=tmp_path)
    assert report["bench"] == "workspace"
    assert "workspace_bench aggregate" in capsys.readouterr().out

    named = saas_suite.main(["miulife_bench"], results_dir=tmp_path / "named")
    assert named["bench"] == "miulife"


def test_missing_dataset_loudly_skips(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        saas_suite.saas_bench_suite(
            ["--dataset", str(tmp_path / "missing.jsonl")], results_dir=tmp_path
        )
    assert exc.value.code == 3
    assert not (tmp_path / "eval_report.json").exists()


def test_dataset_override(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    path.write_text(json.dumps([_record()]) + "\n", encoding="utf-8")
    report = saas_suite.miulife_bench_suite(["--dataset", str(path)], results_dir=tmp_path / "out")
    assert report["aggregate"]["cases_total"] == 1
    assert report["dataset"] == str(path)


def test_fixture_covers_cross_app_workspace_and_chinese_scenarios() -> None:
    assert {task.bench for task in BUILTIN_TASKS} == set(BENCH_SUITES)
    assert any(task.bench == "saas" and task.state_consistent for task in BUILTIN_TASKS)
    assert any(
        task.bench == "workspace" and task.gold_lineage != task.predicted_lineage
        for task in BUILTIN_TASKS
    )
    assert any(task.bench == "miulife" and task.gold_intent for task in BUILTIN_TASKS)
