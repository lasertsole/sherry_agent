"""Unit tests for evals.shared.runtime_trace (per-agent runtime trace block)."""

from __future__ import annotations

import asyncio

from types import SimpleNamespace
from typing import Any

import pytest

from evals.shared import runtime_trace as rt
from runtime import StateKey

pytestmark = [pytest.mark.unit]


class _FakeRegister:
    def __init__(self, data: dict[tuple[str, str], Any] | None = None) -> None:
        self.data = data or {}

    def get_state(self, session_id: str, key: str, default: Any = None) -> Any:
        return self.data.get((session_id, key), default)

    def set_state(self, session_id: str, key: str, value: Any) -> bool:
        self.data[(session_id, key)] = value
        return True


@pytest.fixture()
def registers(monkeypatch: pytest.MonkeyPatch) -> _FakeRegister:
    mem = _FakeRegister()
    monkeypatch.setattr(rt, "state_register_mem", mem)
    return mem


def test_agent_trace_reads_all_counters(registers: _FakeRegister, monkeypatch: pytest.MonkeyPatch):
    registers.data.update(
        {
            ("main", StateKey.TOKEN_BUDGET_INPUT_USED): 1000,
            ("main", StateKey.TOKEN_BUDGET_OUTPUT_USED): 50,
            ("main", StateKey.TOKEN_BUDGET_CACHE_READ): 800,
            ("main", StateKey.TOKEN_BUDGET_CACHE_WRITE): 100,
            ("main", StateKey.TOKEN_BUDGET_COST): 0.01234,
            ("main", StateKey.ITERATION_BUDGET_USED): 7,
        }
    )
    monkeypatch.setattr(rt, "_read_events", _async_events([]))

    trace = asyncio.run(rt._agent_trace("main"))

    assert trace["iterations_used"] == 7
    assert trace["tokens"] == {"input": 1000, "output": 50, "cache_read": 800, "cache_write": 100}
    assert trace["estimated_cost_usd"] == 0.0123
    assert trace["tool_frequency"] == {}
    assert trace["compressions"] == []


def test_tool_frequency_compressions_interceptions_and_guardrails():
    events = [
        {"kind": "tool_start", "payload": {"tool_name": "terminal"}},
        {"kind": "tool_start", "payload": {"tool_name": "terminal"}},
        {"kind": "tool_start", "payload": {"tool_name": "read_file"}},
        {
            "kind": "compact",
            "payload": {
                "messages_before": 40,
                "messages_after": 12,
                "phase": "T2",
                "reason": "context_limit",
                "trigger": "T2",
                "route": "compact_then_truncate",
            },
        },
        {
            "kind": "interception",
            "payload": {"kind": "hitl_danger", "matched_pattern": "git_checkout_dot"},
        },
        {
            "kind": "guardrail",
            "payload": {"action": "block", "tool_name": "terminal"},
        },
    ]
    freq, comp = rt._tool_frequency_and_compressions(events)
    assert freq == {"terminal": 2, "read_file": 1}
    assert len(comp) == 1 and comp[0]["old_tokens"] is None
    assert comp[0]["messages_before"] == 40 and comp[0]["route"] == "compact_then_truncate"

    inter, guard = rt._interceptions_and_guardrails(events)
    assert inter == {"hitl_danger": {"git_checkout_dot": 1}}
    assert guard == {"block": {"terminal": 1}}


