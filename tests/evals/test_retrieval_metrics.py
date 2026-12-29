"""Unit tests for the deterministic retrieval metrics."""

from __future__ import annotations

import pytest

from evals.graph_rag.retrieval_metrics import (
    aggregate_queries,
    hit_rate_at_k,
    latency_stats,
    mrr,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    split_context_passages,
)

pytestmark = [pytest.mark.unit]


def test_recall_at_k_perfect() -> None:
    assert recall_at_k(["a", "b"], {"a", "b"}, 2) == 1.0


def test_recall_at_k_partial() -> None:
    assert recall_at_k(["a", "c"], {"a", "b"}, 2) == 0.5
    assert recall_at_k(["a", "b"], {"a", "b"}, 1) == 0.5
    assert recall_at_k(["a"], set(), 1) == 0.0


def test_precision_and_hit_rate() -> None:
    assert precision_at_k(["a", "c"], {"a", "b"}, 2) == 0.5
    assert hit_rate_at_k(["c", "a"], {"a", "b"}, 2) == 1.0
    assert hit_rate_at_k(["c", "d"], {"a", "b"}, 2) == 0.0
    assert hit_rate_at_k(["a"], {"a", "b"}, 0) == 0.0


def test_mrr_order() -> None:
    assert mrr(["a", "b", "c"], {"b"}) == pytest.approx(1 / 2)
    assert mrr(["a", "b", "c"], {"c"}) == pytest.approx(1 / 3)
    assert mrr(["a", "b", "c"], {"z"}) == 0.0


def test_ndcg_discount() -> None:
    assert ndcg_at_k(["a", "b", "c"], {"a"}, 3) == 1.0
    assert ndcg_at_k(["a", "b", "c"], {"c"}, 3) == pytest.approx(0.5)
    assert ndcg_at_k(["a", "b", "c"], {"c"}, 1) == 0.0


def test_k_scan_monotonic_nonincreasing() -> None:
    retrieved = ["a", "b", "c", "d"]
    gold = {"c", "d"}
    recalls = [recall_at_k(retrieved, gold, k) for k in (1, 3, 5, 10)]
    assert recalls == sorted(recalls)
    assert recalls[-1] == 1.0


def test_latency_recorded_positive() -> None:
    stats = latency_stats([1.0, 2.0, 3.0, 4.0])
    assert stats["p50"] == pytest.approx(2.5)
    assert stats["p95"] > 0
    assert latency_stats([]) == {"p50": 0.0, "p95": 0.0}


def test_split_context_passages_orders_by_first_hit() -> None:
    corpus = {
        "alpha.txt": "Alpha delta gamma epsilon zeta eta theta iota kappa lambda mu nu xi omicron.",
        "beta.txt": "Beta sigma tau upsilon phi chi psi omega alpha beta gamma delta epsilon.",
    }
    context = "chunk: " + corpus["beta.txt"][:48] + " ---- " + corpus["alpha.txt"][:48]
    assert split_context_passages(context, corpus) == ["beta.txt", "alpha.txt"]


def test_aggregate_queries_averages_all_metrics() -> None:
    metrics = {
        "1": {"recall": 1.0, "precision": 1.0, "hit_rate": 1.0, "ndcg": 1.0},
        "3": {"recall": 0.5, "precision": 0.5, "hit_rate": 1.0, "ndcg": 0.6},
    }
    queries = [{"metrics": metrics, "mrr": 1.0, "category": "factual"}]
    aggregate = aggregate_queries(queries, [1, 3])
    assert aggregate["recall@1"] == 1.0
    assert aggregate["recall@3"] == 0.5
    assert aggregate["mrr"] == 1.0
