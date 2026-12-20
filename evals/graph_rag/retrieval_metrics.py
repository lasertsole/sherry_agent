"""Retriever-only, deterministic IR metrics for the graph-RAG pipeline.

Unlike ``suite.py``, this harness never generates an answer: it calls
``aquery(..., only_need_context=True)`` and grades the retrieved context against
the gold passages in :mod:`evals.graph_rag.corpus`. All scoring is pure and
offline, so the metric functions are unit-testable without a model or API key.

Usage:
    uv run --no-sync python evals/graph_rag/retrieval_metrics.py \
        --top-ks 1,3,5,10 --mode mix --work-dir /tmp/graphrag_ir
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import importlib
import json
import math
import sys
import time
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "skills" / "builtin" / "core" / "multimodal_rag" / "scripts"
for _path in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from evals.graph_rag.corpus import CORPUS, QA_PAIRS  # noqa: E402

METRIC_NAMES = ("recall", "precision", "hit_rate", "ndcg")
_CONTEXT_SIGNATURE_CHARS = 48


def recall_at_k(retrieved: Sequence[str], gold: Collection[str], k: int) -> float:
    """Fraction of gold passages found in the top-k retrieved passages."""
    gold_set = set(gold)
    if not gold_set or k <= 0:
        return 0.0
    return len(set(retrieved[:k]) & gold_set) / len(gold_set)


def precision_at_k(retrieved: Sequence[str], gold: Collection[str], k: int) -> float:
    """Fraction of top-k passages that are gold passages."""
    if k <= 0:
        return 0.0
    return len(set(retrieved[:k]) & set(gold)) / k


def hit_rate_at_k(retrieved: Sequence[str], gold: Collection[str], k: int) -> float:
    """Return 1.0 when at least one gold passage appears in the top-k."""
    return float(bool(set(retrieved[:k]) & set(gold))) if k > 0 else 0.0


def mrr(retrieved: Sequence[str], gold: Collection[str]) -> float:
    """Reciprocal rank of the first gold passage, or 0.0 when none is found."""
    gold_set = set(gold)
    for rank, passage in enumerate(retrieved, start=1):
        if passage in gold_set:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved: Sequence[str], gold: Collection[str], k: int) -> float:
    """Binary-relevance NDCG@k with a log2(rank + 1) discount."""
    gold_set = set(gold)
    if not gold_set or k <= 0:
        return 0.0
    dcg = sum(
        1.0 / math.log2(rank + 1)
        for rank, passage in enumerate(retrieved[:k], start=1)
        if passage in gold_set
    )
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, min(len(gold_set), k) + 1))
    return dcg / ideal if ideal else 0.0


def percentile(values: Sequence[float], fraction: float) -> float:
    """Linear-interpolated percentile of ``values`` for ``fraction`` in [0, 1]."""
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * min(1.0, max(0.0, fraction))
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def latency_stats(latencies_ms: Sequence[float]) -> dict[str, float]:
    """Return p50/p95 summary for a list of per-query latencies."""
    return {
        "p50": percentile(latencies_ms, 0.5),
        "p95": percentile(latencies_ms, 0.95),
    }


def _normalize_context(context: str) -> str:
    """Collapse whitespace so chunk boundaries cannot hide a passage signature."""
    return " ".join((context or "").split())


def split_context_passages(context: str, corpus: Mapping[str, str]) -> list[str]:
    """Return corpus filenames detected in ``context``, ordered by first hit.

    A document matches when the first ``_CONTEXT_SIGNATURE_CHARS`` normalized
    characters of its text appear in the normalized context. This keeps the
    harness deterministic while tolerating chunk/paragraph boundaries.
    """
    normalized = _normalize_context(context)
    lowered = normalized.lower()
    hits: list[tuple[int, str]] = []
    for name, text in corpus.items():
        signature = _normalize_context(text)[:_CONTEXT_SIGNATURE_CHARS].lower()
        if signature and signature in lowered:
            hits.append((lowered.index(signature), name))
    return [name for _, name in sorted(hits)]


def _metric_row(retrieved: Sequence[str], gold: Collection[str], k: int) -> dict[str, float]:
    """Compute every metric for one (retrieved, gold, k) triple."""
    return {
        "recall": recall_at_k(retrieved, gold, k),
        "precision": precision_at_k(retrieved, gold, k),
        "hit_rate": hit_rate_at_k(retrieved, gold, k),
        "ndcg": ndcg_at_k(retrieved, gold, k),
    }


def aggregate_queries(queries: list[dict], top_ks: Sequence[int]) -> dict[str, float]:
    """Average per-query metrics into top-level recall@k/precision@k/etc."""
    aggregate: dict[str, float] = {}
    for k in top_ks:
        for metric in METRIC_NAMES:
            values = [query["metrics"][str(k)][metric] for query in queries]
            aggregate[f"{metric}@{k}"] = sum(values) / len(values) if values else 0.0
    values = [query["mrr"] for query in queries]
    aggregate["mrr"] = sum(values) / len(values) if values else 0.0
    return aggregate


def aggregate_by_category(queries: list[dict], top_ks: Sequence[int]) -> dict[str, dict]:
    """Group per-query metrics by QA category with counts and means."""
    grouped: dict[str, list[dict]] = {}
    for query in queries:
        grouped.setdefault(query["category"], []).append(query)
    summary: dict[str, dict] = {}
    for category, rows in sorted(grouped.items()):
        summary[category] = {"count": len(rows)}
        for k in top_ks:
            for metric in METRIC_NAMES:
                values = [row["metrics"][str(k)][metric] for row in rows]
                summary[category][f"{metric}@{k}"] = sum(values) / len(values)
    return summary


def _extract_tokens(result: Any) -> int:
    """Read a token count from an aquery result when the provider exposes one."""
    usage = getattr(result, "usage", None)
    if isinstance(usage, Mapping):
        for key in ("total_tokens", "totalTokens", "completion_tokens"):
            value = usage.get(key)
            if isinstance(value, int | float):
                return int(value)
    return 0


def _pipeline():
    """Resolve the dynamically-imported pipeline helpers for the harness."""
    base = importlib.import_module("graph_rag.base")
    core = importlib.import_module("graph_rag.core")
    rag_index = importlib.import_module("rag_index")
    graph_rag = importlib.import_module("graph_rag")
    vendored = importlib.import_module("graph_rag.vendored_lightrag")
    return {
        "base": base,
        "core": core,
        "rag_index": rag_index,
        "get_rag_anything": getattr(graph_rag, "get_rag_anything"),
        "QueryParam": getattr(vendored, "QueryParam"),
    }


async def _index(work_dir: Path, pipeline: dict) -> float:
    """Write the fixture corpus and index it once; return elapsed seconds."""
    marker = work_dir / ".indexed"
    if marker.exists():
        return 0.0
    eval_src = work_dir / "src"
    for module in (pipeline["core"], pipeline["base"], pipeline["rag_index"]):
        setattr(module, "SRC_DIR", eval_src)
    corpus_dir = work_dir / "corpus"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    for name, text in CORPUS.items():
        (corpus_dir / name).write_text(text, encoding="utf-8")
    started = time.perf_counter()
    for name in CORPUS:
        await pipeline["rag_index"].file_index(
            str(corpus_dir / name), "evals", parser="fallback_txt"
        )
    elapsed = time.perf_counter() - started
    marker.write_text("ok", encoding="utf-8")
    return elapsed


async def collect(work_dir: Path, mode: str, top_ks: Sequence[int]) -> dict:
    """Index once, run retriever-only queries across k values, and score them."""
    pipeline = _pipeline()
    index_s = await _index(work_dir, pipeline)
    rag = await pipeline["get_rag_anything"](parser="fallback_txt")
    query_param_cls = pipeline["QueryParam"]

    queries: list[dict] = []
    latencies: list[float] = []
    tokens = 0
    for item in QA_PAIRS:
        per_k: dict[str, dict] = {}
        latency_by_k: dict[str, float] = {}
        for k in top_ks:
            started = time.perf_counter()
            raw = await rag.lightrag.aquery(
                item.question,
                param=query_param_cls(only_need_context=True, mode=mode, top_k=k),
            )
            latency_ms = (time.perf_counter() - started) * 1000
            latencies.append(latency_ms)
            latency_by_k[str(k)] = latency_ms
            tokens += _extract_tokens(raw)
            retrieved = split_context_passages(str(raw or ""), CORPUS)
            per_k[str(k)] = {
                **_metric_row(retrieved, item.gold_passages, k),
                "retrieved": retrieved,
            }
        queries.append(
            {
                "question": item.question,
                "category": item.category,
                "hops": item.hops,
                "gold_passages": list(item.gold_passages),
                "gold_entities": list(item.gold_entities),
                "metrics": per_k,
                "latency_ms": latency_by_k,
                "mrr": mrr(per_k[str(top_ks[-1])]["retrieved"], item.gold_passages),
            }
        )

    timing = latency_stats(latencies)
    return {
        "mode": mode,
        "top_ks": list(top_ks),
        "index_s": index_s,
        "latency_p50_ms": timing["p50"],
        "latency_p95_ms": timing["p95"],
        "tokens_per_query": tokens / len(queries) if queries else 0,
        "aggregate": aggregate_queries(queries, top_ks),
        "by_category": aggregate_by_category(queries, top_ks),
        "queries": queries,
    }


def _parse_top_ks(value: str) -> list[int]:
    """Parse a comma-separated top-k list, dropping non-positive values."""
    return sorted(
        {int(part.strip()) for part in value.split(",") if part.strip() and int(part) > 0}
    )


def _write_report(report: dict, results_dir: Path, run_id: str) -> Path:
    """Persist the JSON report and the recall-curve CSV; return the JSON path."""
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / "retrieval_metrics.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    top_ks = report["top_ks"]
    with (results_dir / "recall_curve.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["k", *METRIC_NAMES])
        writer.writeheader()
        for k in top_ks:
            writer.writerow(
                {
                    "k": k,
                    **{metric: report["aggregate"][f"{metric}@{k}"] for metric in METRIC_NAMES},
                }
            )
    return path


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict:
    """CLI entry point: run the retriever-only harness and write metrics."""
    parser = argparse.ArgumentParser(description="Retriever-only graph-RAG IR metrics")
    parser.add_argument("--top-ks", default="1,3,5,10", help="comma-separated k values")
    parser.add_argument("--mode", default="mix", help="single retrieval mode to evaluate")
    parser.add_argument("--work-dir", default=None, help="reusable index directory")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    top_ks = _parse_top_ks(args.top_ks) or [1, 3, 5, 10]
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    work_dir = (
        Path(args.work_dir)
        if args.work_dir
        else REPO_ROOT / "evals" / "results" / "graph_rag" / f"ir_{run_id}"
    )
    work_dir.mkdir(parents=True, exist_ok=True)

    report = asyncio.run(collect(work_dir, args.mode, top_ks))
    report["run_id"] = run_id
    out_dir = (
        Path(results_dir) if results_dir else REPO_ROOT / "evals" / "results" / "graph_rag" / run_id
    )
    path = _write_report(report, out_dir, run_id)
    print(f"[retrieval] mode={args.mode} top_ks={top_ks}")  # noqa: T201
    print(json.dumps(report["aggregate"], indent=2))  # noqa: T201
    print(f"[retrieval] report: {path}")  # noqa: T201
    return report


if __name__ == "__main__":
    main()
