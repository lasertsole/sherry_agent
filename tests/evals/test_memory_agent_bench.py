"""Unit tests for the MemoryAgentBench eval suite."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.memory_agent_bench.dataset import BUILTIN_TASKS, Session, load_dataset
from evals.memory_agent_bench.suite import (
    TOP_KS,
    extract_answer,
    is_deviation,
    main,
    project_sessions,
    rank_sessions,
    recall_at_k,
    run_eval,
)

pytestmark = [pytest.mark.unit]


def _dataset_record() -> dict:
    """One valid JSONL record with the plan's five schema fields."""
    return {
        "task_id": "ds-1",
        "sessions": {
            "alpha": [
                "Older note.",
                "The launch date is May 4. Answer: The launch date is May 4.",
            ],
            "beta": ["A competing note about budgets."],
        },
        "question": "What is the launch date?",
        "gold_answer": "The launch date is May 4",
        "gold_session_refs": ["alpha"],
    }


def test_load_dataset_parses_jsonl_and_validates_schema(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    path.write_text(json.dumps(_dataset_record()) + "\n", encoding="utf-8")
    tasks = load_dataset(path)
    assert len(tasks) == 1
    assert tasks[0].task_id == "ds-1"
    assert tasks[0].sessions[0].session_id == "alpha"
    assert tasks[0].gold_session_refs == ("alpha",)

    broken = _dataset_record()
    broken["gold_session_refs"] = ["missing"]
    path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError, match="not in sessions"):
        load_dataset(path)


def test_projection_is_deterministic_and_buries_mid_history_fact() -> None:
    task = BUILTIN_TASKS[0]
    first = project_sessions(task.sessions)
    assert first == project_sessions(task.sessions)
    buried = first[0].text
    assert "Thursday" not in buried
    assert "schema freeze" not in buried


def test_recall_and_ranking_respect_gold_refs() -> None:
    assert recall_at_k(["b", "a", "c"], ("a", "c"), 1) == 0.0
    assert recall_at_k(["b", "a", "c"], ("a", "c"), 2) == 0.5
    assert recall_at_k(["a", "b", "c"], ("a", "c"), 3) == 1.0
    assert recall_at_k([], ("a",), 3) == 0.0

    task = BUILTIN_TASKS[0]
    ranked = rank_sessions(task.question, task.sessions, 3)
    assert ranked[0] == "planning"


def test_extract_answer_prefers_answer_cue_over_noise() -> None:
    sessions = (Session("s", ("Noise about the topic.", "Fact is May 4. Answer: May 4.")),)
    assert extract_answer(sessions, ["s"], "What is the fact?") == "May 4"


def test_is_deviation_flags_topical_contradiction_only() -> None:
    assert is_deviation("The release window is Tuesday", "The release window is Thursday")
    assert not is_deviation("The release window is Thursday", "The release window is Thursday")
    assert not is_deviation("", "The release window is Thursday")
    assert not is_deviation("Unrelated weather notes", "The release window is Thursday")


def test_run_eval_reports_planned_metrics_and_compaction_loss() -> None:
    result = run_eval(BUILTIN_TASKS)
    metrics = result["metrics"]
    assert all(f"recall@{k}" in metrics for k in TOP_KS)
    assert all(f"delta_recall@{k}" in metrics for k in TOP_KS)
    assert {
        "answer_em",
        "answer_f1",
        "answer_em_before",
        "answer_f1_before",
        "memory_deviation_rate",
    } <= set(metrics)
    assert metrics["answer_em_before"] == 1.0
    assert metrics["recall@1"] > metrics["recall_after@1"]
    assert metrics["delta_recall@1"] < 0
    assert metrics["memory_deviation_rate"] > 0
    assert len(result["cases"]) == len(BUILTIN_TASKS)
    assert all(case["delta_recall@1"] <= 0 for case in result["cases"])


def test_main_writes_report_and_prints_aggregate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main([], results_dir=tmp_path)
    payload = json.loads((tmp_path / "eval_report.json").read_text(encoding="utf-8"))
    assert payload["suite"] == "memory_agent_bench"
    assert payload["aggregate"]["cases_total"] == len(BUILTIN_TASKS)
    assert "memory_agent_bench aggregate" in capsys.readouterr().out


def test_main_missing_dataset_loudly_skips(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--dataset", str(tmp_path / "missing.jsonl")], results_dir=tmp_path)
    assert exc.value.code == 3
    assert not (tmp_path / "eval_report.json").exists()


def test_main_accepts_dataset_override(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    path.write_text(json.dumps(_dataset_record()) + "\n", encoding="utf-8")
    main(["--dataset", str(path)], results_dir=tmp_path / "out")
    payload = json.loads((tmp_path / "out" / "eval_report.json").read_text(encoding="utf-8"))
    assert payload["aggregate"]["cases_total"] == 1
    assert payload["dataset"] == str(path)
