"""LLM-based completion judge for subagent runs (goal loop).

Inspired by hermes-agent's goal loop: after a subagent's turn, an auxiliary LLM
evaluates whether the work is truly done. A CONTINUE verdict carries a
continuation prompt that is injected as the subagent's next human turn, and the
run continues until the judge returns DONE or the turn budget is spent.

Unlike the TaskFlow step judge (``agent/tools/taskflow/step_judge.py``), which
judges one step result AFTER ``taskflow_resume`` injects it, this judge
evaluates the whole subagent run BEFORE ``complete_subagent_run()`` finalizes it.

Design principles:
- Fail-open: any judge failure (model error, unparseable response) degrades to
  DONE so a subagent is never trapped in the goal loop by the judge itself.
- Auxiliary LLM at temperature 0 for deterministic verdicts.
- Evidence-aware: the judge is shown the verification-evidence summary.
"""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Any, NamedTuple

import json_repair
from loguru import logger

from models import build_auxiliary_llm

from pub.func.message.text_limits import MAX_INLINE_TEXT_CHARS


class CompletionVerdict(StrEnum):
    """Judge verdict for a subagent run."""

    DONE = "done"
    CONTINUE = "continue"
    DRIFTED = "drifted"


class CompletionJudgeResult(NamedTuple):
    """A completion verdict plus its rationale and per-verdict guidance."""

    verdict: CompletionVerdict
    reason: str
    continuation_prompt: str
    # Only populated on DRIFTED: a one-paragraph directive that refocuses the
    # subagent on the original task and its acceptance criteria.
    drift_correction: str = ""


COMPLETION_JUDGE_SYSTEM_PROMPT = """\
You are a strict judge evaluating whether an autonomous subagent has \
completed its assigned task. You receive:

1. The task description (what was asked of the subagent)
2. The subagent's most recent response (what it produced)
3. Verification evidence status (test/lint/build pass-fail if available)

Decide one of three verdicts:

DONE — the task is fully satisfied:
- The deliverable was produced and matches the task description
- OR the response explains the task is unachievable with clear reasoning
- If the response is already a complete JSON object that answers every requested
  item, return DONE — never ask for a re-emit of a complete answer

CONTINUE — not done, and there is a concrete next step:
- The subagent produced partial work that needs more turns
- A verification step (test/build/lint) was not run
- An error occurred that could be fixed with another attempt

DRIFTED — the recent work is UNRELATED to the original task:
- The agent is working on something that does not serve the original task
- The agent has veered off into refactoring/fixing unrelated code
- Preparatory work (reading files, understanding code) is ALIGNED, not DRIFTED
- When acceptance criteria are shown, compare against them explicitly

Reply ONLY with a single JSON object on one line:
{"verdict": "done", "reason": "<one sentence>"}
{"verdict": "continue", "reason": "<one sentence>", "continuation_prompt": "<one paragraph: what the subagent should do next>"}
{"verdict": "drifted", "reason": "<one sentence>", "drift_correction": "<one paragraph: tell the subagent to refocus on the original task>"}
"""

_VERDICT_PATTERN = re.compile(r'"(?:verdict)"\s*:\s*"(done|continue|drifted)"', re.IGNORECASE)

# Truncate the child's answer so a pathologically long one cannot blow the judge's context window.
_MAX_RESPONSE_CHARS = MAX_INLINE_TEXT_CHARS

#: Longest string value kept inside a STRUCTURED judge view. Evidence prose is
#: what makes a verdict JSON 10-11 kB; the verdict-bearing keys/ids are short.
_JSON_EVIDENCE_CHARS = 400


def _shrink_json_strings(value: Any, per_string: int) -> Any:
    """Return ``value`` with every string capped, keeping keys and short ids.

    Structured verdicts (``{"results": [{"todo_id": "T7", "passed": true,
    "evidence": "…"}]}``) are readable to the judge without their full evidence
    prose. Capping VALUES preserves the object shape, so the judge can still see
    every item — a prefix slice cannot (measured 2026-11-30: an 8000-char slice
    of a 10 kB verdict read as half a JSON, so the judge asked for a full
    re-emit and the re-emit flipped four verdicts).
    """
    if isinstance(value, str):
        return value if len(value) <= per_string else value[:per_string] + "…"
    if isinstance(value, list):
        return [_shrink_json_strings(item, per_string) for item in value]
    if isinstance(value, dict):
        return {key: _shrink_json_strings(item, per_string) for key, item in value.items()}
    return value


