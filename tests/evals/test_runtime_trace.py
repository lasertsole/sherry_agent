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
    child_tokens: dict[str, int],
    main_iterations: int = 5,
    child_iterations: int = 3,
    resolved: bool = False,
) -> dict[str, Any]:
    return {
        "id": task_id,
        "resolved": resolved,
        "runtime_trace": {
            "main_agent": {
                "estimated_cost_usd": main_cost,
                "iterations_used": main_iterations,
                "tokens": main_tokens,
            },
            "subagents": [
                {
                    "estimated_cost_usd": cost,
                    "iterations_used": child_iterations,
                    "tokens": child_tokens,
                }
                for cost in child_costs
            ],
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
    assert summary["model_calls"] == {"main": 0, "subagents": 0}
    assert summary["tasks_with_cost"] == 0
