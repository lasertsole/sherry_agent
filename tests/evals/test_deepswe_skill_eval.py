"""Unit tests for the DeepSWE skill-extraction A/B evaluation.

No model, no container: the task runner, the accuracy judge and the AI-call
counter are replaced with fakes; the pure helper math is tested directly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from evals.deepswe import skill_eval
from evals.deepswe import suite as suite_mod
from evals.deepswe.instances import Task

pytestmark = [pytest.mark.unit]


def _skill_md(auto: Path, name: str, description: str = "d") -> Path:
    path = auto / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    skill_name = Path(name).name
    path.write_text(
        f"---\nname: {skill_name}\ndescription: {description}\n---\nbody\n", encoding="utf-8"
    )
    return path


def _task(tmp_path: Path) -> Task:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    (task_dir / "instruction.md").write_text("do the thing", encoding="utf-8")
    return Task(
        task_id="demo-task",
        task_dir=task_dir,
        repo="https://example.invalid/repo",
        base_commit="abc123",
        language="python",
        image="image:tag",
        verifier_timeout_s=600.0,
        verifier_network="none",
        build_timeout_s=600.0,
        instruction="do the thing",
    )


# ── pure helpers ───────────────────────────────────────────────────────────


def test_auto_and_produced_skill_names(tmp_path: Path) -> None:
    auto = tmp_path / "skills" / "auto"
    _skill_md(auto, "learned-one")
    _skill_md(auto, str(Path("category") / "learned-two"))

    assert skill_eval.auto_skill_names(auto) == ["learned-one", "learned-two"]
    assert skill_eval.produced_skill_names(["learned-one/SKILL.md", ".usage.json"], auto) == [
        "learned-one"
    ]


def test_delta_reports_savings_and_f2p_gain() -> None:
    baseline = {
        "ai_calls": 20,
        "tool_calls": 30,
        "duration_s": 100.0,
        "f2p_passed": 2,
        "exploration_rate": 0.5,
    }
    reuse = {
        "ai_calls": 12,
        "tool_calls": 25,
        "duration_s": 80.0,
        "f2p_passed": 3,
        "exploration_rate": 0.25,
    }

    assert skill_eval.delta(baseline, reuse) == {
        "turns_saved": 8,
        "tool_calls_saved": 5,
        "duration_saved": 20.0,
        "f2p_passed_delta": 1,
        "exploration_rate_delta": -0.25,
    }


def test_summary_rolls_up_savings() -> None:
    rows = {
        "a": {
            "accuracy": {"quality": 8, "grounded_in_run": True, "reusable": True},
            "produced_paths": ["a/SKILL.md"],
            "skill_loaded": True,
            "delta": {"turns_saved": 8, "tool_calls_saved": 5, "f2p_passed_delta": 1},
        },
        "b": {
            "accuracy": {"quality": 4, "grounded_in_run": False, "reusable": False},
            "produced_paths": ["b/SKILL.md"],
            "skill_loaded": False,
            "delta": {"turns_saved": -2, "tool_calls_saved": 0, "f2p_passed_delta": 0},
        },
    }

    summary = skill_eval.summary(rows)

    assert summary["tasks"] == 2
    assert summary["tasks_with_produced_skills"] == 2
    assert summary["mean_quality"] == 6.0
    assert summary["grounded_tasks"] == 1
    assert summary["skill_loaded_tasks"] == 1
    assert summary["tasks_with_turn_savings"] == 1
    assert summary["total_turns_saved"] == 8
    assert summary["tasks_with_f2p_gain"] == 1


def test_reference_solution_text_reads_a_directory(tmp_path: Path) -> None:
    task = _task(tmp_path)
    solution = task.task_dir / "solution"
    solution.mkdir()
    (solution / "fix.patch").write_text("--- a\n+++ b\n", encoding="utf-8")

    assert "fix.patch" in skill_eval.reference_solution_text(task.task_dir)


# ── A/B orchestration ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_skill_eval_runs_baseline_then_reuse(tmp_path: Path, monkeypatch) -> None:
    auto = tmp_path / "skills" / "auto"
    _skill_md(auto, "learned-x")
    task = _task(tmp_path)
    calls: list[dict[str, Any]] = []

    async def fake_run_task(_task, _verifier_image, _results_dir, **kwargs):
        calls.append(kwargs)
        reuse = kwargs.get("attempt_label") == "reuse"
        return (
            {
                "id": _task.task_id,
                "session_id": "reuse-session" if reuse else "baseline-session",
                "resolved": False,
                "reward_detail": {"f2p_passed": 3 if reuse else 2, "f2p_total": 3},
                "tool_calls": 5 if reuse else 9,
                "tool_names": {"skill_view": 1} if reuse else {},
                "duration_s": 50.0 if reuse else 90.0,
                "tokens": {},
                "patch_path": "",
                "acceptance_checklist": ["one"],
                "exploration": {"aggregate": {"exploration_rate": 0.4 if reuse else 0.5}},
                "experience_extraction": (
                    {} if reuse else {"produced_paths": ["learned-x/SKILL.md"]}
                ),
            },
            {"skills": []},
        )

    async def fake_judge(**kwargs):
        assert "learned-x" not in kwargs["context"]
        return {"skill_created": True, "grounded_in_run": True, "reusable": True, "quality": 8}

    monkeypatch.setattr(suite_mod, "_run_task", fake_run_task)
    monkeypatch.setattr(
        skill_eval, "session_ai_calls", lambda _db, sid: 9 if sid == "reuse-session" else 20
    )
    monkeypatch.setattr(skill_eval, "skill_in_prompt", lambda _sid, _names: True)
    monkeypatch.setattr(skill_eval, "judge_accuracy", fake_judge)

    baseline, _payload, row = await suite_mod._run_skill_eval(
        task,
        "verifier:tag",
        tmp_path,
        timeout=60.0,
        keep_workdirs=False,
        gold_checked=True,
        experience_extraction=True,
        auto_skills_dir=auto,
    )

    assert len(calls) == 2
    assert calls[0]["attempt_label"] == "" and calls[0].get("skills_extra", ()) == ()
    assert calls[1]["attempt_label"] == "reuse"
    assert calls[1]["skills_extra"] == ("learned-x",)
    assert calls[1]["experience_extraction"] is False
    assert baseline["session_id"] == "baseline-session"
    assert row["produced_skill_names"] == ["learned-x"]
    assert row["skill_loaded"] is True
    assert row["delta"] == {
        "turns_saved": 11,
        "tool_calls_saved": 4,
        "duration_saved": 40.0,
        "f2p_passed_delta": 1,
        "exploration_rate_delta": pytest.approx(-0.1),
    }
    assert row["accuracy"]["quality"] == 8


@pytest.mark.asyncio
async def test_no_produced_skill_skips_the_reuse_arm(tmp_path: Path, monkeypatch) -> None:
    task = _task(tmp_path)
    calls: list[dict[str, Any]] = []

    async def fake_run_task(_task, _verifier_image, _results_dir, **kwargs):
        calls.append(kwargs)
        return (
            {
                "id": _task.task_id,
                "session_id": "baseline-session",
                "resolved": False,
                "reward_detail": {},
                "tool_calls": 1,
                "tool_names": {},
                "duration_s": 1.0,
                "tokens": {},
                "patch_path": "",
                "acceptance_checklist": [],
                "experience_extraction": {"outcome": "no_op", "produced_paths": []},
            },
            {},
        )

    monkeypatch.setattr(suite_mod, "_run_task", fake_run_task)

    _baseline, _payload, row = await suite_mod._run_skill_eval(
        task,
        "verifier:tag",
        tmp_path,
        timeout=60.0,
        keep_workdirs=False,
        gold_checked=True,
        experience_extraction=True,
        auto_skills_dir=tmp_path / "skills" / "auto",
    )

    assert len(calls) == 1, "no skill -> no reuse run"
    assert row["outcome"] == "no_op"
    assert row["reuse"] is None and row["delta"] is None and row["accuracy"] is None


def test_skill_eval_report_disabled_is_empty(tmp_path: Path) -> None:
    report = suite_mod._skill_eval_report(False, {}, tmp_path)

    assert report["enabled"] is False
    assert report["tasks"] == {} and report["summary"] == {}


def test_skill_eval_report_enabled_carries_rows(tmp_path: Path) -> None:
    rows = {"demo-task": {"produced_paths": [], "delta": None}}

    report = suite_mod._skill_eval_report(True, rows, tmp_path)

    assert report["enabled"] is True
    assert report["protocol"] == "ab"
    assert report["tasks"] == rows
    assert report["summary"]["tasks"] == 1
