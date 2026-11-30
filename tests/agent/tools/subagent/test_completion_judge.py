"""CompletionJudge parsing, fail-open, and prompt assembly."""

from __future__ import annotations

import pytest

from agent.tools.subagent.spawn import completion_judge
from agent.tools.subagent.spawn.completion_judge import (
    CompletionJudgeResult,
    CompletionVerdict,
    judge_completion,
)

pytestmark = [pytest.mark.unit]


class _Response:
    def __init__(self, content: str) -> None:
        self.content = content


class _RecordingLLM:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[list[dict]] = []

    async def ainvoke(self, messages: list[dict]) -> _Response:
        self.calls.append(messages)
        return _Response(self.content)


def _install_llm(monkeypatch: pytest.MonkeyPatch, content: str, recorder: list) -> None:
    def _build(temperature: float | None = None) -> _RecordingLLM:
        llm = _RecordingLLM(content)
        recorder.append(llm)
        return llm

    monkeypatch.setattr(completion_judge, "build_auxiliary_llm", _build)


def _user_prompt(recorder: list) -> str:
    messages = recorder[0].calls[0]
    return str(messages[1]["content"])


@pytest.mark.asyncio
async def test_judge_parses_done(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "done", "reason": "deliverable present"}', recorder)

    result = await judge_completion("do X", "X is done")

    assert result.verdict == CompletionVerdict.DONE
    assert result.reason == "deliverable present"
    assert result.continuation_prompt == ""


@pytest.mark.asyncio
async def test_judge_parses_continue_with_prompt(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(
        monkeypatch,
        '{"verdict": "continue", "reason": "tests not run", '
        '"continuation_prompt": "run pytest and report"}',
        recorder,
    )

    result = await judge_completion("do X", "partial")

    assert result.verdict == CompletionVerdict.CONTINUE
    assert result.reason == "tests not run"
    assert result.continuation_prompt == "run pytest and report"


@pytest.mark.asyncio
async def test_judge_tolerates_malformed_json_via_json_repair(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "continue", "reason": "broken",', recorder)

    result = await judge_completion("do X", "partial")

    assert result.verdict == CompletionVerdict.CONTINUE


@pytest.mark.asyncio
async def test_judge_fails_open_when_llm_unavailable(monkeypatch: pytest.MonkeyPatch):
    def _build(temperature: float | None = None):
        raise RuntimeError("aux llm offline")

    monkeypatch.setattr(completion_judge, "build_auxiliary_llm", _build)

    result = await judge_completion("do X", "whatever")

    assert result.verdict == CompletionVerdict.DONE
    assert "judge error" in result.reason


@pytest.mark.asyncio
async def test_judge_fails_open_on_unparseable_response(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, "I cannot decide.", recorder)

    result = await judge_completion("do X", "whatever")

    assert result.verdict == CompletionVerdict.DONE
    assert "fail-open" in result.reason


@pytest.mark.asyncio
async def test_judge_accepts_missing_evidence_summary(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "done", "reason": "ok"}', recorder)

    result = await judge_completion("do X", "done", evidence_summary=None)

    assert result.verdict == CompletionVerdict.DONE
    assert "(none recorded)" in _user_prompt(recorder)


@pytest.mark.asyncio
async def test_judge_includes_evidence_summary_when_supplied(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "done", "reason": "ok"}', recorder)

    await judge_completion("do X", "done", evidence_summary="[pass] test: `pytest`")

    assert "[pass] test: `pytest`" in _user_prompt(recorder)


@pytest.mark.asyncio
async def test_judge_truncates_long_response(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "done", "reason": "ok"}', recorder)

    await judge_completion("do X", "Y" * 9000)

    prompt = _user_prompt(recorder)
    assert "Y" * 8000 in prompt
    assert "Y" * 8001 not in prompt


@pytest.mark.asyncio
async def test_judge_uses_the_scaled_response_window(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "done", "reason": "ok"}', recorder)

    await judge_completion("do X", "Y" * 20000, max_chars=16384)

    prompt = _user_prompt(recorder)
    assert "Y" * 16384 in prompt
    assert "Y" * 16385 not in prompt


@pytest.mark.asyncio
async def test_judge_response_shape_is_named_tuple(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "done", "reason": "ok"}', recorder)

    result = await judge_completion("do X", "done")

    assert isinstance(result, CompletionJudgeResult)


def _structured_verdict(items: int = 10, evidence_chars: int = 900) -> str:
    """A verdict JSON shaped like the reviewer's (10 items, long evidence)."""
    import json

    return json.dumps(
        {
            "verified": True,
            "intent_match": True,
            "intent_deviations": [],
            "results": [
                {
                    "todo_id": f"T{index}",
                    "passed": True,
                    "evidence": "E" * evidence_chars,
                }
                for index in range(1, items + 1)
            ],
            "summary": "S" * 500,
        }
    )


@pytest.mark.asyncio
async def test_a_large_structured_verdict_reaches_the_judge_as_valid_json(
    monkeypatch: pytest.MonkeyPatch,
):
    """Regression (measured 2026-11-30): a 10 kB verdict was prefix-sliced to
    8 k, the judge saw half a JSON, asked for a full re-emit, and the re-emit
    flipped four item verdicts. A structured answer must reach the judge as a
    COMPLETE object with every item id."""
    import json

    verdict = _structured_verdict()
    assert len(verdict) > completion_judge._MAX_RESPONSE_CHARS
    recorder: list = []
    _install_llm(monkeypatch, '{"verdict": "done", "reason": "complete"}', recorder)

    await judge_completion("verify T1-T10", verdict, max_chars=8000)

    prompt = recorder[0].calls[0][1]["content"]
    body = prompt.split("## Subagent Response\n", 1)[1].split("\n\n## Verification Evidence", 1)[0]
    parsed = json.loads(body)  # VALID, not a half-object
    assert [item["todo_id"] for item in parsed["results"]] == [
        f"T{index}" for index in range(1, 11)
    ]
    assert parsed["verified"] is True
    assert len(body) <= 8000


@pytest.mark.asyncio
async def test_prose_is_still_prefix_sliced(monkeypatch: pytest.MonkeyPatch):
    recorder: list = []
    _install_llm(
        monkeypatch,
        '{"verdict": "continue", "reason": "more", "continuation_prompt": "go"}',
        recorder,
    )

    await judge_completion("do X", "Y" * 20000, max_chars=8000)

    prompt = recorder[0].calls[0][1]["content"]
    body = prompt.split("## Subagent Response\n", 1)[1].split("\n\n## Verification Evidence", 1)[0]
    assert body == "Y" * 8000