def test_collect_runtime_trace_aggregates_main_and_descendants(
    registers: _FakeRegister, monkeypatch: pytest.MonkeyPatch
):
    registers.data.update(
        {
            ("main", StateKey.TOKEN_BUDGET_INPUT_USED): 1000,
            ("main", StateKey.TOKEN_BUDGET_OUTPUT_USED): 50,
            ("main", StateKey.TOKEN_BUDGET_CACHE_READ): 800,
            ("child-1", StateKey.TOKEN_BUDGET_INPUT_USED): 500,
            ("child-1", StateKey.TOKEN_BUDGET_OUTPUT_USED): 20,
            ("child-1", StateKey.TOKEN_BUDGET_CACHE_READ): 400,
        }
    )
    monkeypatch.setattr(rt, "_read_events", _async_events([]))

    child = SimpleNamespace(
        child_session_key="child-1",
        functional_role=SimpleNamespace(value="general"),
        execution=SimpleNamespace(outcome=SimpleNamespace(status=SimpleNamespace(value="ok"))),
        accumulated_runtime_ms=2500.0,
    )
    monkeypatch.setattr(
        "agent.tools.subagent.registry.queries.list_descendant_runs", lambda _mid: [child]
    )

    block = asyncio.run(rt.collect_runtime_trace("main"))

    assert block["main_agent"]["session_id"] == "main"
    assert len(block["subagents"]) == 1
    sub = block["subagents"][0]
    assert sub["functional_role"] == "general"
    assert sub["outcome"] == "ok"
    assert sub["runtime_s"] == 2.5
    agg = block["aggregate"]
    assert agg["total_input_tokens"] == 1500
    assert agg["total_output_tokens"] == 70
    assert agg["total_cache_read"] == 1200
    assert agg["total_subagent_spawns"] == 1
    assert agg["cache_hit_rate"] == 0.8


def test_collect_runtime_trace_is_fail_open(monkeypatch: pytest.MonkeyPatch):
    """A broken registry/ledger must still yield a well-formed empty block."""
    monkeypatch.setattr(rt, "_read_events", _async_events([]))

    def _boom(_mid):
        raise RuntimeError("registry gone")

    monkeypatch.setattr("agent.tools.subagent.registry.queries.list_descendant_runs", _boom)
    block = asyncio.run(rt.collect_runtime_trace("main"))
    assert block["subagents"] == []
    assert block["aggregate"]["total_input_tokens"] == 0
    assert block["aggregate"]["cache_hit_rate"] == 0


def _async_events(events: list[dict[str, Any]]):
    async def _read(_sid: str, _limit: int = 500) -> list[dict[str, Any]]:
        return events

    return _read


