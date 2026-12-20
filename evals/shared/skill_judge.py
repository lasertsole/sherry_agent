"""Shared auxiliary-LLM judge for an extracted skill.

The rubric and the call/parse shape were extracted from the dedicated
``evals/skill_review`` suite so the DeepSWE skill evaluation scores skills the
same way. The judge is advisory data, never a gate: a judge failure returns a
zero-score record with ``error`` instead of raising.
"""

from __future__ import annotations

import asyncio
from typing import Any

JUDGE_TIMEOUT_S = 180.0
MAX_SKILL_CHARS = 12_000
MAX_CONTEXT_CHARS = 12_000

JUDGE_PROMPT_TEMPLATE = """\
You are an exacting evaluation judge. Decide whether an automated post-plan
skill review produced a GENUINELY USEFUL, REUSABLE skill.

Use ONLY the material below. Do not reward generic advice, and do not assume
anything that is not shown here.

=== RUN CONTEXT (what actually happened) ===
{context}

=== PRODUCED SKILL (SKILL.md content) ===
{skill}

Return STRICT JSON only, with exactly these keys:
{
  "skill_created": true/false,
  "grounded_in_run": true/false,
  "reusable": true/false,
  "quality": <integer 0-10>,
  "reason": "<1-2 sentences citing concrete evidence from the material>"
}

Judging rules:
- skill_created: true only if a non-empty SKILL.md with real, actionable
  instructions was produced.
- grounded_in_run: true only if the skill refers to the specific task, tools,
  findings, or pitfalls from THIS run. Generic boilerplate unrelated to the run
  => false, with quality <= 4.
- reusable: true only if it is a class-level procedure applicable to future
  similar work. A one-off task narrative or a single hardcoded result => false.
- quality: 0 = empty/irrelevant, 6 = solid and grounded, 10 = excellent.
- If no skill was produced: skill_created=false and quality=0.
"""


async def judge_skill(
    context_text: str, skill_text: str, *, timeout: float = JUDGE_TIMEOUT_S
) -> dict[str, Any]:
    """Ask the auxiliary LLM to score one produced skill (2 attempts, never raises)."""
    import json_repair

    from models import build_auxiliary_llm

    prompt = JUDGE_PROMPT_TEMPLATE.replace("{context}", context_text[:MAX_CONTEXT_CHARS]).replace(
        "{skill}", (skill_text or "(no SKILL.md produced)")[:MAX_SKILL_CHARS]
    )
    llm = build_auxiliary_llm()
    last_error = ""
    for attempt in range(1, 3):
        try:
            response = await asyncio.wait_for(llm.ainvoke(prompt), timeout=timeout)
            raw = getattr(response, "content", "")
            if not isinstance(raw, str):
                raw = str(raw)
            parsed = json_repair.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError(f"judge returned {type(parsed).__name__}, expected object")
            return {
                "skill_created": bool(parsed.get("skill_created", False)),
                "grounded_in_run": bool(parsed.get("grounded_in_run", False)),
                "reusable": bool(parsed.get("reusable", False)),
                "quality": int(parsed.get("quality", 0) or 0),
                "reason": str(parsed.get("reason", "")),
                "raw": raw[:4000],
                "attempts": attempt,
            }
        except Exception as exc:  # noqa: BLE001 - a judge failure is a recorded data point
            last_error = f"{type(exc).__name__}: {exc}"
    return {
        "skill_created": False,
        "grounded_in_run": False,
        "reusable": False,
        "quality": 0,
        "reason": f"judge failed after 2 attempts: {last_error}",
        "raw": "",
        "attempts": 2,
        "error": last_error,
    }


def render_skill_files(skill_files: list[Any]) -> str:
    """Join SKILL.md bodies up to the judge's context cap."""
    return "\n\n".join(path.read_text(encoding="utf-8") for path in skill_files)[:MAX_SKILL_CHARS]


__all__ = [
    "JUDGE_PROMPT_TEMPLATE",
    "JUDGE_TIMEOUT_S",
    "MAX_CONTEXT_CHARS",
    "MAX_SKILL_CHARS",
    "judge_skill",
    "render_skill_files",
]
