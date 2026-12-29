"""Unit tests for the llm-wiki eval suite."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.llm_wiki.fixtures import QA_CASES, SOURCES, QACase, SourceDoc, load_dataset
from evals.llm_wiki.suite import (
    TOP_KS,
    extract_answer,
    lint_findings,
    main,
    recall_at_k,
    run_eval,
)

pytestmark = [pytest.mark.unit]


def test_recall_at_k_counts_gold_stems() -> None:
    assert recall_at_k(["b", "a", "c"], ("a",), 1) == 0.0
    assert recall_at_k(["b", "a", "c"], ("a",), 2) == 1.0
    assert recall_at_k([], ("a",), 5) == 0.0


def test_extract_answer_reads_first_marker() -> None:
    content = "# Page\n\nAnswer: Alpha was released in 2020\nAnswer: ignored\n"
    assert extract_answer(content) == "Alpha was released in 2020"
    assert extract_answer("# No answer") == ""


def test_lint_findings_splits_buckets() -> None:
    report = {
        "orphan_pages": ["a.md"],
        "broken_links": [{"source": "a", "target": "b"}],
        "contradictions": [{}, {}],
        "tag_audit": [{}],
    }
    assert lint_findings(report) == {
        "orphan": 1,
        "broken_link": 1,
        "contradiction": 2,
        "tag_audit": 1,
    }


def test_run_eval_produces_planned_metrics(tmp_path: Path) -> None:
    result = run_eval(tmp_path / "wiki", SOURCES, QA_CASES)
    metrics = result["metrics"]
    assert set(metrics) == {
        "page_recall@1",
        "page_recall@3",
        "page_recall@5",
        "entity_recall",
        "answer_em",
        "answer_f1",
        "lint_findings",
        "incremental_hit_rate",
    }
    assert set(metrics["lint_findings"]) == {
        "orphan",
        "broken_link",
        "contradiction",
        "tag_audit",
    }
    assert metrics["page_recall@5"] == 1.0
    assert metrics["answer_em"] == 1.0
    assert metrics["entity_recall"] == 1.0
    assert metrics["incremental_hit_rate"] == 1.0
    assert len(result["cases"]) == len(QA_CASES)
    assert all(f"page_recall@{k}" in result["cases"][0] for k in TOP_KS)
    assert result["details"]["export"]["pages"]
    lint_details = result["details"]["lint_details"]
    assert lint_details["orphan_pages"] == []
    assert len(lint_details["broken_links"]) == 2
    assert len(lint_details["contradictions"]) == 1
    assert len(lint_details["tag_audit"]) == 1


def test_run_eval_uses_dataset_entities_and_tags(tmp_path: Path) -> None:
    source = SourceDoc(
        name="ext-doc",
        category="articles",
        title="External source",
        keyword="external-entity",
        summary="An external corpus source.",
        facts="External Entity is documented in the source.",
        answer="External Entity is documented",
        entities=(("External Entity", "concept"),),
        tags=("external",),
    )
    case = QACase(
        question="What is the key fact about external-entity?",
        keyword="external-entity",
        gold_pages=(source.name,),
        gold_answer=source.answer,
    )
    result = run_eval(tmp_path / "wiki", (source,), (case,))
    assert result["metrics"]["entity_recall"] == 1.0
    assert result["details"]["entity_recall"]["expected"] == ["External-Entity"]
    taxonomy = (tmp_path / "wiki" / "SCHEMA.md").read_text(encoding="utf-8")
    assert "- external" in taxonomy


def test_main_writes_report_and_prints_aggregate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(argv=[], results_dir=tmp_path)
    report_path = tmp_path / "eval_report.json"
    assert report_path.is_file()
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert set(payload) >= {"metrics", "cases", "aggregate"}
    assert payload["aggregate"]["cases_total"] == len(QA_CASES)
    out = capsys.readouterr().out
    assert "llm_wiki aggregate" in out


def test_main_missing_dataset_loudly_skips(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv=["--dataset", str(tmp_path / "missing.json")], results_dir=tmp_path)
    assert exc.value.code == 3
    assert not (tmp_path / "eval_report.json").exists()


def test_load_dataset_rejects_empty_sources(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text('{"sources": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="no usable sources"):
        load_dataset(path)