def test_agent_trace_falls_back_to_persistent_state_register(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The container suite reads after session mem may be gone; DB is durable."""
    import runtime

    mem = _FakeRegister()
    db = _FakeRegister(
        {
            ("main", StateKey.TOKEN_BUDGET_INPUT_USED): 900,
            ("main", StateKey.TOKEN_BUDGET_OUTPUT_USED): 40,
            ("main", StateKey.TOKEN_BUDGET_CACHE_READ): 700,
            ("main", StateKey.TOKEN_BUDGET_COST): 0.02,
            ("main", StateKey.ITERATION_BUDGET_USED): 4,
        }
    )
    monkeypatch.setattr(rt, "state_register_mem", mem)
    monkeypatch.setattr(runtime, "state_register_db", db)
    monkeypatch.setattr(rt, "_read_events", _async_events([]))

    trace = asyncio.run(rt._agent_trace("main"))

    assert trace["tokens"] == {"input": 900, "output": 40, "cache_read": 700, "cache_write": 0}
    assert trace["estimated_cost_usd"] == 0.02
    assert trace["iterations_used"] == 4
    assert mem.get_state("main", StateKey.TOKEN_BUDGET_INPUT_USED) == 900


def test_agent_trace_prefers_tool_ledger_frequency_and_model_calls(
    registers: _FakeRegister, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Container evals have no tool_start trajectory rows; the ledger is complete."""
    monkeypatch.setattr(rt, "_read_events", _async_events([]))

    class _Ledger:
        def snapshot(self, session_id: str) -> list[dict[str, Any]]:
            assert session_id == "child"
            return [
                {"tool_name": "todo"},
                {"tool_name": "todo"},
                {"tool_name": "read_file"},
            ]

        def model_calls(self, session_id: str) -> int:
            assert session_id == "child"
            return 9

    import evals.shared.tool_ledger as ledger_mod

    monkeypatch.setattr(ledger_mod, "_ACTIVE", _Ledger())

    trace = asyncio.run(rt._agent_trace("child"))

    assert trace["tool_frequency"] == {"todo": 2, "read_file": 1}
    assert trace["iterations_used"] == 9


def test_collect_runtime_trace_normalizes_the_root_key(
    registers: _FakeRegister, monkeypatch: pytest.MonkeyPatch
):
    """The registry stores ``agent:main:session:<id>``; a bare id finds no children."""
    seen: list[str] = []
    monkeypatch.setattr(rt, "_read_events", _async_events([]))
    monkeypatch.setattr(
        "agent.tools.subagent.registry.queries.list_descendant_runs",
        lambda key: seen.append(key) or [],
    )

    asyncio.run(rt.collect_runtime_trace("main"))

    assert seen == ["agent:main:session:main"]


def _result_with_trace(
    task_id: str,
    *,
    main_cost: float,
    child_costs: list[float],
    main_tokens: dict[str, int],
    child_tokens: dict[str, int] | None = None,
    main_iterations: int = 5,
    child_iterations: int = 3,
    resolved: bool = False,
    child_roles: list[str | None] | None = None,
    child_token_list: list[dict[str, int]] | None = None,
    child_tool_frequencies: list[dict[str, int]] | None = None,
) -> dict[str, Any]:
    roles = child_roles or [None] * len(child_costs)
    token_list = child_token_list or [child_tokens or {}] * len(child_costs)
    freq_list = child_tool_frequencies or [{} for _ in child_costs]
    subagents = []
    for idx, cost in enumerate(child_costs):
        child: dict[str, Any] = {
            "estimated_cost_usd": cost,
            "iterations_used": child_iterations,
            "tokens": token_list[idx],
            "tool_frequency": freq_list[idx],
        }
        if roles[idx] is not None:
            child["functional_role"] = roles[idx]
        subagents.append(child)
    return {
        "id": task_id,
        "resolved": resolved,
        "runtime_trace": {
            "main_agent": {
                "estimated_cost_usd": main_cost,
                "iterations_used": main_iterations,
                "tokens": main_tokens,
            },
            "subagents": subagents,
        },
    }


def test_cost_summary_aggregates_main_and_subagents(monkeypatch: pytest.MonkeyPatch):
    """P4: main/subagent USD, calls, cache-hit and per-resolved from traces."""
    monkeypatch.setattr(
        "config.features.infra_side.model_pricing.resolve_model_pricing",
        lambda model: {"input": 1.0, "output": 2.0, "cache_read": 0.1},
    )
    results = [
        _result_with_trace(
            "t1",
            main_cost=0.1,
            child_costs=[0.2, 0.3],
            main_tokens={"input": 1000, "output": 100, "cache_read": 800},
            child_tokens={"input": 2000, "output": 200, "cache_read": 1500},
            resolved=True,
        ),
        _result_with_trace(
            "t2",
            main_cost=0.05,
            child_costs=[],
            main_tokens={"input": 500, "output": 50},
            child_tokens={},
            resolved=False,
        ),
    ]

    summary = rt.cost_summary(results, model="fake-model")

    breakdown = summary["cost_breakdown"]
    assert breakdown["main_usd"] == pytest.approx(0.15)
    assert breakdown["subagents_usd"] == pytest.approx(0.5)
    assert summary["all_attempts_cost"] == pytest.approx(0.65)
    assert summary["cost_per_resolved_task"] == pytest.approx(0.65)
    assert summary["model_calls"] == {"main": 10, "subagents": 6}
    # cache-hit USD: main 800*0.1/1M + children (1500*2)*0.1/1M = 0.00038,
    # rounded to 4 decimals by the report payload.
    assert breakdown["cache_hit_usd"] == pytest.approx(0.0004)
    assert summary["subagent_cache_hit"] == pytest.approx(0.75)
    assert summary["tasks_with_cost"] == 2


def test_cost_summary_is_fail_open_on_empty_traces():
    """A task with no runtime_trace yields zeros, never an exception."""
    summary = rt.cost_summary([{"id": "t1", "resolved": False}])

    assert summary["cost_breakdown"]["main_usd"] == 0.0
    assert summary["all_attempts_cost"] == 0.0
    assert summary["cost_per_resolved_task"] is None
    assert summary["subagent_cache_hit"] is None
    assert summary["subagent_cache_by_role"] == {}
    assert summary["model_calls"] == {"main": 0, "subagents": 0}
    assert summary["subagent_todo_usage"] == {
        "total_subagents": 0,
        "subagents_using_todo": 0,
        "todo_adoption_rate": 0,
        "total_todo_calls": 0,
        "avg_todo_calls_per_agent": 0,
    }
    assert summary["tasks_with_cost"] == 0


def test_cost_summary_aggregates_subagent_todo_usage(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "config.features.infra_side.model_pricing.resolve_model_pricing",
        lambda model: {"input": 1.0, "output": 2.0, "cache_read": 0.1},
    )
    results = [
        _result_with_trace(
            "t1",
            main_cost=0.1,
            child_costs=[0.2, 0.3],
            main_tokens={},
            child_tool_frequencies=[
                {"todo": 4, "read_file": 3},
                {"todo": 2, "terminal": 5},
            ],
        ),
        _result_with_trace(
            "t2",
            main_cost=0.05,
            child_costs=[0.1],
            main_tokens={},
            child_tool_frequencies=[{"read_file": 9}],
        ),
    ]

    usage = rt.cost_summary(results, model="fake-model")["subagent_todo_usage"]

    assert usage == {
        "total_subagents": 3,
        "subagents_using_todo": 2,
        "todo_adoption_rate": 0.6667,
        "total_todo_calls": 6,
        "avg_todo_calls_per_agent": 2.0,
    }


def test_cost_summary_breaks_down_subagent_cache_by_role():
    """Per-role cache miss contribution (executor vs explore plus legacy general)."""
    results = [
        _result_with_trace(
            "t1",
            main_cost=0.1,
            child_costs=[0.1, 0.1, 0.1, 0.1],
            main_tokens={"input": 1000, "output": 100, "cache_read": 800},
            main_iterations=5,
            child_roles=["executor", "executor", "explore", "general"],
            child_token_list=[
                {"input": 10000000, "cache_read": 9000000, "cache_write": 500000},
                {"input": 5000000, "cache_read": 4500000, "cache_write": 200000},
                {"input": 3000000, "cache_read": 2500000, "cache_write": 200000},
                {"input": 2000000, "cache_read": 1100000, "cache_write": 0},
            ],
            resolved=True,
        ),
    ]

    by_role = rt.cost_summary(results)["subagent_cache_by_role"]

    assert set(by_role) == {"executor", "explore", "general"}
    # executor: input 15M, read 13.5M, write 0.7M -> miss 0.8M
    assert by_role["executor"] == {
        "input_tokens": 15000000,
        "cache_read_tokens": 13500000,
        "cache_miss_tokens": 800000,
        "cache_hit_rate": 0.9,
        "cache_miss_share": 0.4,
        "agent_count": 2,
    }
    # explore: input 3M, read 2.5M, write 0.2M -> miss 0.3M
    assert by_role["explore"] == {
        "input_tokens": 3000000,
        "cache_read_tokens": 2500000,
        "cache_miss_tokens": 300000,
        "cache_hit_rate": pytest.approx(0.8333),
        "cache_miss_share": 0.15,
        "agent_count": 1,
    }
    # general: input 2M, read 1.1M, write 0 -> miss 0.9M
    assert by_role["general"] == {
        "input_tokens": 2000000,
        "cache_read_tokens": 1100000,
        "cache_miss_tokens": 900000,
        "cache_hit_rate": 0.55,
        "cache_miss_share": 0.45,
        "agent_count": 1,
    }
    # shares are normalized over the total subagent miss (0.8 + 0.3 + 0.9 = 2.0M)
    assert sum(entry["cache_miss_share"] for entry in by_role.values()) == pytest.approx(1.0)


def test_cost_summary_cache_by_role_uses_unknown_when_role_missing():
    """A legacy child trace without functional_role lands in the 'unknown' bucket."""
    results = [
        _result_with_trace(
            "t1",
            main_cost=0.1,
            child_costs=[0.1],
            main_tokens={"input": 1000},
            child_tokens={"input": 2000, "cache_read": 1500, "cache_write": 100},
            resolved=True,
        ),
    ]

    by_role = rt.cost_summary(results)["subagent_cache_by_role"]
    assert set(by_role) == {"unknown"}
    assert by_role["unknown"]["cache_miss_tokens"] == 400
    assert by_role["unknown"]["cache_miss_share"] == 1.0
    assert by_role["unknown"]["agent_count"] == 1


def test_collect_runtime_trace_dedupes_chain_reused_session(
    registers: _FakeRegister, monkeypatch: pytest.MonkeyPatch
):
    registers.data.update(
        {
            ("main", StateKey.TOKEN_BUDGET_INPUT_USED): 100,
            ("child-shared", StateKey.TOKEN_BUDGET_INPUT_USED): 500,
            ("child-shared", StateKey.TOKEN_BUDGET_OUTPUT_USED): 20,
            ("child-shared", StateKey.TOKEN_BUDGET_CACHE_READ): 400,
            ("child-shared", StateKey.ITERATION_BUDGET_USED): 7,
        }
    )
    monkeypatch.setattr(rt, "_read_events", _async_events([]))

    def _run(runtime_ms: float) -> Any:
        return SimpleNamespace(
            child_session_key="child-shared",
            functional_role=SimpleNamespace(value="executor"),
            execution=SimpleNamespace(outcome=SimpleNamespace(status=SimpleNamespace(value="ok"))),
            accumulated_runtime_ms=runtime_ms,
        )

    monkeypatch.setattr(
        "agent.tools.subagent.registry.queries.list_descendant_runs",
        lambda _mid: [_run(2500.0), _run(3500.0)],
    )

    block = asyncio.run(rt.collect_runtime_trace("main"))

    assert len(block["subagents"]) == 1
    child = block["subagents"][0]
    assert child["session_id"] == "child-shared"
    assert child["run_count"] == 2
    assert child["runtime_s"] == 6.0
    assert child["tokens"]["input"] == 500
    agg = block["aggregate"]
    assert agg["total_subagent_spawns"] == 1
    assert agg["total_subagent_sessions"] == 1
    assert agg["total_subagent_runs"] == 2
    assert agg["total_input_tokens"] == 600


def test_cost_summary_dedupes_legacy_duplicate_child_rows_and_attributes_by_tokens(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "config.features.infra_side.model_pricing.resolve_model_pricing",
        lambda model: {"input": 1.0, "output": 2.0, "cache_read": 0.1},
    )
    child_a = {
        "session_id": "child-a",
        "estimated_cost_usd": 0.0,
        "iterations_used": 4,
        "tokens": {"input": 2000, "output": 200, "cache_read": 1500},
        "tool_frequency": {"todo": 3},
        "functional_role": "executor",
    }
    result = {
        "id": "t1",
        "resolved": True,
        "runtime_trace": {
            "main_agent": {
                # Rolled-up total from the product state counter.
                "estimated_cost_usd": 3.543,
                "iterations_used": 5,
                "tokens": {"input": 1000, "output": 100, "cache_read": 800},
            },
            # Legacy/raw report: the same chain-reused child appears twice.
            "subagents": [
                child_a,
                dict(child_a),
                {
                    "session_id": "child-b",
                    "estimated_cost_usd": 0.0,
                    "iterations_used": 2,
                    "tokens": {"input": 1000, "output": 50, "cache_read": 500},
                    "tool_frequency": {},
                    "functional_role": "executor",
                },
            ],
        },
    }

    summary = rt.cost_summary([result], model="fake-model")

    assert summary["model_calls"] == {"main": 5, "subagents": 6}
    usage = summary["subagent_todo_usage"]
    assert usage["total_subagents"] == 2
    assert usage["subagents_using_todo"] == 1
    assert usage["total_todo_calls"] == 3
    by_role = summary["subagent_cache_by_role"]["executor"]
    assert by_role["agent_count"] == 2
    assert by_role["input_tokens"] == 3000
    # Attribution comes from each agent's own tokens when child state cost is
    # missing/zero (the rolled-up main total is not all main's cost).
    breakdown = summary["cost_breakdown"]
    assert breakdown["main_usd"] == pytest.approx(0.0005, abs=0.0001)
    assert breakdown["subagents_usd"] == pytest.approx(0.0017, abs=0.0001)
    assert summary["all_attempts_cost"] == pytest.approx(0.0022, abs=0.0001)
