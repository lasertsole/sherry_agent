"""SaaS-Bench / Workspace-Bench / MiuLifeBench eval entry points.

Three suite functions share one CLI and one deterministic scorer: each task's
verifier outcome is scored into completion_rate, state_consistency_rate,
resume_rate, context_recall@k, version_lineage_accuracy and
chinese_understanding_accuracy. No real agent, container or simulator is
started — these are offline verifier-outcome fixtures, so an external dataset
(or missing dataset file) is the only prerequisite for a non-fixture run.

Usage:
    uv run python evals/evals.py saas_bench
    uv run python evals/evals.py workspace_bench
    uv run python evals/evals.py miulife_bench
    uv run python evals/saas_workspace/suite.py --bench workspace --dataset tasks.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.saas_workspace.fixtures import (  # noqa: E402
    BENCHES,
    BENCH_SUITES,
    BUILTIN_TASKS,
    DATASET_ENV_VAR,
    BenchTask,
    load_dataset,
)
from evals.shared.run_trace import RunTrace, open_trace  # noqa: E402

TOP_KS = (1, 3, 5)
_SUITE_NAMES = {name: bench for bench, name in BENCH_SUITES.items()}
_PUNCTUATION = "，。；、！？：（）()[]【】《》\"'“”‘’,.!?;:"


def _recall_at_k(retrieved: tuple[str, ...], gold: tuple[str, ...], k: int) -> float:
    """Fraction of gold artifacts present in the top-k retrieved artifacts."""
    gold_set = set(gold)
    if not gold_set or k <= 0:
        return 0.0
    return len(set(retrieved[:k]) & gold_set) / len(gold_set)


def _norm_intent(text: str) -> str:
    """Normalize Chinese intent text for exact-match understanding scoring."""
    return "".join(
        char for char in text.casefold() if not char.isspace() and char not in _PUNCTUATION
    )


def run_eval(tasks: tuple[BenchTask, ...], *, trace: RunTrace | None = None) -> dict[str, Any]:
    """Score the six plan metrics over the selected bench's tasks."""
    cases: list[dict[str, Any]] = []
    resume_tasks = [task for task in tasks if task.resume_required]
    lineage_tasks = [task for task in tasks if task.gold_lineage]
    chinese_tasks = [task for task in tasks if task.gold_intent]
    recall_totals = {k: 0.0 for k in TOP_KS}
    completion = consistency = resumed = lineage_hits = chinese_hits = 0

    for task in tasks:
        if trace is not None:
            trace.emit(
                "task_start",
                task_id=task.task_id,
                bench=task.bench,
                description=task.description,
            )
        case: dict[str, Any] = {
            "task_id": task.task_id,
            "bench": task.bench,
            "description": task.description,
            "completed": task.completed,
            "state_consistent": task.state_consistent,
            "resume_required": task.resume_required,
            "resumed": task.resumed,
            "gold_artifacts": list(task.gold_artifacts),
            "retrieved_artifacts": list(task.retrieved_artifacts),
            "gold_lineage": list(task.gold_lineage),
            "predicted_lineage": list(task.predicted_lineage),
            "gold_intent": task.gold_intent,
            "predicted_intent": task.predicted_intent,
        }
        for k in TOP_KS:
            case[f"context_recall@{k}"] = _recall_at_k(
                task.retrieved_artifacts, task.gold_artifacts, k
            )
            recall_totals[k] += case[f"context_recall@{k}"]
        case["lineage_match"] = bool(task.gold_lineage) and (
            tuple(label.casefold() for label in task.gold_lineage)
            == tuple(label.casefold() for label in task.predicted_lineage)
        )
        case["chinese_match"] = bool(task.gold_intent) and (
            _norm_intent(task.gold_intent) == _norm_intent(task.predicted_intent)
        )
        completion += int(task.completed)
        consistency += int(task.state_consistent)
        resumed += int(task.resumed and task.resume_required)
        lineage_hits += int(case["lineage_match"])
        chinese_hits += int(case["chinese_match"])
        cases.append(case)
        if trace is not None:
            trace.emit(
                "task_scored",
                task_id=task.task_id,
                bench=task.bench,
                completed=task.completed,
                state_consistent=task.state_consistent,
                resume_required=task.resume_required,
                resumed=task.resumed,
                lineage_match=case["lineage_match"],
                chinese_match=case["chinese_match"],
                context_recall={str(k): case[f"context_recall@{k}"] for k in TOP_KS},
            )

    count = len(tasks) or 1
    metrics: dict[str, Any] = {
        "completion_rate": completion / count,
        "state_consistency_rate": consistency / count,
        "resume_rate": resumed / len(resume_tasks) if resume_tasks else 0.0,
        "version_lineage_accuracy": (lineage_hits / len(lineage_tasks) if lineage_tasks else 0.0),
        "chinese_understanding_accuracy": (
            chinese_hits / len(chinese_tasks) if chinese_tasks else 0.0
        ),
    }
    metrics.update({f"context_recall@{k}": recall_totals[k] / count for k in TOP_KS})
    return {"metrics": metrics, "cases": cases}


