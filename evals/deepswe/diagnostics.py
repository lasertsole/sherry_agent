"""One per-task DeepSWE diagnostics block: cache, turns, tools, search, gates, experience.

Sources are deliberately layered:
* prefix cache            -> ``cache_health`` (MesMemory usage rows)
* tools / exploration     -> the SafeToolNode tool-call ledger (main + descendants)
* turns                   -> the model-call observer on the same ledger
* search (rg/grep)        -> terminal args in the tool ledger
* gates / PTC / LDW       -> ``RECORD_TRAJECTORY_EVENT`` events (gate/experience)
* completion judge        -> the subagent registry records (no event needed)

Everything is best-effort: a missing ledger/registry yields ``available=False``
and a ``limits`` entry instead of failing the task.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from config.features import LDW, PTC
from evals.shared.event_ledger import current as current_events
from evals.shared.tool_ledger import current as current_tools

_OPERATORS = {"&&", "||", ";", "\n", "|"}
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _descendant_records(main_session_id: str) -> list[Any]:
    try:
        from agent.tools.subagent.registry.queries import list_descendant_runs
        from agent.tools.subagent.registry.session_keys import denormalize_session_key

        return list_descendant_runs(denormalize_session_key(main_session_id))
    except Exception:  # noqa: BLE001 - registry is in-process; diagnostics never fails
        return []


def _search_counts(calls: list[dict[str, Any]]) -> tuple[int, int, int]:
    """``(rg_segments, grep_segments, pipe_grep_segments)`` from executed terminal args.

    Middleware-refused calls (the grep gate returns an error ToolMessage before
    execution) are still observed by SafeToolNode with ``error=True``; counting
    them as grep segments double-counts the gate's ``grep_blocks`` metric and
    reports grep usage that never ran.
    """
    rg = grep = pipe = 0
    for call in calls:
        if str(call.get("tool_name") or "") != "terminal":
            continue
        if call.get("error"):
            continue
        args = call.get("args") or {}
        raw = args.get("commands") or args.get("command") or ""
        commands = [raw] if isinstance(raw, str) else list(raw or [])
        for command in commands:
            parts = re.split(r"(\|\||&&|;|\n|\|)", str(command))
            previous_op = ""
            for part in parts:
                if part in _OPERATORS:
                    previous_op = part
                    continue
                words = [word for word in part.strip().split() if word]
                index = 0
                while index < len(words) and _ENV_ASSIGN_RE.match(words[index]):
                    index += 1
                head = words[index] if index < len(words) else ""
                if head == "rg":
                    rg += 1
                elif head in {"grep", "egrep", "fgrep"}:
                    if previous_op == "|":
                        pipe += 1
                    else:
                        grep += 1
                previous_op = ""
    return rg, grep, pipe


def _skill_names(calls: list[dict[str, Any]]) -> list[str]:
    names: set[str] = set()
    for call in calls:
        if str(call.get("tool_name") or "") not in {"skill_view", "skill_list"}:
            continue
        name = str((call.get("args") or {}).get("name") or "").strip()
        if name:
            names.add(name)
    return sorted(names)


def _event_rollup(events: list[dict[str, Any]], *, kind: str) -> dict[str, Any]:
    by_gate: dict[str, dict[str, Any]] = {}
    for event in events:
        if str(event.get("kind") or "") != kind:
            continue
        payload = event.get("payload") or {}
        gate = str(payload.get("gate") or payload.get("system") or "")
        if not gate:
            continue
        row = by_gate.setdefault(
            gate,
            {"attempts": 0, "passed": 0, "failed": 0, "reasons": [], "details": []},
        )
        row["attempts"] += 1
        if payload.get("passed"):
            row["passed"] += 1
        else:
            row["failed"] += 1
        reason = str(payload.get("reason") or "")
        if reason and reason not in row["reasons"]:
            row["reasons"] = [*row["reasons"][:4], reason]
        row["details"].append(payload)
    for row in by_gate.values():
        row["details"] = row["details"][:20]
    return by_gate


def _completion_judgements(records: list[Any]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    reasons: list[str] = []
    for run in records:
        completion = getattr(run, "completion", None)
        verdict = str(getattr(completion, "judge_verdict", "") or "").strip().lower()
        if not verdict:
            continue
        counts[verdict] += 1
        feedback = str(getattr(completion, "judge_feedback", "") or "")
        if feedback:
            reasons.append(feedback[:300])
    return {
        "judged": sum(counts.values()),
        "by_verdict": dict(counts),
        "reasons": reasons[:10],
    }


def _experience(
    *,
    session_id: str,
    calls: list[dict[str, Any]],
    events: list[dict[str, Any]],
    extraction: dict[str, Any],
    skills_before: list[str],
    skills_after: list[str],
) -> dict[str, Any]:
    experience_events = [event for event in events if str(event.get("kind") or "") == "experience"]
    by_system: dict[str, list[dict[str, Any]]] = {"ptc": [], "ldw": []}
    for event in experience_events:
        payload = event.get("payload") or {}
        system = str(payload.get("system") or "")
        if system in by_system:
            by_system[system].append(payload)

    def _rollup(rows: list[dict[str, Any]], actions: set[str]) -> dict[str, Any]:
        selected = [row for row in rows if str(row.get("action") or "") in actions]
        return {
            "events": len(selected),
            "ok": sum(1 for row in selected if row.get("ok")),
            "failed": sum(1 for row in selected if not row.get("ok")),
            "by_action": dict(Counter(str(row.get("action") or "") for row in selected)),
            "reasons": [
                str(row.get("reason") or "")
                for row in selected
                if not row.get("ok") and row.get("reason")
            ][:10],
        }

    ptc = _rollup(by_system["ptc"], {"compile", "prefill"})
    ldw = _rollup(by_system["ldw"], {"compile", "replay"})
    return {
        "skills": {
            "available": skills_before,
            "available_after": skills_after,
            "loaded": _skill_names(calls),
            "produced": list(extraction.get("produced_paths") or []),
            "outcome": str(extraction.get("outcome") or ""),
            "produced_flag": bool(extraction.get("produced")),
        },
        "ptc": {
            "enabled": bool(PTC["ptc_prefill_enabled"]),
            **ptc,
        },
        "ldw": {
            "enabled": bool(LDW["enabled"]),
            "min_replays": int(LDW["min_replays"]),
            **ldw,
        },
    }


def _join_child_session_key(flow_id: str, step_id: str) -> str:
    """Resolve a join step's dispatched child key from TaskFlow state (best-effort)."""
    if not flow_id or not step_id:
        return ""
    try:
        from agent.tools.taskflow.registry import store_sqlite

        flow = store_sqlite.get_flow_by_id_sync(flow_id)
        if not isinstance(flow, dict):
            return ""
        for step in list(((flow.get("state") or {}).get("steps")) or []):
            if isinstance(step, dict) and str(step.get("step_id") or "") == step_id:
                return str(step.get("child_session_key") or "")
    except Exception:  # noqa: BLE001 - diagnostics never fails
        return ""
    return ""


