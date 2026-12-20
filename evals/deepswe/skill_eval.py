"""Helpers for the DeepSWE skill-extraction evaluation (A/B protocol).

The suite runs a task twice (baseline, then a reuse run with the skills the
baseline extracted) and needs comparable metrics plus an accuracy judgement.
Everything here is pure or best-effort: a missing DB/row yields ``None`` rather
than failing the eval.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from loguru import logger
from typing import Any

from evals.shared.skill_judge import judge_skill, render_skill_files

#: ``skill_*`` tool names count as "the model consulted the skill library".
_SKILL_TOOL_PREFIX = "skill_"


def _skill_name(skill_md: Path) -> str:
    """The skill's frontmatter name, falling back to its directory name."""
    try:
        from skills.loader import parse_frontmatter

        meta = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        name = str(meta.get("name") or "").strip()
        if name:
            return name
    except Exception as exc:  # noqa: BLE001 - telemetry only
        logger.debug("skill_eval: frontmatter read failed for {}: {}", skill_md, exc)
    return skill_md.parent.name


def auto_skill_names(auto_dir: Path) -> list[str]:
    """Every skill name currently under ``<auto_dir>/**/SKILL.md``."""
    if not auto_dir.is_dir():
        return []
    return sorted({_skill_name(path) for path in auto_dir.rglob("SKILL.md")})


def produced_skill_names(produced_paths: list[str], auto_dir: Path) -> list[str]:
    """Names of the SKILL.md files in the extraction's produced-path list."""
    names: list[str] = []
    for relative in produced_paths:
        path = auto_dir / relative
        if path.name != "SKILL.md" or not path.is_file():
            continue
        names.append(_skill_name(path))
    return sorted(set(names))


