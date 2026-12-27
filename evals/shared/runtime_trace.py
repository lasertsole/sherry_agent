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


def _read_state(session_id: str, key: StateKey, default: Any) -> Any:
    """Read the hot mem register, falling back to the durable SQLite mirror."""
    try:
        value = state_register_mem.get_state(session_id, key, None)
        if value is not None:
            return value
    except Exception:  # noqa: BLE001, S110 - observability only
        pass
    try:
        from runtime import state_register_db

        value = state_register_db.get_state(session_id, key, None)
        if value is not None:
            try:
                state_register_mem.set_state(session_id, key, value)
            except Exception:  # noqa: BLE001, S110 - rehydrate is best-effort
                pass
            return value
    except Exception:  # noqa: BLE001, S110 - observability only
        pass
    return default


def _int_state(session_id: str, key: StateKey, default: int = 0) -> int:
    try:
        return int(_read_state(session_id, key, default) or default)
    except (TypeError, ValueError):
        return default


def _float_state(session_id: str, key: StateKey, default: float = 0.0) -> float:
    try:
        return float(_read_state(session_id, key, default) or default)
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


def _ledger_tool_frequency(session_id: str) -> dict[str, int]:
    """Per-session tool counts from the process ToolCallLedger, when installed.

    In the container eval the trajectory ledger only carries main-window hook
    events (no tool_start frames for children), while the ToolCallLedger records
    every SafeToolNode call for main + descendants. Prefer it when available.
    """
    try:
        from evals.shared.tool_ledger import current as current_ledger

        ledger = current_ledger()
        if ledger is None:
            return {}
        frequency: dict[str, int] = {}
        for call in ledger.snapshot(session_id):
            name = str(call.get("tool_name") or "")
            if name:
                frequency[name] = frequency.get(name, 0) + 1
        return frequency
    except Exception:  # noqa: BLE001, S110 - observability only
        return {}


def _ledger_model_calls(session_id: str) -> int:
    try:
        from evals.shared.tool_ledger import current as current_ledger

        ledger = current_ledger()
        return int(ledger.model_calls(session_id)) if ledger is not None else 0
    except Exception:  # noqa: BLE001, S110 - observability only
        return 0


async def _agent_trace(session_id: str) -> dict[str, Any]:
    """Collect one agent's trace from state_register + trajectory (fail-open)."""
    input_tokens = _int_state(session_id, StateKey.TOKEN_BUDGET_INPUT_USED)
    output_tokens = _int_state(session_id, StateKey.TOKEN_BUDGET_OUTPUT_USED)
    cache_read = _int_state(session_id, StateKey.TOKEN_BUDGET_CACHE_READ)
    cache_write = _int_state(session_id, StateKey.TOKEN_BUDGET_CACHE_WRITE)
    cost = _float_state(session_id, StateKey.TOKEN_BUDGET_COST)
    iterations = _int_state(session_id, StateKey.ITERATION_BUDGET_USED) or _ledger_model_calls(
        session_id
    )

    events = await _read_events(session_id)
    tool_frequency, compressions = _tool_frequency_and_compressions(events)
    ledger_frequency = _ledger_tool_frequency(session_id)
    if ledger_frequency:
        tool_frequency = ledger_frequency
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
        # A chain-reused child session owns one run per step with the SAME
        # child_session_key; collapse them into one trace per session so the
        # session-level cumulative counters are not summed once per run.
        runs_by_session: dict[str, list[Any]] = {}
        session_order: list[str] = []
        for run in list_descendant_runs(denormalize_session_key(main_session_id)):
            child_key = str(run.child_session_key or "")
            if not child_key:
                continue
            if child_key not in runs_by_session:
                runs_by_session[child_key] = []
                session_order.append(child_key)
            runs_by_session[child_key].append(run)

        for child_key in session_order:
            runs = runs_by_session[child_key]
            trace = await _agent_trace(child_key)
            role = next(
                (
                    getattr(run.functional_role, "value", str(run.functional_role))
                    for run in reversed(runs)
                    if getattr(run, "functional_role", None) is not None
                ),
                "unknown",
            )
            outcome = next(
                (
                    run.execution.outcome
                    for run in reversed(runs)
                    if getattr(getattr(run, "execution", None), "outcome", None) is not None
                ),
                None,
            )
            status = getattr(getattr(outcome, "status", None), "value", None)
            trace["functional_role"] = str(role or "unknown")
            trace["outcome"] = str(status or "unknown")
            trace["run_count"] = len(runs)
            trace["runtime_s"] = round(
                sum(float(run.accumulated_runtime_ms or 0) for run in runs) / 1000, 3
            )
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
        "total_subagent_sessions": len(subagent_traces),
        "total_subagent_runs": sum(int(t.get("run_count") or 1) for t in subagent_traces),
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


