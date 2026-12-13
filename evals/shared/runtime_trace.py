"""Runtime-trace collection for eval reports (main agent + every subagent).

Runs INSIDE the eval worker process: the subagent registry lives in process
memory there, and the token/iteration counters are dual-written to the shared
state_register DB. The driver (a separate process) cannot see the in-memory
registry, so it only forwards the ``runtime_trace`` block this module produces
into ``report.json``.

Every read is fail-open: a missing counter, an unreadable trajectory DB or a
registry edge case yields an empty/zero value instead of failing the eval.
"""

from __future__ import annotations

from typing import Any

from runtime import StateKey, state_register_mem


def _int_state(session_id: str, key: StateKey, default: int = 0) -> int:
    try:
        return int(state_register_mem.get_state(session_id, key, default) or default)
    except (TypeError, ValueError):
        return default


def _float_state(session_id: str, key: StateKey, default: float = 0.0) -> float:
    try:
        return float(state_register_mem.get_state(session_id, key, default) or default)
    except (TypeError, ValueError):
        return default


async def _read_events(session_id: str, limit: int = 500) -> list[dict[str, Any]]:
    """Trajectory events for a session, or [] when the ledger is unavailable."""
    try:
        from server.service.stream.trajectory import (
            install_trajectory_hooks,
            get_trajectory_store,
        )

        install_trajectory_hooks()
        return await get_trajectory_store().read(session_id, limit=limit)
    except Exception:  # noqa: BLE001 - observability only
        return []