def _first_model_usage_payload(event_ledger: Any, session_id: str) -> dict[str, Any]:
    """First-call token/cache event for one child session, when recorded."""
    if event_ledger is None or not session_id:
        return {}
    try:
        events = event_ledger.snapshot(session_id)
    except Exception:  # noqa: BLE001 - observability only
        return {}
    for event in events:
        if str(event.get("kind") or "") == "first_model_usage":
            payload = event.get("payload") or {}
            if isinstance(payload, dict):
                return dict(payload)
    return {}


def _join_handoff_diagnostics(
    all_events: list[dict[str, Any]],
    *,
    event_ledger: Any,
    exploration_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """Phase-1 join handoff observations: sizes, upstream delivery, first-turn cost."""
    raw_events = [event for event in all_events if str(event.get("kind") or "") == "join_handoff"]
    if not raw_events:
        return {
            "events": 0,
            "join_steps": 0,
            "handoff_applied": 0,
            "upstream_results_received": 0,
            "upstream_chars_total": 0,
            "upstream_tokens_total": 0,
            "deps_with_results_total": 0,
            "deps_missing_results_total": 0,
            "records": [],
        }

    by_step: dict[tuple[str, str], tuple[float, int, dict[str, Any]]] = {}
    for index, event in enumerate(raw_events):
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        flow_id = str(payload.get("flow_id") or "")
        step_id = str(payload.get("step_id") or "")
        key = (flow_id, step_id)
        ts = float(event.get("ts") or 0.0)
        prior = by_step.get(key)
        attempts = (prior[1] if prior else 0) + 1
        if prior is None or ts >= prior[0]:
            by_step[key] = (ts, attempts, payload)
        else:
            by_step[key] = (prior[0], attempts, prior[2])

    sub_exploration = {
        str(item.get("session_id") or ""): item
        for item in ((exploration_result or {}).get("subagents") or [])
        if isinstance(item, dict) and item.get("session_id")
    }

    records: list[dict[str, Any]] = []
    for (flow_id, step_id), (_ts, attempts, payload) in by_step.items():
        child_key = _join_child_session_key(flow_id, step_id)
        exploration = sub_exploration.get(child_key) or {}
        first_edit = exploration.get("first_edit")
        first_edit = first_edit if isinstance(first_edit, dict) else {}
        first_usage = _first_model_usage_payload(event_ledger, child_key)
        applied = bool(payload.get("handoff_applied"))
        deps_with_results = int(payload.get("deps_with_results") or 0)
        upstream_chars = int(payload.get("upstream_chars") or 0)
        records.append(
            {
                "flow_id": flow_id,
                "step_id": step_id,
                "child_session_key": child_key,
                "attempts": attempts,
                "auto_join": bool(payload.get("auto_join")),
                "handoff_applied": applied,
                "upstream_results_received": bool(applied and deps_with_results > 0),
                "deps_count": int(payload.get("deps_count") or 0),
                "deps_with_results": deps_with_results,
                "deps_missing_results": int(payload.get("deps_missing_results") or 0),
                "upstream_chars": upstream_chars,
                "upstream_tokens": int(payload.get("upstream_tokens") or 0),
                "task_chars": int(payload.get("task_chars") or 0),
                "task_tokens": int(payload.get("task_tokens") or 0),
                "pre_edit_exploration_calls": first_edit.get("exploration_before"),
                "pre_edit_calls": first_edit.get("calls_before"),
                "first_turn_input_tokens": first_usage.get("input_tokens"),
                "first_turn_output_tokens": first_usage.get("output_tokens"),
                "first_turn_cache_read_tokens": first_usage.get("cache_read_tokens"),
                "first_turn_cache_write_tokens": first_usage.get("cache_write_tokens"),
                "first_turn_cache_miss_tokens": first_usage.get("cache_miss_tokens"),
            }
        )

    return {
        "events": len(raw_events),
        "join_steps": len(records),
        "handoff_applied": sum(1 for row in records if row["handoff_applied"]),
        "upstream_results_received": sum(1 for row in records if row["upstream_results_received"]),
        "upstream_chars_total": sum(row["upstream_chars"] for row in records),
        "upstream_tokens_total": sum(row["upstream_tokens"] for row in records),
        "deps_with_results_total": sum(row["deps_with_results"] for row in records),
        "deps_missing_results_total": sum(row["deps_missing_results"] for row in records),
        "records": records,
    }


def _limits(
    *, cache: dict[str, Any], tools_available: bool, experience: dict[str, Any]
) -> list[str]:
    limits: list[str] = []
    if not cache.get("available"):
        limits.append("cache: MesMemory usage rows unavailable")
    else:
        cliffs = int(cache.get("cliff_count") or 0)
        if cliffs:
            limits.append(f"cache: {cliffs} non-compression prefix-cache cliff(s) flagged")
    if not tools_available:
        limits.append("tools/turns: no tool-call ledger (SafeToolNode observer not installed)")
    if not experience["ptc"]["enabled"]:
        limits.append("ptc: disabled (ptc_prefill_enabled=false unless --skill-eval pins it)")
    if experience["ldw"]["events"] == 0:
        limits.append(
            "ldw: no workflow_replay attempt (reuse is model-triggered; journal/count are per-run)"
        )
    return limits


def analyze(
    session_id: str,
    *,
    cache_health: dict[str, Any] | None,
    exploration_result: dict[str, Any] | None,
    extraction: dict[str, Any] | None,
    orchestration_gate: dict[str, Any] | None,
    continuations: int = 0,
    skills_before: list[str] | None = None,
    skills_after: list[str] | None = None,
) -> dict[str, Any]:
    """Build one task's ``diagnostics`` block (never raises)."""
    tool_ledger = current_tools()
    event_ledger = current_events()
    records = _descendant_records(session_id)
    descendant_ids = [str(getattr(run, "child_session_key", "") or "") for run in records]
    descendant_ids = [sid for sid in descendant_ids if sid]

    main_calls = tool_ledger.snapshot(session_id) if tool_ledger else []
    sub_calls = (
        [call for sid in descendant_ids for call in tool_ledger.snapshot(sid)]
        if tool_ledger
        else []
    )
    all_calls = [*main_calls, *sub_calls]
    events = event_ledger.snapshot(session_id) if event_ledger else []
    sub_events = (
        [event for sid in descendant_ids for event in event_ledger.snapshot(sid)]
        if event_ledger
        else []
    )
    all_events = [*events, *sub_events]

    main_models = tool_ledger.model_calls(session_id) if tool_ledger else None
    sub_models = (
        sum(tool_ledger.model_calls(sid) for sid in descendant_ids) if tool_ledger else None
    )
    turns = {
        "main_model_calls": main_models,
        "subagent_model_calls": sub_models,
        "total_model_calls": (
            (main_models or 0) + (sub_models or 0) if tool_ledger is not None else None
        ),
        "continuations": int(continuations or 0),
        "main_tool_calls": len(main_calls),
        "subagent_tool_calls": len(sub_calls),
    }

    rg, grep, pipe = _search_counts(all_calls)
    blocks = sum(
        1
        for event in all_events
        if (
            str(event.get("kind") or "") == "grep_blocked"
            or (
                str(event.get("kind") or "") == "interception"
                and str((event.get("payload") or {}).get("kind") or "") == "grep_blocked"
            )
        )
    )
    search = {
        "rg_segments": rg,
        "grep_segments": grep,
        "pipe_grep_segments": pipe,
        "search_files_calls": sum(
            1 for call in all_calls if str(call.get("tool_name") or "") == "search_files"
        ),
        "grep_blocks": blocks,
        "rg_share": round(rg / (rg + grep), 4) if rg + grep else None,
    }

    gate_events = _event_rollup(all_events, kind="gate")
    gates = {
        "orchestration": dict(orchestration_gate or {}),
        "by_gate": gate_events,
        "completion_judge": _completion_judgements(records),
    }

    experience = _experience(
        session_id=session_id,
        calls=all_calls,
        events=all_events,
        extraction=dict(extraction or {}),
        skills_before=list(skills_before or []),
        skills_after=list(skills_after or []),
    )
    join_handoff = _join_handoff_diagnostics(
        all_events,
        event_ledger=event_ledger,
        exploration_result=exploration_result,
    )
    tools_available = bool(main_calls or sub_calls)
    return {
        "available": tools_available or bool(all_events),
        "turns": turns,
        "tools": {
            "main": (exploration_result or {}).get("main"),
            "subagents": (exploration_result or {}).get("subagents") or [],
            "aggregate": (exploration_result or {}).get("aggregate"),
        },
        "search": search,
        "gates": gates,
        "experience": experience,
        "join_handoff": join_handoff,
        "limits": _limits(
            cache=dict(cache_health or {}),
            tools_available=tools_available,
            experience=experience,
        ),
    }


def summary_line(diagnostics: dict[str, Any]) -> str:
    """One dense console line for the per-task line."""
    turns = diagnostics.get("turns") or {}
    search = diagnostics.get("search") or {}
    gate_row = diagnostics.get("gates") or {}
    failures = sum(
        int((row or {}).get("failed") or 0) for row in (gate_row.get("by_gate") or {}).values()
    )
    return (
        f"diag: turns={turns.get('total_model_calls')} "
        f"rg={search.get('rg_segments')}/{search.get('grep_segments')} "
        f"gate_failures={failures}"
    )


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Run-level rollup across per-task diagnostics blocks."""
    rows = [result.get("diagnostics") or {} for result in results]
    available = [row for row in rows if row.get("available")]
    total_calls = sum(
        int((row.get("turns") or {}).get("main_tool_calls") or 0)
        + int((row.get("turns") or {}).get("subagent_tool_calls") or 0)
        for row in available
    )
    gate_failures = Counter()
    for row in available:
        for gate, data in (row.get("gates", {}).get("by_gate") or {}).items():
            gate_failures[gate] += int((data or {}).get("failed") or 0)
    return {
        "tasks": len(results),
        "available_tasks": len(available),
        "total_tool_calls": total_calls,
        "rg_segments": sum(
            int((row.get("search") or {}).get("rg_segments") or 0) for row in available
        ),
        "grep_segments": sum(
            int((row.get("search") or {}).get("grep_segments") or 0) for row in available
        ),
        "gate_failures": dict(gate_failures),
        "tasks_with_limits": sum(1 for row in available if row.get("limits")),
    }


__all__ = ["analyze", "summary", "summary_line"]
