"""Completion judge for subagent runs: deterministic facts + LLM semantics.

This judge replaces the old StepJudge. It evaluates every spawned subagent
BEFORE ``complete_subagent_run()`` finalizes it, using:

- deterministic handoff fact checks (shadow git + trajectory) produced by
  ``agent.tools.taskflow.evidence_collector.verify_step_evidence``;
- the step's validation criteria when present;
- an auxiliary LLM at temperature 0 for the semantic verdict.

A hard factual contradiction yields FAILED with reusable feedback. Model and
parse failures still fail open to DONE so a judge outage cannot trap a child in
the goal loop.
"""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Any, NamedTuple

import json_repair
from loguru import logger

from models import build_auxiliary_llm as _build_auxiliary_llm_default

from pub.func.message.text_limits import MAX_INLINE_TEXT_CHARS

# Keep the module-level name so tests can patch either this symbol or the one
# on ``models``. Resolve it at call time: conftest stubs installed after this
# module was first imported must not fall through to the real local model.
build_auxiliary_llm = _build_auxiliary_llm_default


def _resolve_auxiliary_llm_factory():
    """Return the active auxiliary-LLM factory, honouring late monkeypatches."""
    from models import build_auxiliary_llm as models_factory

    if build_auxiliary_llm is not _build_auxiliary_llm_default:
        return build_auxiliary_llm
    return models_factory


class CompletionVerdict(StrEnum):
    """Judge verdict for a subagent run."""

    DONE = "done"
    CONTINUE = "continue"
    DRIFTED = "drifted"
    #: A deterministic fact check contradicted the handoff. TaskFlow resume
    #: turns this into a retried step instead of a penalty-free success.
    FAILED = "failed"


class CompletionJudgeResult(NamedTuple):
    """A completion verdict plus its rationale and per-verdict guidance."""

    verdict: CompletionVerdict
    reason: str
    continuation_prompt: str
    # Only populated on DRIFTED: a one-paragraph directive that refocuses the
    # subagent on the original task and its acceptance criteria.
    drift_correction: str = ""
    # Populated on FAILED: deterministic facts TaskFlow can feed to a retry.
    feedback: str = ""


COMPLETION_JUDGE_SYSTEM_PROMPT = """\
You are a strict judge evaluating whether an autonomous subagent has \
completed its assigned task. You receive:

1. The task description (what was asked of the subagent)
2. The subagent's most recent response (a JSON object with status/summary/handoff, or legacy prose)
3. The handoff's self-reported steps and the deterministic verification results
4. Validation criteria when the step declared them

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
- Boundary evidence missing: when the task or validation criteria explicitly \
  involve a boundary — a restricted/partial enabled configuration (for example \
  only one test enabled), ordering or scope-end interaction, specific-vs-blanket \
  precedence or counter/state classification, or default/empty/fallback input — \
  and the handoff/verification shows no targeted test or command output for it, \
  return CONTINUE with a continuation_prompt naming the missing boundary. For \
  classification rules, require the handoff to distinguish an explicit selector/set \
  from the blanket/default case under a restricted configuration, and to follow the \
  task's literal wording rather than an unstated promotion rule. For paired \
  begin/end or indentation auto-close scopes, require evidence that an opening \
  inside a multi-line construct covers its next physical line (even a \
  less-indented closing/grouping line of the same statement) without auto-closing \
  the new scope on that activation line, and that auto-close only applies at \
  logical-line boundaries. Do not return \
  CONTINUE for ordinary tasks merely because extra tests were not run

DRIFTED — the recent work is UNRELATED to the original task:
- The agent is working on something that does not serve the original task
- The agent has veered off into refactoring/fixing unrelated code
- Preparatory work (reading files, understanding code) is ALIGNED, not DRIFTED
- When validation criteria are shown, compare against them explicitly

Do NOT return FAILED: hard factual contradictions are decided deterministically
before you are called. Weigh advisory gaps yourself, but never claim a missing
verification was present.

Reply ONLY with a single JSON object on one line:
{"verdict": "done", "reason": "<one sentence>"}
{"verdict": "continue", "reason": "<one sentence>", "continuation_prompt": "<one paragraph: what the subagent should do next>"}
{"verdict": "drifted", "reason": "<one sentence>", "drift_correction": "<one paragraph: tell the subagent to refocus on the original task>"}
"""

_VERDICT_PATTERN = re.compile(
    r'"(?:verdict)"\s*:\s*"(done|continue|drifted|failed)"', re.IGNORECASE
)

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
    verification: dict | None = None,
    criteria: list[str] | None = None,
    acceptance: list[str] | None = None,
) -> str:
    """Build the user prompt for the completion judge."""
    from agent.tools.taskflow.evidence_collector import format_verification_for_prompt

    parts = [f"## Task\n{task_text}", f"## Subagent Response\n{last_response}"]
    if criteria:
        items = "\n".join(f"{i + 1}. {item}" for i, item in enumerate(criteria))
        parts.append(f"## Validation Criteria\n{items}")
    if acceptance:
        items = "\n".join(f"{i + 1}. {item}" for i, item in enumerate(acceptance))
        parts.append(f"## Acceptance Criteria (assess alignment)\n{items}")
    parts.append(format_verification_for_prompt(verification))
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
                verdict,
                str(data.get("reason") or ""),
                continuation,
                drift_correction,
                str(data.get("feedback") or "") if verdict is CompletionVerdict.FAILED else "",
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
    max_chars: int | None = None,
    verification: dict | None = None,
    criteria: list[str] | None = None,
    acceptance: list[str] | None = None,
) -> CompletionJudgeResult:
    """Judge whether a subagent run is complete.

    Hard contradictions from ``verification`` are decided before the LLM call:
    they produce FAILED with feedback for TaskFlow's retry path. Soft gaps are
    shown to the model as advisory context. Model/parse failures fail open to
    DONE so a judge outage cannot trap a child in the goal loop.
    """
    hard_failures = list((verification or {}).get("hard_failures") or [])
    if hard_failures:
        feedback = "Handoff contradicts verified facts:\n" + "\n".join(
            f"- {failure}" for failure in hard_failures
        )
        return CompletionJudgeResult(
            CompletionVerdict.FAILED,
            "handoff fact check failed",
            "",
            "",
            feedback,
        )

    prompt = _build_completion_prompt(
        task_text,
        _clip_response_for_judge(last_response or "", max_chars or _MAX_RESPONSE_CHARS),
        verification,
        criteria,
        acceptance,
    )
    try:
        llm = _resolve_auxiliary_llm_factory()(temperature=0)
        response = await llm.ainvoke(
            [
                {"role": "system", "content": COMPLETION_JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ]
        )
        raw = response.content if hasattr(response, "content") else str(response)
        result = _parse_completion_response(str(raw))
        # Defensive: the model prompt forbids FAILED, but a repaired response
        # could still emit it. Only deterministic checks may issue FAILED.
        if result.verdict is CompletionVerdict.FAILED:
            return result._replace(
                verdict=CompletionVerdict.DONE, reason="judge ignored FAILED ban"
            )
        return result
    except Exception as exc:  # noqa: BLE001 - the fail-open boundary of this judge
        logger.warning("CompletionJudge failed, failing open as DONE: {}", exc)
        return CompletionJudgeResult(CompletionVerdict.DONE, f"judge error (fail-open): {exc}", "")
