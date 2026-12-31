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
import asyncio
import json
import os
import sys
import time
import uuid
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
from evals.shared.run_trace import (  # noqa: E402
    RunTrace,
    emit_tool_calls,
    emit_tool_results,
    open_trace,
)

_REAL_REEXEC_MARKER = "SHERRY_EVAL_SAAS_REAL_CHILD"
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
    parser.add_argument(
        "--real",
        action="store_true",
        help="run the real-agent office task mode (separate report, never mixed with fixtures)",
    )
    parser.add_argument(
        "--real-task",
        action="append",
        default=[],
        help="built-in real office task id (repeatable; default: all)",
    )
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


def _real_instruction(task: Any) -> str:
    """Task prompt plus the repository skill-script location for the real agent."""
    office_dir = REPO_ROOT / "skills" / "builtin" / "office"
    return (
        f"{task.instruction}\n\n"
        f"Built-in office document skill scripts are available under {office_dir}/"
        " (docx, xlsx, pptx, pdf); verify the saved artifact before reporting completion."
    )


async def _run_real_task(
    task: Any,
    *,
    eval_workspace: Path,
    trace: RunTrace | None,
) -> dict[str, Any]:
    """Drive the real agent for one office task and verify its artifacts."""
    from agent.state_port import read_messages
    from evals.coding_capability import suite as harness
    from evals.saas_workspace.real_tasks import verify_task_artifacts
    from evals.shared import score_reporter
    from runtime.session.project_dir import write_project_dir

    started = time.monotonic()
    session_id = f"evals-saas-real-{task.task_id}-{uuid.uuid4().hex[:6]}"
    workspace = eval_workspace / session_id
    workspace.mkdir(parents=True, exist_ok=True)
    write_project_dir(session_id, workspace)
    from evals.shared.eval_session import set_session_yolo

    set_session_yolo(session_id)
    if trace is not None:
        trace.emit(
            "task_start",
            task_id=task.task_id,
            bench=task.bench,
            session_id=session_id,
            timeout_s=task.timeout_s,
        )
    timing: dict[str, Any] = {"duration_s": 0.0}
    try:
        drive = await asyncio.wait_for(
            harness._drive(session_id, _real_instruction(task)),
            timeout=float(task.timeout_s),
        )
        verification = verify_task_artifacts(task, workspace)
        if trace is not None:
            emit_tool_calls(trace, session_id)
        messages = await read_messages(session_id)
        tool_results = (
            emit_tool_results(trace, session_id, messages)
            if trace is not None
            else {"total": 0, "errors": 0, "blocked": 0}
        )
        tokens: dict[str, Any] = {**await harness._session_tokens(session_id)}
        cost = score_reporter.estimate_cost_usd(tokens)
        if cost is not None:
            tokens["cost_usd"] = cost
            tokens["cost_basis"] = "list_price_estimate"
        row: dict[str, Any] = {
            "task_id": task.task_id,
            "bench": task.bench,
            "instruction": task.instruction,
            "session_id": session_id,
            "workspace": str(workspace),
            "passed": bool(verification["passed"]),
            "artifacts": verification["artifacts"],
            "tool_calls": int(drive.get("tool_calls") or 0),
            "tool_names": dict(drive.get("tool_names") or {}),
            "tool_errors": int(tool_results["errors"]),
            "tool_blocked": int(tool_results["blocked"]),
            "timeout": bool(drive.get("timeout")),
            "error": str(drive.get("error") or ""),
            "reply": str(drive.get("text") or "")[:2000],
            "tokens": tokens,
            "duration_s": 0.0,
        }
        if trace is not None:
            trace.emit(
                "task_scored",
                task_id=task.task_id,
                session_id=session_id,
                passed=row["passed"],
                artifacts=verification["artifacts"],
                tool_calls=row["tool_calls"],
                tool_errors=row["tool_errors"],
                timeout=row["timeout"],
                error=row["error"][:500],
            )
    except Exception as exc:  # noqa: BLE001 - per-task failure is reported, not fatal
        row = {
            "task_id": task.task_id,
            "bench": task.bench,
            "instruction": task.instruction,
            "session_id": session_id,
            "workspace": str(workspace),
            "passed": False,
            "artifacts": [],
            "tool_calls": 0,
            "tool_names": {},
            "tool_errors": 0,
            "tool_blocked": 0,
            "timeout": isinstance(exc, TimeoutError),
            "error": f"{type(exc).__name__}: {exc}",
            "reply": "",
            "tokens": {},
            "duration_s": 0.0,
        }
    timing["duration_s"] = round(time.monotonic() - started, 1)
    row["duration_s"] = timing["duration_s"]
    return row


def _build_real_report(
    *,
    run_id: str,
    results_dir: Path,
    rows: list[dict[str, Any]],
    dataset_label: str,
    duration_s: float,
    trace_file: Path,
) -> dict[str, Any]:
    """Build the separate real-agent office report (never an offline fixture report)."""
    from evals.shared import score_reporter

    passed = sum(1 for row in rows if row.get("passed"))
    return {
        "run_id": run_id,
        "suite": "saas_workspace_real",
        "bench": "real_office",
        "kind": "real agent execution",
        "dataset": dataset_label,
        "isolation": (
            "real agent in a throwaway workspace with ephemeral eval sandbox; "
            "artifact verification checks saved files, not the agent's claims"
        ),
        "metrics_applicable": {"completion_rate": True},
        "trace_file": str(trace_file),
        "token_summary": score_reporter.token_summary(rows),
        "cases": rows,
        "metrics": {
            "completion_rate": passed / len(rows) if rows else 0.0,
            "cases_total": len(rows),
            "passed_total": passed,
        },
        "aggregate": {
            "cases_total": len(rows),
            "passed_total": passed,
            "completion_rate": passed / len(rows) if rows else 0.0,
            "duration_s": round(duration_s, 2),
        },
    }


