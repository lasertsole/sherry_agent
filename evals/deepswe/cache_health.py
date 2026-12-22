"""Per-task prompt-cache health from the sandbox MesMemory store.

DeepSWE runs report a per-turn cache hit rate (``cache_read_tokens /
input_tokens``). Two different things move that number:

* **dilution** — a large block was appended at the end of the transcript
  (taskflow board, todo block, subagent completion, continuation directive).
  The cached prefix is intact: this turn's ``cache_read_tokens`` is about the
  previous turn's whole prompt, so only the divisor grew. Not a regression.
* **prefix loss** — ``cache_read_tokens`` fell below the previous prompt size,
  so the provider stopped matching part of the prefix. That is the expensive
  event: every token after the divergence is re-billed at full price.

Compression is the designed cause of prefix loss, but it is not the only one.
This module separates the two and, for non-compression losses, records whether
the turn carried injected reminder/notice cargo (the continuation-turn shape)
or nothing observable at all.

The suite calls :func:`analyze` once per task. It is read-only and best-effort:
a missing DB/column returns ``{"available": False, "reason": ...}`` instead of
failing a run.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

#: A previous prompt this small says nothing about cache behaviour (first turns
#: legitimately start uncached).
_MIN_PREV_INPUT = 8_000
#: Below this share of the previous prompt, the prefix was really rewritten.
_PREFIX_KEPT_MIN = 0.85
#: A rate drop this large with an intact prefix is dilution worth reporting.
_DILUTION_RATE_DELTA = 0.05
#: A non-compression prefix break whose hit-rate drop exceeds this share is a
#: cliff: the expensive, unexpected cache loss worth flagging.
_CLIFF_RATE_DROP = 0.10
#: Input falling below this share of the previous prompt means content was
#: removed (compaction or tool-result/truncation pruning) — the designed
#: compression cause even when no DB compaction marker was written.
_INPUT_SHRINK_MAX = 0.95
#: The summary message injected by the product's compaction path.
_COMPACTION_MARKER = "[CONTEXT COMPACTION"
#: Injected reminder/notice/directive carriers (current + legacy origins).
#: Any of these appended at the turn boundary can shift the prompt text.
_INJECTION_ORIGINS = frozenset(
    {
        # reminder_catalog sources
        "plan_mode_block",
        "todo_block",
        "taskflow_status",
        "taskflow_stall",
        "background_tasks",
        "boulder_status",
        "continuity_context",
        "project_dir_notice",
        "project_instructions",
        "lsp_diagnostics",
        "memory_recall",
        "skill_review_notice",
        "current_time",
        "worktree_drift",
        # continuation / routing / effective notices
        "todo_continuation",
        "task_intent",
        "task_intent_router",
        "execution_advisor",
        "quality_gate",
        "subagent_completion",
        "git_head",
        "background_task",
        "workspace_notice",
        "superagent",
        "cron",
    }
)
#: Content markers carried by injected continuation directives (current +
#: legacy wording).
_INJECTION_TEXT_MARKERS = ("TODO CONTINUATION", "PLAN CONTINUATION")


def _has_columns(con: sqlite3.Connection, table: str, wanted: set[str]) -> bool:
    cols = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    return wanted <= cols


def _window(
    con: sqlite3.Connection, session_id: str, after: int, upto: int
) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT turn_num, role, origin, content, compacted, compaction_checkpoint_id "
        "FROM messages WHERE session_id = ? AND turn_num > ? AND turn_num <= ?",
        (session_id, after, upto),
    ).fetchall()
    return [
        {
            "turn": int(row[0]),
            "role": str(row[1] or ""),
            "origin": str(row[2] or ""),
            "content": str(row[3] or ""),
            "compacted": bool(row[4]),
            "checkpoint": row[5],
        }
        for row in rows
    ]


def _compacted_between(con: sqlite3.Connection, session_id: str, after: int, upto: int) -> bool:
    """Whether a compaction marker sits in the break's turn range.

    Markers from much older compactions must not keep attributing every later
    break, so the range starts at the previous turn (a compaction applied
    between the two calls marks rows at/before the boundary turn).
    """
    row = con.execute(
        "SELECT 1 FROM messages WHERE session_id = ? AND turn_num >= ? "
        "AND turn_num <= ? AND (compacted = 1 OR compaction_checkpoint_id IS NOT NULL) LIMIT 1",
        (session_id, after, upto),
    ).fetchone()
    return row is not None


def _cause(
    rows: list[dict[str, Any]],
    *,
    compacted: bool,
    input_before: int,
    input_after: int,
) -> str:
    """``compression`` / ``injection`` / ``unexplained`` for a break window."""
    if compacted:
        return "compression"
    if input_before > 0 and input_after < input_before * _INPUT_SHRINK_MAX:
        return "compression"
    if any(_COMPACTION_MARKER in row["content"] for row in rows):
        return "compression"
    for row in rows:
        if row["origin"] in _INJECTION_ORIGINS:
            return "injection"
        if any(marker in row["content"] for marker in _INJECTION_TEXT_MARKERS):
            return "injection"
    return "unexplained"


def analyze(db_path: str | Path, session_id: str) -> dict[str, Any]:
    """Per-turn cache series + classified drops for one eval session."""
    path = Path(db_path)
    if not path.is_file():
        return {"available": False, "reason": "no sandbox MesMemory DB"}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return {"available": False, "reason": f"open failed: {exc}"}
    try:
        if not _has_columns(
            con, "messages", {"session_id", "role", "turn_num", "input_tokens", "cache_read_tokens"}
        ):
            return {"available": False, "reason": "messages lacks token columns"}
        rows = con.execute(
            "SELECT turn_num, input_tokens, cache_read_tokens, ts_ms FROM messages "
            "WHERE session_id = ? AND role = 'ai' ORDER BY ts_ms, id",
            (session_id,),
        ).fetchall()
        series = [
            {
                "turn": int(turn),
                "rate": float(cache) / float(inp),
                "input": int(inp),
                "cache": int(cache),
                "ts": int(ts or 0),
            }
            for turn, inp, cache, ts in rows
            if inp and cache is not None and int(inp) > 0
        ]
        breaks: list[dict[str, Any]] = []
        dilution = 0
        for prev, cur in zip(series, series[1:], strict=False):
            if prev["input"] < _MIN_PREV_INPUT:
                continue
            prefix_kept = cur["cache"] / prev["input"]
            rate_drop = prev["rate"] - cur["rate"]
            if prefix_kept < _PREFIX_KEPT_MIN:
                breaks.append(
                    {
                        "prev_turn": prev["turn"],
                        "turn": cur["turn"],
                        "rate_before": round(prev["rate"], 4),
                        "rate_after": round(cur["rate"], 4),
                        "prefix_kept": round(prefix_kept, 4),
                        "input_before": prev["input"],
                        "input_after": cur["input"],
                        "cause": _cause(
                            _window(con, session_id, prev["turn"], cur["turn"]),
                            compacted=_compacted_between(
                                con, session_id, prev["turn"], cur["turn"]
                            ),
                            input_before=prev["input"],
                            input_after=cur["input"],
                        ),
                    }
                )
            elif rate_drop >= _DILUTION_RATE_DELTA:
                dilution += 1
    finally:
        con.close()

    by_cause = {"compression": 0, "injection": 0, "unexplained": 0}
    for item in breaks:
        by_cause[item["cause"]] = by_cause.get(item["cause"], 0) + 1
    largest = max(
        breaks,
        key=lambda item: item["input_before"] * (1 - item["prefix_kept"]),
        default=None,
    )
    # Warmup exclusion: the first call has no prefix to reuse, and a turn whose
    # previous prompt was below _MIN_PREV_INPUT says nothing about caching.
    warm = [
        cur["rate"]
        for prev, cur in zip(series, series[1:], strict=False)
        if prev["input"] >= _MIN_PREV_INPUT
    ]
    min_rate = min(warm) if warm else (series[0]["rate"] if series else 0.0)
    # Cliffs are the subset of prefix breaks that are both expensive (>10 point
    # hit-rate drop) and not the designed compression cause. Filter the full
    # breaks list before truncation so a late cliff is never dropped.
    cliffs = [
        {
            "prev_turn": item["prev_turn"],
            "turn": item["turn"],
            "rate_before": item["rate_before"],
            "rate_after": item["rate_after"],
            "rate_drop": round(item["rate_before"] - item["rate_after"], 4),
            "prefix_kept": item["prefix_kept"],
            "input_before": item["input_before"],
            "input_after": item["input_after"],
            "cause": item["cause"],
        }
        for item in breaks
        if (item["rate_before"] - item["rate_after"]) > _CLIFF_RATE_DROP
        and item["cause"] != "compression"
    ]
    return {
        "available": True,
        "turns": len(series),
        "min_rate": round(min_rate, 4),
        "last_rate": round(series[-1]["rate"], 4) if series else None,
        "prefix_breaks": len(breaks),
        "compression_breaks": by_cause["compression"],
        "injection_breaks": by_cause["injection"],
        "unexplained_breaks": by_cause["unexplained"],
        "dilution_drops": dilution,
        "largest_break": largest,
        "breaks": breaks[:20],
        "cliffs": cliffs,
        "cliff_count": len(cliffs),
        "largest_cliff": max(cliffs, key=lambda item: item["rate_drop"], default=None),
    }


def analyze_by_agent(
    db_path: str | Path,
    main_session_id: str,
    subagent_session_ids: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Run cache health analysis separately for the main agent and each subagent.

    Returns ``{"main": <health>, "subagent_0": <health>, ...}``. Each entry uses
    the same plain-dict shape as :func:`analyze` and is independently fail-open.
    """
    results: dict[str, dict[str, Any]] = {"main": analyze(db_path, main_session_id)}
    for index, sid in enumerate(subagent_session_ids or []):
        results[f"subagent_{index}"] = analyze(db_path, sid)
    return results


def summary_line(health: dict[str, Any]) -> str:
    """One-line log form for the suite's per-task line."""
    if not health.get("available"):
        return f"cache: unavailable ({health.get('reason', '')})"
    base = (
        f"cache: min_rate={health['min_rate']:.3f} "
        f"prefix_breaks={health['prefix_breaks']} "
        f"(compression={health['compression_breaks']} "
        f"injection={health['injection_breaks']} "
        f"unexplained={health['unexplained_breaks']}) "
        f"dilution={health['dilution_drops']}"
    )
    cliffs = health.get("cliffs") or []
    if cliffs:
        lc = health.get("largest_cliff") or {}
        base += (
            f" CLIFFS={len(cliffs)}"
            f" (largest: {lc.get('rate_before', 0):.0%}->{lc.get('rate_after', 0):.0%}"
            f" drop={lc.get('rate_drop', 0):.0%} turn={lc.get('turn', '?')}"
            f" cause={lc.get('cause', '?')})"
        )
    return base


__all__ = ["analyze", "analyze_by_agent", "summary_line"]
