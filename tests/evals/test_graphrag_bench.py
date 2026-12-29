"""Unit tests for the offline GraphRAG-Bench adapter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.graph_rag import external_bench
from evals.graph_rag.external_bench import (
    BUILTIN_CASES,
    TOP_KS,
    entity_recall_at_k,
    evaluate,
    load_dataset,
    main,
    path_hit_at_k,
    score_case,
)

pytestmark = [pytest.mark.unit]


def _record() -> dict:
    """One JSONL record with gold graph facts and observed predictions."""
    return {
        "question": "How is A linked to C?",
        "gold_answer": "A connects to C through B",
        "gold_entities": ["A", "B", "C"],
        "gold_paths": ["A -> B -> C"],
        "pred_answer": "A connects to C through B",
        "pred_entities": ["C", "A"],
        "pred_paths": ["A -> B -> C"],
        "hops": 2,
    }


def test_entity_recall_counts_gold_entities_in_top_k() -> None:
    assert entity_recall_at_k(("a", "b", "c"), ("a", "c"), 1) == 0.5
    assert entity_recall_at_k(("a", "b", "c"), ("a", "c"), 3) == 1.0
    assert entity_recall_at_k((), ("a",), 5) == 0.0


def test_path_hit_checks_order_and_respects_k() -> None:
    wrong_order = ("C -> B -> A", "A -> B -> C")
    assert path_hit_at_k(wrong_order, ("A -> B -> C",), 1) == 0.0
    assert path_hit_at_k(wrong_order, ("A -> B -> C",), 2) == 1.0
    assert path_hit_at_k((), ("A -> B -> C",), 5) == 0.0


def test_load_dataset_parses_jsonl_and_validates(tmp_path: Path) -> None:
    path = tmp_path / "bench.jsonl"
    path.write_text(json.dumps(_record()) + "\n", encoding="utf-8")
    cases = load_dataset(path)
    assert len(cases) == 1
    assert cases[0].gold_paths == (("a", "b", "c"),)
    assert cases[0].multihop

    broken = _record()
    broken["question"] = ""
    path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError, match="needs question/gold_answer"):
        load_dataset(path)


def test_score_case_and_evaluate_cover_planned_metrics() -> None:
    scored = score_case(BUILTIN_CASES[0])
    assert scored["answer_em"] == 1.0
    assert scored["path_hit@1"] == 1.0

    result = evaluate(BUILTIN_CASES)
    metrics = result["metrics"]
    assert {f"entity_recall@{k}" for k in TOP_KS} <= set(metrics)
    assert {f"path_hit@{k}" for k in TOP_KS} <= set(metrics)
    assert {"answer_em", "answer_f1", "multihop_accuracy"} <= set(metrics)
    assert 0.0 < metrics["path_hit@1"] < 1.0
    assert metrics["multihop_accuracy"] == 0.5
    assert len(result["cases"]) == len(BUILTIN_CASES)


def test_main_writes_report_and_prints_aggregate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main([], results_dir=tmp_path)
    payload = json.loads((tmp_path / "eval_report.json").read_text(encoding="utf-8"))
    assert payload["suite"] == external_bench.SUITE
    assert payload["adapter"] == "offline scorer (no production query)"
    assert payload["aggregate"]["cases_total"] == len(BUILTIN_CASES)
    assert "graphrag_bench aggregate" in capsys.readouterr().out


def test_main_missing_dataset_loudly_skips(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--dataset", str(tmp_path / "missing.jsonl")], results_dir=tmp_path)
    assert exc.value.code == 3
    assert not (tmp_path / "eval_report.json").exists()


def test_main_accepts_dataset_override(tmp_path: Path) -> None:
    path = tmp_path / "bench.json"
    path.write_text(json.dumps([_record()]), encoding="utf-8")
    main(["--dataset", str(path)], results_dir=tmp_path / "out")
    payload = json.loads((tmp_path / "out" / "eval_report.json").read_text(encoding="utf-8"))
    assert payload["aggregate"]["cases_total"] == 1
    assert payload["dataset"] == str(path)
