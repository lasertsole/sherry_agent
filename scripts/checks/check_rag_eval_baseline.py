"""Advisory-first ratchet gate for the graph-RAG eval metrics.

The gate reads the most recent ``evals/results/graph_rag/<run_id>/`` directory
that contains both ``retrieval_metrics.json`` and ``eval_report.json``. It
compares ``recall@5``, ``context_recall`` and ``faithfulness`` against the
checked-in baseline. By default it is advisory (always exits 0); ``--strict``
turns any regression into exit code 1. ``--update`` rewrites the baseline from
the latest run and must be used only in a reviewed commit.

Usage:
    python scripts/checks/check_rag_eval_baseline.py
    python scripts/checks/check_rag_eval_baseline.py --strict --format markdown
    python scripts/checks/check_rag_eval_baseline.py --update
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from scripts.checks import ratchet_common as rc  # noqa: E402

DEFAULT_RESULTS_DIR = REPO_ROOT / "evals" / "results" / "graph_rag"
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "rag_eval_baseline.json"
TRACKED_METRICS = ("recall@5", "context_recall", "faithfulness")


def _latest_file(results_dir: Path, filename: str) -> Path | None:
    """Find the newest ``<run_id>/<filename>`` under ``results_dir``."""
    if not results_dir.is_dir():
        return None
    matches = sorted(
        (path for path in results_dir.glob(f"*/{filename}") if path.is_file()),
        key=lambda path: path.parent.name,
        reverse=True,
    )
    return matches[0] if matches else None


def load_latest_run(results_dir: Path) -> tuple[str, dict, dict] | None:
    """Return (run_id, retrieval metrics, eval report) for the newest artifacts.

    Prefers a single run directory holding both files; the two CLIs stamp their
    own run ids, so a run may only carry one artifact. In that case the newest
    copy of each file is paired and the newer run id is reported.
    """
    retrieval_path = _latest_file(results_dir, "retrieval_metrics.json")
    report_path = _latest_file(results_dir, "eval_report.json")
    if retrieval_path is None and report_path is None:
        return None
    try:
        retrieval = (
            json.loads(retrieval_path.read_text(encoding="utf-8"))
            if retrieval_path is not None
            else {}
        )
        report = (
            json.loads(report_path.read_text(encoding="utf-8")) if report_path is not None else {}
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    run_id = max(path.parent.name for path in (retrieval_path, report_path) if path is not None)
    return run_id, retrieval, report


def extract_metrics(retrieval: dict, report: dict) -> dict[str, float]:
    """Pull the tracked metrics out of the two report payloads."""
    retrieval_aggregate = retrieval.get("aggregate") or {}
    report_aggregate = report.get("aggregate") or {}
    current: dict[str, float] = {}
    for metric in TRACKED_METRICS:
        source = retrieval_aggregate if metric == "recall@5" else report_aggregate
        value = source.get(metric)
        current[metric] = float(value) if isinstance(value, int | float) else 0.0
    return current


def compare(current: dict[str, float], baseline: dict[str, float]) -> list[str]:
    """Return human-readable regressions: tracked metrics may not go down."""
    failures: list[str] = []
    for metric in TRACKED_METRICS:
        now = float(current.get(metric) or 0.0)
        before = float(baseline.get(metric) or 0.0)
        if now < before:
            failures.append(f"{metric}: {before:.4f} -> {now:.4f} (-{before - now:.4f})")
    return failures


def render(
    findings: list[str],
    current: dict[str, float],
    baseline: dict[str, float],
    fmt: str,
    run_id: str,
) -> str:
    """Render the gate result as plain text or markdown."""
    if fmt == "markdown":
        lines = [
            "## RAG eval baseline",
            "",
            f"Run: `{run_id}`",
            "",
            "| Metric | Current | Baseline | Status |",
            "| --- | ---: | ---: | --- |",
        ]
        for metric in TRACKED_METRICS:
            now = current.get(metric, 0.0)
            before = baseline.get(metric, 0.0)
            status = "FAIL" if any(metric in line for line in findings) else "OK"
            lines.append(f"| {metric} | {now:.4f} | {before:.4f} | {status} |")
        if findings:
            lines.extend(["", "Regressions:", *[f"- {line}" for line in findings]])
        else:
            lines.extend(["", "No regressions."])
        return "\n".join(lines)

    lines = [f"RAG eval baseline ({run_id}):"]
    for metric in TRACKED_METRICS:
        lines.append(
            f"  {metric}: {current.get(metric, 0.0):.4f} (baseline {baseline.get(metric, 0.0):.4f})"
        )
    if findings:
        lines.append("Regressions:")
        lines.extend(f"  {line}" for line in findings)
    else:
        lines.append("No regressions.")
    return "\n".join(lines)


def main(
    argv: list[str] | None = None,
    *,
    results_dir: Path | None = None,
    baseline_path: Path | None = None,
) -> int:
    """Run the advisory/strict/baseline-update lifecycle; return an exit code."""
    parser = argparse.ArgumentParser(description="Graph-RAG eval baseline ratchet")
    parser.add_argument("--strict", action="store_true", help="exit 1 on any regression")
    parser.add_argument(
        "--update", action="store_true", help="rewrite the baseline from the latest run"
    )
    parser.add_argument("--format", choices=("text", "markdown"), default="text")
    parser.add_argument("--results-dir", default=None, help="override the results directory")
    parser.add_argument("--baseline", default=None, help="override the baseline path")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    results = Path(args.results_dir or results_dir or DEFAULT_RESULTS_DIR)
    baseline = Path(args.baseline or baseline_path or DEFAULT_BASELINE)
    latest = load_latest_run(results)
    if latest is None:
        print(f"RAG eval baseline: no results found in {results} (advisory, exit 0)")  # noqa: T201
        return 0

    run_id, retrieval, report = latest
    current = extract_metrics(retrieval, report)

    if args.update:
        previous = rc.load_any_baseline(baseline)
        baseline.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema": 1, "metrics": current}
        baseline.write_text(
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(  # noqa: T201
            f"RAG eval baseline: updated from {run_id}: {rc.diff_summary(previous, payload)}"
        )
        print(  # noqa: T201
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0

    if not baseline.is_file():
        print(
            f"RAG eval baseline FAILED — no baseline at {baseline}; "
            "initialise it deliberately with --update in a reviewed commit",  # noqa: T201
        )
        return 1

    try:
        baseline_payload = json.loads(baseline.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(
            f"RAG eval baseline FAILED — malformed baseline at {baseline}: {exc}",  # noqa: T201
        )
        return 1

    saved: Any = baseline_payload.get("metrics") or baseline_payload
    if not isinstance(saved, dict):
        print(
            f"RAG eval baseline FAILED — malformed baseline at {baseline}: "
            "'metrics' is not an object",  # noqa: T201
        )
        return 1
    findings = compare(current, saved)
    print(render(findings, current, saved, args.format, run_id))  # noqa: T201
    if args.strict and findings:
        print("RAG eval baseline: strict mode — regression detected")  # noqa: T201
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
