"""GraphRAG-Bench adapter — deterministic scoring of pre-computed graph traces.

The plan asks for a GraphRAG-Bench adapter alongside the existing RAGAS suite.
This module is the adapter, not a product-query runner: it reads a JSONL dataset
whose records carry both gold graph facts and the *observed* answer/entities/
paths, and computes the metric set with pure functions. No production query,
index, container or model is invoked, so the adapter runs offline and stays
side-by-side with ``evals/graph_rag/suite.py`` rather than replacing it.

Dataset record::

    {"question": "...", "gold_answer": "...",
     "gold_entities": ["A", "B"], "gold_paths": [["A", "B", "C"]],
     "pred_answer": "...", "pred_entities": ["A", "B"],
     "pred_paths": [["A", "B", "C"]], "hops": 2}

A path may also be written as ``"A -> B -> C"``. Missing observed fields score
zero for that case; a missing or unreadable dataset loud-skips (exit 3).

Usage:
    uv run python evals/graph_rag/external_bench.py --dataset /path/to/bench.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.graph_rag.answer_correctness import em, f1  # noqa: E402

SUITE = "graphrag_bench"
DATASET_ENV_VAR = "GRAPHRAG_BENCH_DATASET"
TOP_KS = (1, 3, 5)
_SPLIT_PATH = re.compile(r"\s*(?:->|→|;)\s*")
#: A path may be stored as node labels or an ``A -> B -> C`` string.
PathSpec = str | tuple[str, ...] | list[str]


@dataclass(frozen=True)
class GraphRAGCase:
    """One multi-hop QA record with gold facts and observed predictions."""

    question: str
    gold_answer: str
    gold_entities: tuple[str, ...]
    gold_paths: tuple[PathSpec, ...]
    pred_answer: str
    pred_entities: tuple[str, ...]
    pred_paths: tuple[PathSpec, ...]
    hops: int

    @property
    def multihop(self) -> bool:
        """Whether this case exercises a multi-hop bridge."""
        return self.hops >= 2 or any(len(path) >= 3 for path in _paths_from(self.gold_paths))


def _norm(text: object) -> str:
    """Normalize an entity label for case-insensitive comparison."""
    return re.sub(r"\s+", " ", str(text).strip().lower())


def _entities_from(value: object) -> tuple[str, ...]:
    """Normalize an entity list (strings or ``{"name": ...}`` records)."""
    if not isinstance(value, list | tuple):
        return ()
    entities: list[str] = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("name") or item.get("label") or ""
        normalized = _norm(item)
        if normalized:
            entities.append(normalized)
    return tuple(entities)


def _path_from(value: object) -> tuple[str, ...]:
    """Parse one path from a node list or an ``A -> B -> C`` string."""
    if isinstance(value, str):
        parts = list(_SPLIT_PATH.split(value))
    elif isinstance(value, dict):
        parts = list(value.get("nodes") or value.get("entities") or value.get("path") or [])
    elif isinstance(value, list | tuple):
        parts = list(value)
    else:
        return ()
    return tuple(node for part in parts if (node := _norm(part)))


def _paths_from(value: object) -> tuple[tuple[str, ...], ...]:
    """Normalize a list of predicted or gold paths."""
    if not isinstance(value, list | tuple):
        return ()
    return tuple(path for item in value if (path := _path_from(item)))


def _case_from(record: dict) -> GraphRAGCase:
    """Build a validated case from one dataset record."""
    question = str(record.get("question") or "").strip()
    gold_answer = str(record.get("gold_answer") or "").strip()
    if not question or not gold_answer:
        raise ValueError("GraphRAG-Bench record needs question/gold_answer")
    try:
        hops = int(record.get("hops") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{question}: hops must be an integer") from exc
    return GraphRAGCase(
        question=question,
        gold_answer=gold_answer,
        gold_entities=_entities_from(record.get("gold_entities")),
        gold_paths=_paths_from(record.get("gold_paths")),
        pred_answer=str(record.get("pred_answer") or "").strip(),
        pred_entities=_entities_from(record.get("pred_entities")),
        pred_paths=_paths_from(record.get("pred_paths")),
        hops=hops,
    )


def load_dataset(path: Path) -> tuple[GraphRAGCase, ...]:
    """Parse a JSON array/wrapper or JSONL GraphRAG-Bench dataset file."""
    text = path.read_text(encoding="utf-8-sig")
    try:
        payload: object = json.loads(text)
    except ValueError:
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        if isinstance(payload, dict):
            wrapped = payload.get("tasks") or payload.get("data") or payload.get("examples")
            records = wrapped if isinstance(wrapped, list) else [payload]
        elif isinstance(payload, list):
            records = payload
        else:
            raise ValueError("dataset must be a JSON array/wrapper or JSONL")
    if not isinstance(records, list) or not records:
        raise ValueError("dataset has no GraphRAG-Bench records")
    return tuple(_case_from(dict(record)) for record in records)


def entity_recall_at_k(predicted: tuple[str, ...], gold: tuple[str, ...], k: int) -> float:
    """Fraction of gold entities found in the top-k predicted entities."""
    gold_set = set(gold)
    if not gold_set or k <= 0:
        return 0.0
    return len(set(predicted[:k]) & gold_set) / len(gold_set)


def _is_subsequence(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    """Whether the gold node order appears inside a predicted path."""
    iterator = iter(haystack)
    return all(any(node == target for node in iterator) for target in needle)


def path_hit_at_k(predicted: tuple[PathSpec, ...], gold: tuple[PathSpec, ...], k: int) -> float:
    """Fraction of gold paths matched by a top-k predicted path."""
    gold_paths = _paths_from(gold)
    candidates = _paths_from(predicted)[:k]
    if not gold_paths or k <= 0:
        return 0.0
    hits = sum(
        1
        for target in gold_paths
        if any(_is_subsequence(target, candidate) for candidate in candidates)
    )
    return hits / len(gold_paths)


def score_case(case: GraphRAGCase) -> dict[str, Any]:
    """Compute every adapter metric for one case."""
    scored: dict[str, Any] = {
        "question": case.question,
        "hops": case.hops,
        "multihop": case.multihop,
        "pred_answer": case.pred_answer,
        "gold_answer": case.gold_answer,
        "answer_em": em(case.pred_answer, case.gold_answer),
        "answer_f1": f1(case.pred_answer, case.gold_answer),
    }
    for k in TOP_KS:
        scored[f"entity_recall@{k}"] = entity_recall_at_k(case.pred_entities, case.gold_entities, k)
        scored[f"path_hit@{k}"] = path_hit_at_k(case.pred_paths, case.gold_paths, k)
    return scored


def evaluate(cases: tuple[GraphRAGCase, ...]) -> dict[str, Any]:
    """Aggregate the adapter metrics over all cases (multi-hop bridge accuracy)."""
    rows = [score_case(case) for case in cases]
    count = len(rows) or 1
    metrics: dict[str, Any] = {}
    for k in TOP_KS:
        metrics[f"entity_recall@{k}"] = sum(row[f"entity_recall@{k}"] for row in rows) / count
        metrics[f"path_hit@{k}"] = sum(row[f"path_hit@{k}"] for row in rows) / count
    metrics["answer_em"] = sum(row["answer_em"] for row in rows) / count
    metrics["answer_f1"] = sum(row["answer_f1"] for row in rows) / count
    multihop = [row for row in rows if row["multihop"]]
    metrics["multihop_accuracy"] = (
        sum(1 for row in multihop if row["path_hit@1"] == 1.0) / len(multihop) if multihop else 0.0
    )
    return {"metrics": metrics, "cases": rows}


BUILTIN_CASES: tuple[GraphRAGCase, ...] = (
    GraphRAGCase(
        question="How is Nova Aerospace connected to Fenwick Holdings?",
        gold_answer="Fenwick Holdings owns Titan Alloys",
        gold_entities=("nova aerospace", "kepler-7", "titan alloys", "fenwick holdings"),
        gold_paths=(("nova aerospace", "kepler-7", "titan alloys", "fenwick holdings"),),
        pred_answer="Fenwick Holdings owns Titan Alloys",
        pred_entities=("nova aerospace", "kepler-7", "titan alloys", "fenwick holdings"),
        pred_paths=("Nova Aerospace -> Kepler-7 -> Titan Alloys -> Fenwick Holdings",),
        hops=3,
    ),
    GraphRAGCase(
        question="How is Vela University connected to Nova Aerospace?",
        gold_answer="Vela University licensed a process to Fenwick Holdings",
        gold_entities=("vela university", "fenwick holdings", "nova aerospace"),
        gold_paths=(("vela university", "fenwick holdings", "nova aerospace"),),
        pred_answer="Vela University works with Nova Aerospace",
        pred_entities=("vela university", "nova aerospace"),
        pred_paths=("Nova Aerospace -> Vela University",),
        hops=2,
    ),
    GraphRAGCase(
        question="Who owns Titan Alloys?",
        gold_answer="Fenwick Holdings owns Titan Alloys",
        gold_entities=("titan alloys", "fenwick holdings"),
        gold_paths=(("titan alloys", "fenwick holdings"),),
        pred_answer="Fenwick Holdings owns Titan Alloys",
        pred_entities=("fenwick holdings", "titan alloys"),
        pred_paths=("Fenwick Holdings -> Titan Alloys",),
        hops=0,
    ),
)


def write_report(out_dir: Path, report: dict[str, Any]) -> Path:
    """Persist the JSON report and return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "eval_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict[str, Any]:
    """CLI entry: score a GraphRAG-Bench dataset and print the aggregate."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == SUITE:
        args_list = args_list[1:]
    parser = argparse.ArgumentParser(description=SUITE)
    parser.add_argument("--dataset", default=None, help="optional JSON/JSONL dataset override")
    args, _unknown = parser.parse_known_args(args_list)

    cases = BUILTIN_CASES
    dataset_label = "built-in graph fixture"
    dataset_path = args.dataset or os.environ.get(DATASET_ENV_VAR, "").strip() or None
    if dataset_path:
        path = Path(dataset_path).expanduser()
        if not path.is_file():
            print(  # noqa: T201
                f"[evals] {SUITE} SKIPPED: dataset {path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        try:
            cases = load_dataset(path)
        except (ValueError, OSError) as exc:
            print(f"[evals] HARNESS FAILURE: {exc}", flush=True)  # noqa: T201
            raise SystemExit(2) from exc
        dataset_label = str(path)

    started = time.monotonic()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(results_dir)
        if results_dir is not None
        else REPO_ROOT / "evals" / "results" / SUITE / run_id
    )
    result = evaluate(cases)
    aggregate: dict[str, Any] = {
        **result["metrics"],
        "cases_total": len(result["cases"]),
        "duration_s": round(time.monotonic() - started, 2),
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "suite": SUITE,
        "dataset": dataset_label,
        "adapter": "offline scorer (no production query)",
        "metrics": result["metrics"],
        "cases": result["cases"],
        "aggregate": aggregate,
    }
    report_path = write_report(out_dir, report)
    print(f"[evals] {SUITE} aggregate: {aggregate}", flush=True)  # noqa: T201
    print(f"[evals] report: {report_path}", flush=True)  # noqa: T201
    return report


if __name__ == "__main__":
    main()