def _parse_cli(args_list: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Parse the flags shared by the unified CLI and the three entry points."""
    parser = argparse.ArgumentParser(description="SaaS / workspace / MiuLife eval suite")
    parser.add_argument("--dataset", default=None, help="optional JSON/JSONL task override")
    parser.add_argument("--bench", choices=BENCHES, default=None, help="benchmark selector")
    return parser.parse_known_args(args_list)


def _write_report(out_dir: Path, report: dict[str, Any]) -> Path:
    """Persist the JSON report and return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "eval_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _run(bench: str, dataset_path: str | None, results_dir: Path | None) -> dict[str, Any]:
    """Resolve the dataset, score one bench and write its report."""
    tasks = tuple(task for task in BUILTIN_TASKS if task.bench == bench)
    dataset_label = "built-in deterministic verifier fixture"
    dataset_path = dataset_path or os.environ.get(DATASET_ENV_VAR, "").strip() or None
    if dataset_path:
        path = Path(dataset_path).expanduser()
        if not path.is_file():
            print(  # noqa: T201
                f"[evals] {BENCH_SUITES[bench]} SKIPPED: dataset {path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        try:
            tasks = tuple(task for task in load_dataset(path) if task.bench == bench)
        except (ValueError, OSError) as exc:
            print(f"[evals] HARNESS FAILURE: {exc}", flush=True)  # noqa: T201
            raise SystemExit(2) from exc
        dataset_label = str(path)

    started = time.monotonic()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    suite_name = BENCH_SUITES[bench]
    out_dir = (
        Path(results_dir)
        if results_dir is not None
        else REPO_ROOT / "evals" / "results" / suite_name / run_id
    )
    trace = open_trace(out_dir, suite_name, run_id)
    trace.emit(
        "run_start",
        bench=bench,
        dataset=dataset_label,
        tasks_total=len(tasks),
        isolation="offline verifier-outcome scoring",
    )
    try:
        result = run_eval(tasks, trace=trace)
        trace.emit(
            "run_end",
            metrics=result["metrics"],
            cases_total=len(result["cases"]),
        )
    finally:
        trace.close()
    aggregate: dict[str, Any] = {
        **result["metrics"],
        "cases_total": len(result["cases"]),
        "duration_s": round(time.monotonic() - started, 2),
    }
    metrics_applicable = {
        "completion_rate": True,
        "state_consistency_rate": True,
        "resume_rate": any(task.resume_required for task in tasks),
        "version_lineage_accuracy": any(task.gold_lineage for task in tasks),
        "chinese_understanding_accuracy": any(task.gold_intent for task in tasks),
        "context_recall@1": True,
        "context_recall@3": True,
        "context_recall@5": True,
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "suite": suite_name,
        "bench": bench,
        "kind": "offline verifier-outcome fixture",
        "dataset": dataset_label,
        "isolation": "offline verifier-outcome scoring: no real agent or container",
        "metrics_applicable": metrics_applicable,
        "trace_file": str(out_dir / "trace.jsonl"),
        "metrics": result["metrics"],
        "cases": result["cases"],
        "aggregate": aggregate,
    }
    report_path = _write_report(out_dir, report)
    print(f"[evals] {suite_name} aggregate: {aggregate}", flush=True)  # noqa: T201
    print(f"[evals] report: {report_path}", flush=True)  # noqa: T201
    print(f"[evals] trace: {out_dir / 'trace.jsonl'}", flush=True)  # noqa: T201
    return report


def _entry(bench: str, argv: list[str] | None, results_dir: Path | None) -> dict[str, Any]:
    """Shared implementation of the three registered suite entry points."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] in _SUITE_NAMES:
        args_list = args_list[1:]
    args, _unknown = _parse_cli(args_list)
    return _run(bench, args.dataset, results_dir)


def saas_bench_suite(
    argv: list[str] | None = None, *, results_dir: Path | None = None
) -> dict[str, Any]:
    """Registered entry point for SaaS-Bench (long-flow cross-app tasks)."""
    return _entry("saas", argv, results_dir)


def workspace_bench_suite(
    argv: list[str] | None = None, *, results_dir: Path | None = None
) -> dict[str, Any]:
    """Registered entry point for Workspace-Bench (messy artifact retrieval)."""
    return _entry("workspace", argv, results_dir)


def miulife_bench_suite(
    argv: list[str] | None = None, *, results_dir: Path | None = None
) -> dict[str, Any]:
    """Registered entry point for MiuLifeBench (domestic apps / Chinese)."""
    return _entry("miulife", argv, results_dir)


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict[str, Any]:
    """Unified CLI: select the bench via ``--bench`` or the suite name in argv."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    named_bench: str | None = None
    if args_list and args_list[0] in _SUITE_NAMES:
        named_bench = _SUITE_NAMES[args_list[0]]
        args_list = args_list[1:]
    args, _unknown = _parse_cli(args_list)
    bench = args.bench or named_bench or "saas"
    if bench not in BENCHES:
        raise SystemExit(f"unknown bench: {bench}; choose from {list(BENCHES)}")
    return _run(bench, args.dataset, results_dir)


if __name__ == "__main__":
    main()