def _run_real(
    tasks: tuple[Any, ...],
    *,
    results_dir: Path | None = None,
    dataset_path: str | None = None,
) -> dict[str, Any]:
    """Run real-agent office tasks in an isolated eval sandbox."""
    from evals.coding_capability import suite as harness
    from evals.saas_workspace.real_tasks import BUILTIN_REAL_TASKS, load_real_tasks
    from evals.shared.eval_iteration_budget import pin_eval_budget
    from evals.shared.eval_temperature import pin_eval_temperature

    if dataset_path:
        path = Path(dataset_path).expanduser()
        if not path.is_file():
            print(  # noqa: T201
                f"[evals] saas_workspace_real SKIPPED: dataset {path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        try:
            tasks = load_real_tasks(path)
        except (ValueError, OSError) as exc:
            print(f"[evals] HARNESS FAILURE: {exc}", flush=True)  # noqa: T201
            raise SystemExit(2) from exc
        dataset_label = str(path)
    else:
        tasks = tasks or BUILTIN_REAL_TASKS
        dataset_label = "built-in real office task"

    started = time.monotonic()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(results_dir)
        if results_dir is not None
        else REPO_ROOT / "evals" / "results" / "saas_workspace_real" / run_id
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_workspace = out_dir / "sandbox" / "workspace"
    os.environ["SHERRY_WORKSPACE_DIR"] = str(eval_workspace)
    import config.path  # noqa: F401 - hydrate env before model key check
    import agent.core  # noqa: F401

    pin_eval_budget(0)
    pin_eval_temperature()
    if not os.getenv("MAIN_LLM_API_KEY", "").strip():
        print(
            "[evals] saas_workspace_real SKIPPED: MAIN_LLM_API_KEY is not configured "
            "(a skipped suite is not a pass)",
            flush=True,
        )
        raise SystemExit(3)

    from evals.sandbox import EvalSandbox

    sandbox = EvalSandbox(out_dir)
    sandbox.apply()
    os.environ["SANDBOX_POLICY"] = "auto"
    trace = open_trace(out_dir, "saas_workspace_real", run_id)
    rows: list[dict[str, Any]] = []
    try:
        harness._seed_persona(eval_workspace)
        harness.init_agent()
        trace.emit(
            "run_start",
            bench="real_office",
            dataset=dataset_label,
            tasks_selected=[task.task_id for task in tasks],
            environment={"platform": sys.platform, "kind": "real agent execution"},
        )
        for task in tasks:
            row = asyncio.run(_run_real_task(task, eval_workspace=eval_workspace, trace=trace))
            rows.append(row)
            print(
                f"[evals] {row['task_id']}: passed={row['passed']} "
                f"duration={row['duration_s']}s error={row['error'][:100]!r}",
                flush=True,
            )
    finally:
        trace.emit(
            "run_end",
            passed_total=sum(1 for row in rows if row.get("passed")),
            cases_total=len(rows),
        )
        trace.close()
        sandbox.restore()
        sandbox.close_aiosqlite_connections()
    report = _build_real_report(
        run_id=run_id,
        results_dir=out_dir,
        rows=rows,
        dataset_label=dataset_label,
        duration_s=time.monotonic() - started,
        trace_file=out_dir / "trace.jsonl",
    )
    report_path = _write_report(out_dir, report)
    print(f"[evals] saas_workspace_real aggregate: {report['aggregate']}", flush=True)  # noqa: T201
    print(f"[evals] report: {report_path}", flush=True)  # noqa: T201
    print(f"[evals] trace: {out_dir / 'trace.jsonl'}", flush=True)  # noqa: T201
    return report


def _real_entry(argv: list[str], results_dir: Path | None) -> dict[str, Any]:
    from evals import external_bench
    from evals.saas_workspace.real_tasks import BUILTIN_REAL_TASKS

    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] in _SUITE_NAMES:
        args_list = args_list[1:]
    args, _unknown = _parse_cli(args_list)
    if results_dir is None and os.environ.get(_REAL_REEXEC_MARKER) != "1":
        external_bench.maybe_reexec(_REAL_REEXEC_MARKER, Path(__file__))
    selected = tuple(
        task
        for task in BUILTIN_REAL_TASKS
        if not args.real_task or task.task_id in set(args.real_task)
    )
    unknown = sorted(set(args.real_task) - {task.task_id for task in BUILTIN_REAL_TASKS})
    if unknown:
        raise SystemExit(f"unknown real task id(s): {unknown}")
    return _run_real(selected, results_dir=results_dir, dataset_path=args.dataset)


def _entry(bench: str, argv: list[str] | None, results_dir: Path | None) -> dict[str, Any]:
    """Shared implementation of the three registered suite entry points."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] in _SUITE_NAMES:
        args_list = args_list[1:]
    args, _unknown = _parse_cli(args_list)
    if args.real:
        return _real_entry(args_list, results_dir)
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
    if args.real:
        return _real_entry(args_list, results_dir)
    bench = args.bench or named_bench or "saas"
    if bench not in BENCHES:
        raise SystemExit(f"unknown bench: {bench}; choose from {list(BENCHES)}")
    return _run(bench, args.dataset, results_dir)


if __name__ == "__main__":
    main()
