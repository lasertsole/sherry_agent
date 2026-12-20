"""Optional 1-10 scored self-evaluation for TaskFlow steps (WorkMode stage 3).

This is intentionally NOT a step judge. Binary/factual acceptance decisions
belong to the subagent CompletionJudge; this module only implements the opt-in
quality score (``self_evaluate=True``) as a separate, bounded auxiliary-LLM
call. Keeping it independent means deleting StepJudge did not remove the
scoring feature, but no code path can mistake a score for a completion verdict.
"""

from __future__ import annotations

import json
from typing import NamedTuple

import json_repair
from loguru import logger

from config.features import COMPLETION_JUDGE

from models import build_taskflow_llm  # pyright: ignore[reportAttributeAccessIssue]

from .clip import clip_text_head_tail
from .evidence_collector import format_verification_for_prompt

SELF_EVAL_SYSTEM_PROMPT = """\
You are a strict reviewer scoring whether a subagent's result satisfies a task \
step's acceptance criteria. You receive the step's task, its criteria, the \
produced result, and deterministic verification results.

Score the result from 1 to 10:
- 9-10: fully satisfies the criteria, production-quality;
- 7-8: satisfies the criteria with only minor gaps;
- 4-6: partial work, meaningful gaps remain, fixable on retry;
- 1-3: unsalvageable or wrong.

Reply ONLY with one JSON object on one line:
{"score": <integer 1-10>, "reason": "<one sentence>", "feedback": "<actionable guidance if score is low>"}
"""


class SelfEvalResult(NamedTuple):
    """A scored self-evaluation. ``score is None`` means a judge outage."""

    score: int | None
    reason: str
    feedback: str


def _load_json_object(raw: str) -> dict | None:
    if not raw.strip():
        return None
    try:
        parsed = json_repair.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list):
        return next((item for item in parsed if isinstance(item, dict)), None)
    return None


def _parse_self_eval_response(raw: str) -> SelfEvalResult:
    """Parse a scored review; a missing/invalid score is an outage (None)."""
    data = _load_json_object(raw)
    if data is not None:
        try:
            raw_score = data.get("score")
            score = int(raw_score) if raw_score is not None else -1
        except (TypeError, ValueError):
            score = -1
        if 1 <= score <= 10:
            return SelfEvalResult(
                score, str(data.get("reason") or ""), str(data.get("feedback") or "")
            )
    logger.warning("TaskFlow self-eval: no usable score in response")
    return SelfEvalResult(None, "self-eval parse failure (no usable score)", "")


def _clip_for_judge(text: str, limit: int | None = None) -> str:
    """Clip a long result head+tail so its CONCLUSION survives the budget."""
    budget = int(limit if limit is not None else COMPLETION_JUDGE["max_result_chars"])
    return clip_text_head_tail(
        text, budget, marker="\n\n[... middle omitted for the judge ...]\n\n"
    )


async def judge_step_self_eval(
    step_task: str,
    criteria: str | None,
    result_text: str,
    verification: dict | None = None,
    structured_result: dict | None = None,
) -> SelfEvalResult:
    """Score a step result 1-10 for the opt-in self-evaluation mode.

    An outage returns ``score=None`` (never a fake passing score); the caller
    applies ``COMPLETION_JUDGE['on_judge_error']``.
    """
    judged_text = (
        json.dumps(structured_result, ensure_ascii=False, default=str)
        if structured_result is not None
        else result_text or ""
    )
    parts = [f"## Step Task\n{step_task}"]
    if criteria:
        parts.append(f"## Validation Criteria\n{criteria}")
    parts.append(f"## Subagent Result\n{_clip_for_judge(judged_text)}")
    if COMPLETION_JUDGE["fact_check"]:
        parts.append(format_verification_for_prompt(verification))
    parts.append("## Your Verdict")

    try:
        llm = build_taskflow_llm(temperature=0)
        response = await llm.ainvoke(
            [
                {"role": "system", "content": SELF_EVAL_SYSTEM_PROMPT},
                {"role": "user", "content": "\n\n".join(parts)},
            ]
        )
        raw = response.content if hasattr(response, "content") else str(response)
        return _parse_self_eval_response(str(raw))
    except Exception as exc:  # noqa: BLE001 - the judge-outage boundary
        logger.warning("TaskFlow self-eval failed (outage): {}", exc)
        return SelfEvalResult(None, f"self-eval error (outage): {exc}", "")