def _clip_response_for_judge(text: str, limit: int) -> str:
    """Clip the child's answer WITHOUT breaking a structured verdict.

    A plain prefix slice is correct for prose (the tail of a narrative is
    expendable). For JSON it is not: it can cut the object in half. When the
    text parses as JSON the values are shrunk progressively and the object is
    re-serialized, so the judge always receives a VALID, smaller object with
    every key and item id intact. Non-JSON text keeps the legacy prefix slice.
    """
    if limit <= 0 or len(text) <= limit:
        return text
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return text[:limit]
    for per_string in (_JSON_EVIDENCE_CHARS, 200, 120, 60, 30):
        rendered = json.dumps(
            _shrink_json_strings(parsed, per_string),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(rendered) <= limit:
            return rendered
    # A verdict JSON this wide is pathological; fall back to the bounded slice
    # rather than exceeding the judge's window.
    return text[:limit]


def _build_completion_prompt(
    task_text: str,
    last_response: str,
    evidence_summary: str | None,
    acceptance: list[str] | None = None,
) -> str:
    """Build the user prompt for the completion judge."""
    parts = [f"## Task\n{task_text}", f"## Subagent Response\n{last_response}"]
    if evidence_summary:
        parts.append(f"## Verification Evidence\n{evidence_summary}")
    else:
        parts.append("## Verification Evidence\n(none recorded)")
    if acceptance:
        items = "\n".join(f"{i + 1}. {a}" for i, a in enumerate(acceptance))
        parts.append(f"## Acceptance Criteria (assess alignment)\n{items}")
    parts.append("## Your Verdict")
    return "\n\n".join(parts)


def _coerce_verdict(value: object) -> CompletionVerdict | None:
    """Map a raw verdict token to a ``CompletionVerdict``, or None when unknown."""
    if not isinstance(value, str):
        return None
    try:
        return CompletionVerdict(value.strip().lower())
    except ValueError:
        return None


def _load_json_object(raw: str) -> dict | None:
    """Recover a JSON object from a possibly malformed model response."""
    if not raw.strip():
        return None
    try:
        parsed = json_repair.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if isinstance(parsed, dict):
        return parsed
    # Some models wrap the object in a JSON array; take the first object.
    if isinstance(parsed, list):
        return next((item for item in parsed if isinstance(item, dict)), None)
    return None


def _parse_completion_response(raw: str) -> CompletionJudgeResult:
    """Parse the judge response, failing open to DONE on any malformed output."""
    data = _load_json_object(raw)
    if data is not None:
        verdict = _coerce_verdict(data.get("verdict"))
        if verdict is not None:
            continuation = (
                str(data.get("continuation_prompt") or "")
                if verdict is CompletionVerdict.CONTINUE
                else ""
            )
            drift_correction = (
                str(data.get("drift_correction") or "")
                if verdict is CompletionVerdict.DRIFTED
                else ""
            )
            return CompletionJudgeResult(
                verdict, str(data.get("reason") or ""), continuation, drift_correction
            )

    match = _VERDICT_PATTERN.search(raw)
    if match is not None:
        verdict = _coerce_verdict(match.group(1))
        if verdict is not None:
            return CompletionJudgeResult(verdict, "", "")

    logger.warning("CompletionJudge: no usable verdict in response, failing open as DONE")
    return CompletionJudgeResult(CompletionVerdict.DONE, "judge parse failure (fail-open)", "")


async def judge_completion(
    task_text: str,
    last_response: str,
    evidence_summary: str | None = None,
    max_chars: int | None = None,
    acceptance: list[str] | None = None,
) -> CompletionJudgeResult:
    """Judge whether a subagent run is complete.

    Fail-open: any error (model failure, unparseable output) degrades to DONE so
    the judge can never trap a subagent in a goal loop. ``max_chars`` follows
    the run's serving-model output budget; ``None`` keeps the inline default.
    ``acceptance`` are the task's normative clauses, shown to the judge so it
    can distinguish aligned work from drift.
    """
    prompt = _build_completion_prompt(
        task_text,
        _clip_response_for_judge(last_response or "", max_chars or _MAX_RESPONSE_CHARS),
        evidence_summary,
        acceptance,
    )
    try:
        llm = build_auxiliary_llm(temperature=0)
        response = await llm.ainvoke(
            [
                {"role": "system", "content": COMPLETION_JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ]
        )
        raw = response.content if hasattr(response, "content") else str(response)
        return _parse_completion_response(str(raw))
    except Exception as exc:  # noqa: BLE001 - the fail-open boundary of this judge
        logger.warning("CompletionJudge failed, failing open as DONE: {}", exc)
        return CompletionJudgeResult(CompletionVerdict.DONE, f"judge error (fail-open): {exc}", "")
