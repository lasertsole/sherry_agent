"""Unit tests for the graph-RAG eval baseline ratchet gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks.check_rag_eval_baseline import (
    compare,
    extract_metrics,
    load_latest_run,
    main,
)

pytestmark = [pytest.mark.unit]

METRICS = {"recall@5": 0.9, "context_recall": 0.8, "faithfulness": 0.95}


def _write_run(
    results_dir: Path, metrics: dict[str, float], run_id: str = "20260101_000000"
) -> None:
    run_dir = results_dir / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "retrieval_metrics.json").write_text(
        json.dumps({"aggregate": {"recall@5": metrics["recall@5"]}}), encoding="utf-8"
    )
    (run_dir / "eval_report.json").write_text(
        json.dumps(
            {
                "aggregate": {
                    "context_recall": metrics["context_recall"],
                    "faithfulness": metrics["faithfulness"],
                }
            }
        ),
        encoding="utf-8",
    )


def _write_baseline(path: Path, metrics: dict[str, float]) -> None:
    path.write_text(json.dumps({"schema": 1, "metrics": metrics}), encoding="utf-8")


def test_extract_metrics_reads_both_reports() -> None:
    current = extract_metrics(
        {"aggregate": {"recall@5": 0.9}},
        {"aggregate": {"context_recall": 0.8, "faithfulness": 0.95}},
    )
    assert current == METRICS


def test_compare_flags_only_regressions() -> None:
    assert compare(METRICS, METRICS) == []
    findings = compare({**METRICS, "recall@5": 0.8}, METRICS)
    assert len(findings) == 1
    assert "recall@5" in findings[0]


def test_no_regression_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    results = tmp_path / "results"
    baseline = tmp_path / "baseline.json"
    _write_run(results, METRICS)
    _write_baseline(baseline, METRICS)
    assert main([], results_dir=results, baseline_path=baseline) == 0
    assert "No regressions." in capsys.readouterr().out


def test_regression_flagged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    results = tmp_path / "results"
    baseline = tmp_path / "baseline.json"
    _write_run(results, {"recall@5": 0.7, "context_recall": 0.8, "faithfulness": 0.95})
    _write_baseline(baseline, METRICS)
    assert main([], results_dir=results, baseline_path=baseline) == 0
    assert "recall@5" in capsys.readouterr().out
    assert main(["--strict"], results_dir=results, baseline_path=baseline) == 1


def test_update_rebaselines(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    results = tmp_path / "results"
    baseline = tmp_path / "baseline.json"
    current = {"recall@5": 0.7, "context_recall": 0.6, "faithfulness": 0.9}
    _write_run(results, current)
    _write_baseline(baseline, METRICS)
    assert main(["--update"], results_dir=results, baseline_path=baseline) == 0
    assert json.loads(baseline.read_text(encoding="utf-8"))["metrics"] == current
    assert main(["--strict"], results_dir=results, baseline_path=baseline) == 0
    capsys.readouterr()


def test_no_results_exits_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    results = tmp_path / "empty"
    results.mkdir()
    assert main([], results_dir=results, baseline_path=tmp_path / "baseline.json") == 0
    assert "no results found" in capsys.readouterr().out


def test_missing_or_malformed_baseline_fails_when_results_exist(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A broken baseline must not silently disable the gate (T25)."""
    results = tmp_path / "results"
    baseline = tmp_path / "baseline.json"
    _write_run(results, METRICS)
    assert main(["--strict"], results_dir=results, baseline_path=baseline) == 1
    assert "no baseline" in capsys.readouterr().out

    baseline.write_text("{not json", encoding="utf-8")
    assert main(["--strict"], results_dir=results, baseline_path=baseline) == 1
    assert "malformed baseline" in capsys.readouterr().out

    baseline.write_text(json.dumps({"metrics": "not-an-object"}), encoding="utf-8")
    assert main(["--strict"], results_dir=results, baseline_path=baseline) == 1
    assert "is not an object" in capsys.readouterr().out


def test_pairs_artifacts_from_separate_run_dirs(tmp_path: Path) -> None:
    results = tmp_path / "results"
    ir_dir = results / "20260102_000000"
    ir_dir.mkdir(parents=True)
    (ir_dir / "retrieval_metrics.json").write_text(
        json.dumps({"aggregate": {"recall@5": 0.9}}), encoding="utf-8"
    )
    rag_dir = results / "20260101_000000"
    rag_dir.mkdir(parents=True)
    (rag_dir / "eval_report.json").write_text(
        json.dumps({"aggregate": {"context_recall": 0.8, "faithfulness": 0.95}}),
        encoding="utf-8",
    )
    run_id, retrieval, report = load_latest_run(results) or ("", {}, {})
    assert run_id == "20260102_000000"
    assert extract_metrics(retrieval, report) == METRICS


def test_markdown_format(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    results = tmp_path / "results"
    baseline = tmp_path / "baseline.json"
    _write_run(results, METRICS)
    _write_baseline(baseline, METRICS)
    assert main(["--format", "markdown"], results_dir=results, baseline_path=baseline) == 0
    assert "| Metric |" in capsys.readouterr().out