def _tool_frequency_and_compressions(
    events: list[dict[str, Any]],
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """Derive tool call counts and compaction records from trajectory events."""
    tool_frequency: dict[str, int] = {}
    compressions: list[dict[str, Any]] = []
    for event in events:
        kind = event.get("kind")
        payload = event.get("payload") or {}
        if kind == "tool_start":
            name = str(payload.get("tool_name") or "")
            if name:
                tool_frequency[name] = tool_frequency.get(name, 0) + 1
        elif kind == "compact":
            compressions.append(
                {
                    # The real compact payload carries message counts + phase,
                    # not token counts (kept as None for the §2 example shape).
                    "old_tokens": None,
                    "new_tokens": None,
                    "messages_before": payload.get("messages_before"),
                    "messages_after": payload.get("messages_after"),
                    "phase": payload.get("phase"),
                    "reason": payload.get("reason"),
                    "trigger": payload.get("trigger"),
                    "route": payload.get("route"),
                }
            )
    return tool_frequency, compressions


def _interceptions_and_guardrails(
    events: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """Derive {kind: {pattern: count}} for interceptions and guardrails."""
    interceptions: dict[str, dict[str, int]] = {}
    guardrails: dict[str, dict[str, int]] = {}
    for event in events:
        kind = event.get("kind")
        payload = event.get("payload") or {}
        if kind == "interception":
            ik = str(payload.get("kind") or "unknown")
            ip = str(payload.get("matched_pattern") or "unknown")
            bucket = interceptions.setdefault(ik, {})
            bucket[ip] = bucket.get(ip, 0) + 1
        elif kind == "guardrail":
            ga = str(payload.get("action") or "unknown")
            gt = str(payload.get("tool_name") or "unknown")
            bucket = guardrails.setdefault(ga, {})
            bucket[gt] = bucket.get(gt, 0) + 1
    return interceptions, guardrails


async def _agent_trace(session_id: str) -> dict[str, Any]:
    """Collect one agent's trace from state_register + trajectory (fail-open)."""
    input_tokens = _int_state(session_id, StateKey.TOKEN_BUDGET_INPUT_USED)
    output_tokens = _int_state(session_id, StateKey.TOKEN_BUDGET_OUTPUT_USED)
    cache_read = _int_state(session_id, StateKey.TOKEN_BUDGET_CACHE_READ)
    cache_write = _int_state(session_id, StateKey.TOKEN_BUDGET_CACHE_WRITE)
    cost = _float_state(session_id, StateKey.TOKEN_BUDGET_COST)
    iterations = _int_state(session_id, StateKey.ITERATION_BUDGET_USED)

    events = await _read_events(session_id)
    tool_frequency, compressions = _tool_frequency_and_compressions(events)
    interceptions, guardrails = _interceptions_and_guardrails(events)

    return {
        "session_id": session_id,
        "iterations_used": iterations,
        "tokens": {
            "input": input_tokens,
            "output": output_tokens,
            "cache_read": cache_read,
            "cache_write": cache_write,
        },
        "estimated_cost_usd": round(cost, 4),
        "tool_frequency": tool_frequency,
        "compressions": compressions,
        "interceptions": interceptions,
        "guardrail_events": guardrails,
    }


def _merge_counts(target: dict[str, dict[str, int]], source: dict[str, dict[str, int]]) -> None:
    for outer, inner in source.items():
        dst = target.setdefault(outer, {})
        for key, count in inner.items():
            dst[key] = dst.get(key, 0) + count


async def collect_runtime_trace(main_session_id: str) -> dict[str, Any]:
    """Build the full ``runtime_trace`` block for one eval task."""
    main_trace = await _agent_trace(main_session_id)

    subagent_traces: list[dict[str, Any]] = []
    try:
        from agent.tools.subagent.registry.queries import list_descendant_runs
        from agent.tools.subagent.registry.session_keys import denormalize_session_key

        # The registry stores PREFIXED main keys; a bare id returns no children.
        for run in list_descendant_runs(denormalize_session_key(main_session_id)):
            child_key = str(run.child_session_key or "")
            if not child_key:
                continue
            trace = await _agent_trace(child_key)
            role = run.functional_role
            trace["functional_role"] = getattr(role, "value", str(role))
            outcome = run.execution.outcome
            status = getattr(getattr(outcome, "status", None), "value", None)
            trace["outcome"] = str(status or "unknown")
            trace["runtime_s"] = round(float(run.accumulated_runtime_ms or 0) / 1000, 3)
            subagent_traces.append(trace)
    except Exception:  # noqa: BLE001, S110 - registry is in-process; never fail the eval
        pass  # noqa: S110

    all_traces = [main_trace, *subagent_traces]

    merged_tool_freq: dict[str, int] = {}
    total_interceptions: dict[str, dict[str, int]] = {}
    total_guardrails: dict[str, dict[str, int]] = {}
    for trace in all_traces:
        for name, count in (trace.get("tool_frequency") or {}).items():
            merged_tool_freq[name] = merged_tool_freq.get(name, 0) + count
        _merge_counts(total_interceptions, trace.get("interceptions") or {})
        _merge_counts(total_guardrails, trace.get("guardrail_events") or {})

    total_input = sum(t["tokens"]["input"] for t in all_traces)
    total_cache_read = sum(t["tokens"]["cache_read"] for t in all_traces)
    aggregate = {
        "total_input_tokens": total_input,
        "total_output_tokens": sum(t["tokens"]["output"] for t in all_traces),
        "total_cache_read": total_cache_read,
        "total_cache_write": sum(t["tokens"]["cache_write"] for t in all_traces),
        "total_estimated_cost_usd": round(sum(t["estimated_cost_usd"] for t in all_traces), 4),
        "total_iterations": sum(t["iterations_used"] for t in all_traces),
        "total_subagent_spawns": len(subagent_traces),
        "total_compressions": sum(len(t.get("compressions") or []) for t in all_traces),
        "cache_hit_rate": round(total_cache_read / total_input, 4) if total_input > 0 else 0,
        "tool_frequency": merged_tool_freq,
        "total_interceptions": total_interceptions,
        "total_guardrail_events": total_guardrails,
    }

    return {
        "main_agent": main_trace,
        "subagents": subagent_traces,
        "aggregate": aggregate,
    }