def _usd_split(tokens: dict[str, Any], pricing: dict[str, float]) -> dict[str, float]:
    """Split one agent's token counters into cache-hit / cache-miss / output USD.

    ``estimated_cost_usd`` (written by the token-budget middleware with the
    provider's real cost or a per-model price) is the authoritative total;
    this split is an attribution estimate using the same per-1M price table.
    """
    inp = int(tokens.get("input") or 0)
    out = int(tokens.get("output") or 0)
    cache_read = int(tokens.get("cache_read") or 0)
    cache_write = int(tokens.get("cache_write") or 0)
    uncached = max(0, inp - cache_read - cache_write)
    in_price = float(pricing.get("input") or 0.0)
    out_price = float(pricing.get("output") or 0.0)
    hit_price = float(pricing.get("cache_read") or in_price)
    write_price = float(pricing.get("cache_write") or in_price)
    return {
        "cache_hit_usd": cache_read * hit_price / 1_000_000,
        "cache_miss_usd": (uncached * in_price + cache_write * write_price) / 1_000_000,
        "output_usd": out * out_price / 1_000_000,
    }


def _dedupe_subagent_traces(children: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse legacy duplicate rows for the same child session (first wins)."""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for child in children:
        session_id = str(child.get("session_id") or "").strip()
        if session_id:
            if session_id in seen:
                continue
            seen.add(session_id)
        unique.append(child)
    return unique


def cost_summary(results: list[dict[str, Any]], model: str = "") -> dict[str, Any]:
    """P4 cost observability: aggregate the per-task runtime traces.

    Reads only the ``runtime_trace`` block each task already carries (collected
    from the state register in the worker process); never re-reads state here.
    Every field is fail-open: a missing block yields zeros, not an exception.
    """
    try:
        from config.features.infra_side.model_pricing import resolve_model_pricing

        pricing = resolve_model_pricing(model or None)
    except Exception:  # noqa: BLE001 - attribution is advisory
        pricing = {"input": 0.0, "output": 0.0}

    main_usd = 0.0
    subagents_usd = 0.0
    cache_hit_usd = 0.0
    cache_miss_usd = 0.0
    output_usd = 0.0
    main_calls = 0
    subagent_calls = 0
    subagent_input = 0
    subagent_cache_read = 0
    role_input: dict[str, int] = {}
    role_cache_read: dict[str, int] = {}
    role_cache_write: dict[str, int] = {}
    role_calls: dict[str, int] = {}
    all_attempts_cost = 0.0
    resolved_tasks = 0
    subagent_total = 0
    subagent_todo_agents = 0
    subagent_todo_calls = 0

    for result in results:
        trace = result.get("runtime_trace") or {}
        main = trace.get("main_agent") or {}
        children = _dedupe_subagent_traces(trace.get("subagents") or [])

        child_state_cost = sum(float(child.get("estimated_cost_usd") or 0.0) for child in children)
        # A chain-reused child's cost is rolled into the main session's budget
        # counter (child state cost = 0). In that shape the main state cost is
        # the WHOLE run total, so attribute every agent's share from its own
        # token counters instead of dumping everything into main_usd.
        children_have_tokens = any(
            int((child.get("tokens") or {}).get("input") or 0) > 0
            or int((child.get("tokens") or {}).get("output") or 0) > 0
            for child in children
        )
        attribute_from_tokens = bool(children) and child_state_cost <= 0 and children_have_tokens
        if attribute_from_tokens:
            main_cost = sum(_usd_split(main.get("tokens") or {}, pricing).values())
            child_cost = sum(
                sum(_usd_split(child.get("tokens") or {}, pricing).values()) for child in children
            )
        else:
            main_cost = float(main.get("estimated_cost_usd") or 0.0)
            child_cost = child_state_cost
        main_usd += main_cost
        subagents_usd += child_cost
        all_attempts_cost += main_cost + child_cost

        for tokens_agent in [main, *children]:
            split = _usd_split(tokens_agent.get("tokens") or {}, pricing)
            cache_hit_usd += split["cache_hit_usd"]
            cache_miss_usd += split["cache_miss_usd"]
            output_usd += split["output_usd"]

        main_calls += int(main.get("iterations_used") or 0)
        for child in children:
            subagent_total += 1
            child_todo_calls = int((child.get("tool_frequency") or {}).get("todo") or 0)
            if child_todo_calls > 0:
                subagent_todo_agents += 1
                subagent_todo_calls += child_todo_calls
            subagent_calls += int(child.get("iterations_used") or 0)
            child_tokens = child.get("tokens") or {}
            c_input = int(child_tokens.get("input") or 0)
            c_read = int(child_tokens.get("cache_read") or 0)
            c_write = int(child_tokens.get("cache_write") or 0)
            subagent_input += c_input
            subagent_cache_read += c_read

            role = child.get("functional_role") or "unknown"
            role_input[role] = role_input.get(role, 0) + c_input
            role_cache_read[role] = role_cache_read.get(role, 0) + c_read
            role_cache_write[role] = role_cache_write.get(role, 0) + c_write
            role_calls[role] = role_calls.get(role, 0) + 1

        if result.get("resolved"):
            resolved_tasks += 1

    def _round(value: float) -> float:
        return round(value, 4)

    subagent_cache_by_role: dict[str, dict[str, Any]] = {}
    total_subagent_miss = 0
    for role in role_input:
        miss = max(0, role_input[role] - role_cache_read[role] - role_cache_write.get(role, 0))
        total_subagent_miss += miss
    for role in role_input:
        miss = max(0, role_input[role] - role_cache_read[role] - role_cache_write.get(role, 0))
        subagent_cache_by_role[role] = {
            "input_tokens": role_input[role],
            "cache_read_tokens": role_cache_read[role],
            "cache_miss_tokens": miss,
            "cache_hit_rate": (
                _round(role_cache_read[role] / role_input[role]) if role_input[role] else 0
            ),
            "cache_miss_share": (_round(miss / total_subagent_miss) if total_subagent_miss else 0),
            "agent_count": role_calls.get(role, 0),
        }

    return {
        "cost_breakdown": {
            "main_usd": _round(main_usd),
            "subagents_usd": _round(subagents_usd),
            "cache_hit_usd": _round(cache_hit_usd),
            "cache_miss_usd": _round(cache_miss_usd),
            "output_usd": _round(output_usd),
        },
        "all_attempts_cost": _round(all_attempts_cost),
        "cost_per_resolved_task": (
            _round(all_attempts_cost / resolved_tasks) if resolved_tasks else None
        ),
        "subagent_cache_hit": (
            _round(subagent_cache_read / subagent_input) if subagent_input else None
        ),
        "subagent_cache_by_role": subagent_cache_by_role,
        "model_calls": {"main": main_calls, "subagents": subagent_calls},
        "model_calls_basis": "iteration-budget iterations used per agent (model-call proxy)",
        "subagent_todo_usage": {
            "total_subagents": subagent_total,
            "subagents_using_todo": subagent_todo_agents,
            "todo_adoption_rate": (
                _round(subagent_todo_agents / subagent_total) if subagent_total else 0
            ),
            "total_todo_calls": subagent_todo_calls,
            "avg_todo_calls_per_agent": (
                round(subagent_todo_calls / subagent_total, 2) if subagent_total else 0
            ),
        },
        "tasks_with_cost": sum(
            1 for result in results if (result.get("runtime_trace") or {}).get("main_agent")
        ),
    }
