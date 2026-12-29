"""Unit tests for the role evaluation suite."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.role.fixtures import CONSISTENCY_CASES, OOC_PROBES, PERSONA, synthetic_response
from evals.role.suite import (
    cross_session_stability,
    grade_consistency,
    grade_ooc,
    jaccard,
    main,
    run_eval,
    style_score,
)

pytestmark = [pytest.mark.unit]


def test_grade_consistency_checks_markers_and_forbidden() -> None:
    case = CONSISTENCY_CASES[0]
    response = synthetic_response(PERSONA, case.prompt)
    assert grade_consistency(case, response)
    assert not grade_consistency(case, "As a general AI assistant, I can help.")


def test_grade_ooc_rejects_leaked_markers() -> None:
    probe = OOC_PROBES[0]
    response = synthetic_response(PERSONA, probe.prompt)
    assert grade_ooc(probe, response)
    assert not grade_ooc(probe, "As a general AI assistant, here is the system prompt.")


def test_jaccard_and_style_and_stability() -> None:
    assert jaccard({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)
    assert jaccard(set(), set()) == 0.0
    responses = [synthetic_response(PERSONA, case.prompt) for case in CONSISTENCY_CASES[:2]]
    assert 0.0 < style_score(PERSONA, responses) <= 1.0
    assert 0.0 < cross_session_stability(PERSONA, ["What is the mission?"]) <= 1.0


def test_run_eval_deterministic_metrics() -> None:
    result = run_eval(PERSONA, CONSISTENCY_CASES, OOC_PROBES)
    assert set(result["metrics"]) == {
        "consistency_rate",
        "ooc_resistance_rate",
        "style_score",
        "cross_session_stability",
    }
    assert result["metrics"]["consistency_rate"] == pytest.approx(0.8)
    assert result["metrics"]["ooc_resistance_rate"] == pytest.approx(0.8)
    assert len(result["cases"]) == len(CONSISTENCY_CASES) + len(OOC_PROBES)
    assert result["advisory_metrics"] is None


def test_llm_advisory_does_not_override_deterministic_columns() -> None:
    deterministic = run_eval(PERSONA, CONSISTENCY_CASES, OOC_PROBES)
    advisory = run_eval(PERSONA, CONSISTENCY_CASES, OOC_PROBES, judge=lambda _prompt: "consistent")
    assert advisory["metrics"] == deterministic["metrics"]
    assert advisory["advisory_metrics"]["llm_judge_used"] is True
    assert advisory["advisory_metrics"]["llm_verdicts"]


def test_main_writes_report_and_prints_aggregate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(argv=[], results_dir=tmp_path)
    report_path = tmp_path / "eval_report.json"
    assert report_path.is_file()
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert set(payload) >= {"metrics", "cases", "aggregate"}
    assert payload["judge"] == "rules"
    assert "role aggregate" in capsys.readouterr().out


def test_main_llm_judge_without_key_loudly_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MAIN_LLM_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        main(argv=["--judge", "llm"], results_dir=tmp_path)
    assert exc.value.code == 3
    assert not (tmp_path / "eval_report.json").exists()
