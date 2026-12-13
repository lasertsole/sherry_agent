"""Auxiliary-LLM judge for whether experience reuse was reasonable.

Deterministic signals (which skills were loaded, PTC prefill ok/fallback, LDW
replay/degrade) are facts; whether that reuse was *appropriate* needs judgement:

* ``missed``        — a relevant learned experience existed but was not consulted;
* ``inappropriate``— an experience was reused for a task it does not cover;
* ``rigid``         — reused wholesale where the procedure clearly needed adaptation
                      (the outcome is the tell: no F2P gain / extra turns / retries);
* ``appropriate`` / ``not_needed``.

Only called when a learned experience existed or was used (the eval side gates
it). Fail-open: an unavailable judge yields ``verdict: "unknown"``, never a task
failure.
"""

from __future__ import annotations

import asyncio
from typing import Any

_MAX_CONTEXT = 12_000
_JUDGE_TIMEOUT_S = 120.0
_VERDICTS = {"appropriate", "missed", "inappropriate", "rigid", "not_needed", "unknown"}

REUSE_PROMPT = """\
You judge whether an autonomous coding agent reused its learned experience well.

Learned experience = auto-extracted skills, PTC replay scripts and LDW workflow
scripts from earlier runs. Builtin/preset skills are NOT learned experience;
ignore them.

=== TASK ===
{task}

=== ACCEPTANCE CHECKLIST ===
{checklist}

=== AVAILABLE LEARNED EXPERIENCE ===
{available}

=== EXPERIENCE THAT WAS USED / ATTEMPTED ===
{used}

=== OUTCOME ===
{outcome}

Return STRICT JSON only:
{{
  "skills": {{"verdict": "appropriate|missed|inappropriate|rigid|not_needed|unknown", "reasons": ["..."]}},
  "ptc":    {{"verdict": "...", "reasons": ["..."]}},
  "ldw":    {{"verdict": "...", "reasons": ["..."]}}
}}

Rules:
- missed: a relevant learned experience existed but was never loaded/used.
- inappropriate: an experience was used although it does not cover this task.
- rigid: reused verbatim where the procedure needed adaptation (evidence: the
  outcome did not improve / extra turns / retries / fallbacks).
- not_needed: no learned experience applied to this task.
- appropriate: the used experience matched the task and helped.
Cite only facts in the material above.
"""


def applicable(experience: dict[str, Any]) -> bool:
    """True when any learned experience existed or was used."""
    skills = experience.get("skills") or {}
    if skills.get("available") or skills.get("loaded") or skills.get("produced"):
        return True
    ptc = experience.get("ptc") or {}
    ldw = experience.get("ldw") or {}
    return bool(ptc.get("events") or ldw.get("events"))


def _render_available(experience: dict[str, Any]) -> str:
    skills = experience.get("skills") or {}
    lines = ["Skills (learned): " + (", ".join(skills.get("available") or []) or "(none)")]
    if skills.get("produced"):
        lines.append("Skills produced this run: " + ", ".join(skills.get("produced") or []))
    ptc = experience.get("ptc") or {}
    lines.append(
        "PTC: enabled={} compiled={} prefilled={} failed={}".format(
            ptc.get("enabled"),
            ptc.get("by_action", {}).get("compile", 0),
            ptc.get("by_action", {}).get("prefill", 0),
            ptc.get("failed", 0),
        )
    )
    ldw = experience.get("ldw") or {}
    lines.append(
        "LDW: enabled={} events={} statuses={}".format(
            ldw.get("enabled"),
            ldw.get("events"),
            ldw.get("by_action", {}),
        )
    )
    return "\n".join(lines)


def _render_used(experience: dict[str, Any]) -> str:
    skills = experience.get("skills") or {}
    lines = ["Loaded skills: " + (", ".join(skills.get("loaded") or []) or "(none)")]
    for system in ("ptc", "ldw"):
        data = experience.get(system) or {}
        reasons = data.get("reasons") or []
        if reasons:
            lines.append(f"{system.upper()} failures: " + "; ".join(reasons))
        actions = data.get("by_action") or {}
        if actions:
            lines.append(
                f"{system.upper()} actions: " + ", ".join(f"{k}={v}" for k, v in actions.items())
            )
    return "\n".join(lines)


def _parse(raw: str) -> dict[str, Any]:
    import json_repair

    data = json_repair.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("judge returned a non-object")
    result: dict[str, Any] = {}
    for system in ("skills", "ptc", "ldw"):
        row = data.get(system)
        if not isinstance(row, dict):
            result[system] = {"verdict": "unknown", "reasons": ["missing judgement"]}
            continue
        verdict = str(row.get("verdict") or "").strip().lower()
        if verdict not in _VERDICTS:
            verdict = "unknown"
        reasons = row.get("reasons")
        if not isinstance(reasons, list):
            reasons = [str(reasons)] if reasons else []
        result[system] = {
            "verdict": verdict,
            "reasons": [str(reason)[:300] for reason in reasons[:5]],
        }
    return result


async def judge_reuse(
    *,
    task: str,
    checklist: list[str],
    experience: dict[str, Any],
    outcome: dict[str, Any],
    timeout: float = _JUDGE_TIMEOUT_S,
) -> dict[str, Any]:
    """Judge skill/PTC/LDW reuse; fail-open to ``unknown`` per system."""
    import json

    from models import build_auxiliary_llm

    prompt = REUSE_PROMPT.format(
        task=str(task)[:_MAX_CONTEXT],
        checklist="\n".join(f"- {item}" for item in checklist[:20]) or "(none)",
        available=_render_available(experience),
        used=_render_used(experience),
        outcome=json.dumps(outcome, ensure_ascii=False, default=str)[:4000],
    )
    llm = build_auxiliary_llm()
    last_error = ""
    for _attempt in range(2):
        try:
            response = await asyncio.wait_for(llm.ainvoke(prompt), timeout=timeout)
            raw = getattr(response, "content", "")
            parsed = _parse(raw if isinstance(raw, str) else str(raw))
            return {"applicable": True, "error": "", **parsed}
        except Exception as exc:  # noqa: BLE001 - judge failure is recorded, never fatal
            last_error = f"{type(exc).__name__}: {exc}"
    unknown = {"verdict": "unknown", "reasons": [f"judge failed: {last_error}"]}
    return {
        "applicable": True,
        "error": last_error,
        "skills": dict(unknown),
        "ptc": dict(unknown),
        "ldw": dict(unknown),
    }


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Count verdicts across tasks' reuse judgements."""
    counts: dict[str, dict[str, int]] = {"skills": {}, "ptc": {}, "ldw": {}}
    applicable = 0
    for diagnostics in rows:
        reuse = diagnostics.get("reuse") or {}
        if not reuse.get("applicable"):
            continue
        applicable += 1
        for system in ("skills", "ptc", "ldw"):
            verdict = str((reuse.get(system) or {}).get("verdict") or "unknown")
            counts[system][verdict] = counts[system].get(verdict, 0) + 1
    return {"applicable_tasks": applicable, "verdicts": counts}


__all__ = ["applicable", "judge_reuse", "summary"]
