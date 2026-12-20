"""Reuse reasonableness judge: applicability, parsing, fail-open and rollup."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from evals.deepswe import reuse_judge

pytestmark = [pytest.mark.unit]


class _FakeLLM:
    def __init__(self, content: str) -> None:
        self.content = content

    async def ainvoke(self, _prompt: object) -> SimpleNamespace:
        return SimpleNamespace(content=self.content)


def _experience(**overrides):
    base = {
        "skills": {"available": ["learned-x"], "loaded": [], "produced": []},
        "ptc": {"enabled": False, "events": 0},
        "ldw": {"enabled": True, "events": 0},
    }
    base.update(overrides)
    return base


def test_applicable_requires_experience_or_attempts() -> None:
    assert reuse_judge.applicable(_experience()) is True
    assert (
        reuse_judge.applicable(
            {
                "skills": {"available": [], "loaded": [], "produced": []},
                "ptc": {"events": 2},
                "ldw": {"events": 0},
            }
        )
        is True
    )
    assert (
        reuse_judge.applicable(
            {
                "skills": {"available": [], "loaded": [], "produced": []},
                "ptc": {"events": 0},
                "ldw": {"events": 0},
            }
        )
        is False
    )


@pytest.mark.asyncio
async def test_judge_parses_verdicts(monkeypatch) -> None:
    payload = {
        "skills": {"verdict": "missed", "reasons": ["learned-x was relevant but never loaded"]},
        "ptc": {"verdict": "not_needed", "reasons": []},
        "ldw": {"verdict": "rigid", "reasons": ["reused the old flow after the task changed"]},
    }
    monkeypatch.setattr(
        "models.build_auxiliary_llm", lambda *args, **kwargs: _FakeLLM(json.dumps(payload))
    )

    result = await reuse_judge.judge_reuse(
        task="do the thing",
        checklist=["it works"],
        experience=_experience(),
        outcome={"resolved": False, "tool_calls": 20},
    )

    assert result["applicable"] is True and result["error"] == ""
    assert result["skills"]["verdict"] == "missed"
    assert result["ldw"]["verdict"] == "rigid"


@pytest.mark.asyncio
async def test_invalid_verdict_becomes_unknown(monkeypatch) -> None:
    monkeypatch.setattr(
        "models.build_auxiliary_llm",
        lambda *args, **kwargs: _FakeLLM('{"skills": {"verdict": "great"}, "ptc": {}, "ldw": {}}'),
    )

    result = await reuse_judge.judge_reuse(
        task="t", checklist=[], experience=_experience(), outcome={}
    )

    assert result["skills"]["verdict"] == "unknown"
    assert result["ptc"]["verdict"] == "unknown"


@pytest.mark.asyncio
async def test_judge_failure_is_fail_open(monkeypatch) -> None:
    class _Broken:
        async def ainvoke(self, _prompt: object) -> SimpleNamespace:
            raise RuntimeError("judge down")

    monkeypatch.setattr("models.build_auxiliary_llm", lambda *args, **kwargs: _Broken())

    result = await reuse_judge.judge_reuse(
        task="t", checklist=[], experience=_experience(), outcome={}
    )

    assert result["applicable"] is True
    assert "judge down" in result["error"]
    assert result["skills"]["verdict"] == "unknown"


def test_summary_counts_verdicts() -> None:
    rows = [
        {
            "reuse": {
                "applicable": True,
                "skills": {"verdict": "missed"},
                "ptc": {"verdict": "not_needed"},
                "ldw": {"verdict": "appropriate"},
            }
        },
        {
            "reuse": {
                "applicable": True,
                "skills": {"verdict": "missed"},
                "ptc": {"verdict": "rigid"},
                "ldw": {"verdict": "not_needed"},
            }
        },
        {"reuse": {"applicable": False}},
    ]

    summary = reuse_judge.summary(rows)

    assert summary["applicable_tasks"] == 2
    assert summary["verdicts"]["skills"] == {"missed": 2}
    assert summary["verdicts"]["ptc"] == {"not_needed": 1, "rigid": 1}