def session_ai_calls(db_path: Path, session_id: str) -> int | None:
    """Model calls in one session (``role='ai'`` rows in MesMemory)."""
    if not db_path.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ? AND role = 'ai'",
                (session_id,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else None


def attempt_metrics(row: dict[str, Any], db_path: Path) -> dict[str, Any]:
    """The comparable numbers for one attempt (baseline or reuse)."""
    reward = row.get("reward_detail") or {}
    tool_names = row.get("tool_names") or {}
    exploration = row.get("exploration") or {}
    aggregate = exploration.get("aggregate") or {}
    return {
        "session_id": row.get("session_id", ""),
        "ai_calls": session_ai_calls(db_path, str(row.get("session_id") or "")),
        "tool_calls": int(row.get("tool_calls") or 0),
        "tool_names": dict(tool_names),
        "duration_s": float(row.get("duration_s") or 0.0),
        "tokens": dict(row.get("tokens") or {}),
        "resolved": bool(row.get("resolved")),
        "f2p_passed": reward.get("f2p_passed"),
        "f2p_total": reward.get("f2p_total"),
        "exploration_calls": aggregate.get("exploration"),
        "exploration_rate": aggregate.get("exploration_rate"),
        "exploration_share": aggregate.get("exploration_share"),
        "skill_tool_calls": sum(
            int(count)
            for name, count in tool_names.items()
            if str(name).startswith(_SKILL_TOOL_PREFIX)
        ),
    }


def delta(baseline: dict[str, Any], reuse: dict[str, Any]) -> dict[str, Any]:
    """Savings are baseline - reuse (positive = the reuse run did less work)."""

    def _sub(key: str) -> int | float | None:
        left, right = baseline.get(key), reuse.get(key)
        if left is None or right is None:
            return None
        return left - right

    f2p_before, f2p_after = baseline.get("f2p_passed"), reuse.get("f2p_passed")
    rate_before = baseline.get("exploration_rate")
    rate_after = reuse.get("exploration_rate")
    return {
        "turns_saved": _sub("ai_calls"),
        "tool_calls_saved": _sub("tool_calls"),
        "duration_saved": _sub("duration_s"),
        "f2p_passed_delta": (
            (f2p_after - f2p_before)
            if isinstance(f2p_before, int) and isinstance(f2p_after, int)
            else None
        ),
        "exploration_rate_delta": (
            (rate_after - rate_before)
            if isinstance(rate_before, (int, float)) and isinstance(rate_after, (int, float))
            else None
        ),
    }


def skill_in_prompt(session_id: str, names: list[str]) -> bool | None:
    """Whether the reuse session's system prompt (skill index) names the skills."""
    if not session_id or not names:
        return None
    try:
        from agent.middlewares.system_prompt.core import _get_and_reload_system_prompt

        prompt = str(_get_and_reload_system_prompt(session_id) or "")
    except Exception:  # noqa: BLE001 - evidence only
        return None
    if not prompt:
        return None
    return all(name in prompt for name in names)


def render_accuracy_context(
    *,
    instruction: str,
    checklist: list[str],
    baseline: dict[str, Any],
    patch: str,
    reference: str,
) -> str:
    """The judge's "what actually happened" section for one task."""
    reward = baseline.get("reward_detail") or {}
    lines = [
        "=== TASK INSTRUCTION ===",
        instruction[:6000],
        "",
        "=== ACCEPTANCE CHECKLIST ===",
        *[f"- {item}" for item in checklist[:20]],
        "",
        "=== BASELINE OUTCOME ===",
        f"- resolved: {baseline.get('resolved')}",
        f"- reward: {reward}",
        f"- changed paths: {baseline.get('changed_paths')}",
        "",
        "=== BASELINE AGENT REPLY (tail) ===",
        str(baseline.get("reply") or "")[-3000:],
        "",
        "=== BASELINE PATCH (head) ===",
        patch[:8000],
        "",
        "=== REFERENCE SOLUTION (head) ===",
        reference[:6000],
    ]
    return "\n".join(lines)


def reference_solution_text(task_dir: Path, *, cap: int = 6000) -> str:
    """Best-effort text of the task's gold solution directory/file."""
    solution = task_dir / "solution"
    try:
        if solution.is_file():
            return solution.read_text(encoding="utf-8", errors="replace")[:cap]
        if solution.is_dir():
            parts: list[str] = []
            for path in sorted(solution.rglob("*")):
                if not path.is_file() or path.stat().st_size > 200_000:
                    continue
                parts.append(f"--- {path.relative_to(task_dir)} ---")
                parts.append(path.read_text(encoding="utf-8", errors="replace")[:3000])
                if sum(len(part) for part in parts) >= cap:
                    break
            return "\n".join(parts)[:cap]
    except OSError:
        return ""
    return ""


async def judge_accuracy(
    *,
    context: str,
    auto_dir: Path,
    produced_paths: list[str],
) -> dict[str, Any] | None:
    """Judge the produced SKILL.md files; ``None`` when nothing was produced."""
    skill_files = [
        auto_dir / relative
        for relative in produced_paths
        if relative.endswith("SKILL.md") and (auto_dir / relative).is_file()
    ]
    if not skill_files:
        return None
    return await judge_skill(context, render_skill_files(skill_files))


def summary(rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Run-level rollup of the per-task A/B rows."""
    judged = [row["accuracy"] for row in rows.values() if row.get("accuracy")]
    deltas = [row.get("delta") or {} for row in rows.values()]
    turns = [int(value) for item in deltas if isinstance((value := item.get("turns_saved")), int)]
    tools = [
        int(value) for item in deltas if isinstance((value := item.get("tool_calls_saved")), int)
    ]
    return {
        "tasks": len(rows),
        "tasks_with_produced_skills": sum(1 for row in rows.values() if row.get("produced_paths")),
        "tasks_judged": len(judged),
        "mean_quality": (
            round(sum(int(item.get("quality") or 0) for item in judged) / len(judged), 2)
            if judged
            else None
        ),
        "grounded_tasks": sum(1 for item in judged if item.get("grounded_in_run")),
        "reusable_tasks": sum(1 for item in judged if item.get("reusable")),
        "skill_loaded_tasks": sum(1 for row in rows.values() if row.get("skill_loaded") is True),
        "tasks_with_turn_savings": sum(1 for value in turns if value > 0),
        "total_turns_saved": sum(value for value in turns if value > 0),
        "total_tool_calls_saved": sum(value for value in tools if value > 0),
        "tasks_with_f2p_gain": sum(1 for item in deltas if (item.get("f2p_passed_delta") or 0) > 0),
    }


__all__ = [
    "attempt_metrics",
    "auto_skill_names",
    "delta",
    "judge_accuracy",
    "produced_skill_names",
    "reference_solution_text",
    "render_accuracy_context",
    "session_ai_calls",
    "skill_in_prompt",
    "summary",
]
