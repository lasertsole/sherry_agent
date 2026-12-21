"""TaskFlow linear-chain session reuse: chain split, continuation, fork, rollover, cleanup."""

from __future__ import annotations

import sys

import pytest

from agent.tools.pub_base.evidence_ledger import EvidenceLedger
from agent.tools.subagent.registry.cleanup import resolve_deferred_cleanup_decision
from agent.tools.subagent.types.registry import (
    CompletionDeliveryState,
    DeliveryStatus,
    ExecutionState,
    ExecutionStatus,
    SubagentRunRecord,
)
from agent.tools.taskflow import build_legacy_taskflow_tools
from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools._shared import compute_chains, tool_coroutine
from config.features import TASKFLOW_INFRA
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit]

SESSION = "sess-chain-reuse"
dispatch_mod = sys.modules["agent.tools.taskflow.tools._dispatch"]


def _tools() -> dict:
    return {t.name: t for t in build_legacy_taskflow_tools()}


async def _make_flow(tools: dict, steps: list[dict], flow_id: str = "flow-chain") -> None:
    await tool_coroutine(tools["taskflow_create"])(
        session_id=SESSION, flow_id=flow_id, description="chain test"
    )
    out = await tool_coroutine(tools["taskflow_update_steps"])(
        session_id=SESSION, flow_id=flow_id, steps=steps
    )
    assert "Error:" not in out, out


def test_compute_chains_linear_fork_join_and_max_steps():
    linear = [
        {"step_id": "a", "depends_on": []},
        {"step_id": "b", "depends_on": ["a"]},
        {"step_id": "c", "depends_on": ["b"]},
    ]
    assert compute_chains(linear) == {
        "a": ("chain:a", "head"),
        "b": ("chain:a", "intermediate"),
        "c": ("chain:a", "tail"),
    }
    split = compute_chains(linear, max_steps=2)
    assert split["a"][0] == split["b"][0]
    assert split["c"][0] == "chain:c"
    fork = [
        {"step_id": "a", "depends_on": []},
        {"step_id": "b", "depends_on": ["a"]},
        {"step_id": "c", "depends_on": ["a"]},
    ]
    chains = compute_chains(fork)
    assert chains["a"] == ("chain:a", "tail")
    assert chains["b"][0] == "chain:b"
    assert chains["c"][0] == "chain:c"
    diamond = [
        {"step_id": "a", "depends_on": []},
        {"step_id": "b", "depends_on": ["a"]},
        {"step_id": "c", "depends_on": ["a"]},
        {"step_id": "d", "depends_on": ["b", "c"]},
    ]
    d_chains = compute_chains(diamond)
    assert d_chains["d"] == ("chain:d", "tail")
    single = compute_chains([{"step_id": "only", "depends_on": []}])
    assert single["only"] == ("chain:only", "tail")


@pytest.mark.asyncio
async def test_linear_chain_reuses_one_session_for_successors(isolated_db, monkeypatch):
    monkeypatch.setitem(TASKFLOW_INFRA, "chain_session_reuse_enabled", True)
    tools = _tools()
    await _make_flow(
        tools,
        [
            {"step_id": "a", "task": "A", "depends_on": [], "status": "ready"},
            {"step_id": "b", "task": "B", "depends_on": ["a"], "status": "blocked"},
            {"step_id": "c", "task": "C", "depends_on": ["b"], "status": "blocked"},
        ],
    )
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["chain_id"] == "chain:a"
    assert flow["state"]["steps"][1]["chain_position"] == "intermediate"

    spawned: list[dict] = []
    continued: list[dict] = []
    keys = iter(["agent:main:subagent:chain-head"])

    async def fake_dispatch(task, requester_session_key, **kwargs):
        spawned.append({"task": task, **kwargs})
        return next(keys)

    async def fake_continue(chain_session_key, task, requester_session_key, **kwargs):
        continued.append(
            {
                "chain_session_key": chain_session_key,
                "task": task,
                "requester": requester_session_key,
                **kwargs,
            }
        )
        return chain_session_key

    monkeypatch.setattr(dispatch_mod, "dispatch_child", fake_dispatch)
    monkeypatch.setattr(dispatch_mod, "continue_subagent_session", fake_continue)

    out = await tool_coroutine(tools["taskflow_dispatch"])(
        session_id=SESSION, flow_id="flow-chain", step_ids=["a"]
    )
    assert "dispatched" in out, out
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    assert flow["state"]["chain_session_keys"] == {"chain:a": "agent:main:subagent:chain-head"}
    assert len(spawned) == 1
    assert spawned[0]["chain_id"] == "chain:a"
    assert spawned[0]["chain_position"] == "head"

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="a", result="A done"
    )
    assert "TaskFlow resumed" in out, out
    assert len(continued) == 1
    assert continued[0]["chain_session_key"] == "agent:main:subagent:chain-head"
    assert continued[0]["chain_position"] == "intermediate"
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    step_b = next(s for s in flow["state"]["steps"] if s["step_id"] == "b")
    assert step_b["child_session_key"] == "agent:main:subagent:chain-head"
    assert step_b["status"] == "dispatched"

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="b", result="B done"
    )
    assert "TaskFlow resumed" in out, out
    assert len(continued) == 2
    assert continued[1]["chain_session_key"] == "agent:main:subagent:chain-head"
    assert continued[1]["chain_position"] == "tail"
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    step_c = next(s for s in flow["state"]["steps"] if s["step_id"] == "c")
    assert step_c["child_session_key"] == "agent:main:subagent:chain-head"
    assert len(spawned) == 1


@pytest.mark.asyncio
async def test_fork_children_fork_parent_checkpoint_and_join_spawns_new(isolated_db, monkeypatch):
    monkeypatch.setitem(TASKFLOW_INFRA, "chain_session_reuse_enabled", True)
    tools = _tools()
    await _make_flow(
        tools,
        [
            {"step_id": "a", "task": "A", "depends_on": [], "status": "ready"},
            {"step_id": "b", "task": "B", "depends_on": ["a"], "status": "blocked"},
            {"step_id": "c", "task": "C", "depends_on": ["a"], "status": "blocked"},
        ],
    )
    spawned: list[dict] = []
    keys = iter(
        [
            "agent:main:subagent:a",
            "agent:main:subagent:b",
            "agent:main:subagent:c",
            "agent:main:subagent:join",
        ]
    )

    async def fake_dispatch(task, requester_session_key, **kwargs):
        spawned.append({"task": task, **kwargs})
        return next(keys)

    async def fake_continue(chain_session_key, task, requester_session_key, **kwargs):
        raise AssertionError("fork chain heads must not continue the parent session")

    monkeypatch.setattr(dispatch_mod, "dispatch_child", fake_dispatch)
    monkeypatch.setattr(dispatch_mod, "continue_subagent_session", fake_continue)

    await tool_coroutine(tools["taskflow_dispatch"])(
        session_id=SESSION, flow_id="flow-chain", step_ids=["a"]
    )
    await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="a", result="A done"
    )
    flows = await store_sqlite.get_flow("flow-chain", SESSION)
    step_b = next(s for s in flows["state"]["steps"] if s["step_id"] == "b")
    step_c = next(s for s in flows["state"]["steps"] if s["step_id"] == "c")
    assert step_b["status"] == step_c["status"] == "dispatched"
    b_calls = [c for c in spawned if c["step_id"] == "b"]
    c_calls = [c for c in spawned if c["step_id"] == "c"]
    assert b_calls[0]["fork_from_session_key"] == "agent:main:subagent:a"
    assert c_calls[0]["fork_from_session_key"] == "agent:main:subagent:a"
    assert b_calls[0]["chain_id"] == "chain:b"
    assert c_calls[0]["chain_id"] == "chain:c"


@pytest.mark.asyncio
async def test_join_node_is_fresh_spawn_not_fork(isolated_db, monkeypatch):
    monkeypatch.setitem(TASKFLOW_INFRA, "chain_session_reuse_enabled", True)
    tools = _tools()
    await _make_flow(
        tools,
        [
            {"step_id": "a", "task": "A", "depends_on": [], "status": "ready"},
            {"step_id": "b", "task": "B", "depends_on": ["a"], "status": "blocked"},
            {"step_id": "c", "task": "C", "depends_on": ["a"], "status": "blocked"},
            {
                "step_id": "d",
                "task": "D",
                "depends_on": ["b", "c"],
                "status": "blocked",
            },
        ],
    )
    spawned: list[dict] = []
    keys = iter(
        [
            "agent:main:subagent:a",
            "agent:main:subagent:b",
            "agent:main:subagent:c",
            "agent:main:subagent:d",
        ]
    )

    async def fake_dispatch(task, requester_session_key, **kwargs):
        spawned.append({"task": task, **kwargs})
        return next(keys)

    async def fake_continue(chain_session_key, task, requester_session_key, **kwargs):
        raise AssertionError("no continuation in this DAG")

    monkeypatch.setattr(dispatch_mod, "dispatch_child", fake_dispatch)
    monkeypatch.setattr(dispatch_mod, "continue_subagent_session", fake_continue)

    await tool_coroutine(tools["taskflow_dispatch"])(
        session_id=SESSION, flow_id="flow-chain", step_ids=["a"]
    )
    await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="a", result="A done"
    )
    await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="b", result="B done"
    )
    await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="c", result="C done"
    )
    d_call = next(c for c in spawned if c["step_id"] == "d")
    assert d_call.get("fork_from_session_key") is None
    assert d_call["chain_id"] == "chain:d"
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    step_d = next(s for s in flow["state"]["steps"] if s["step_id"] == "d")
    assert step_d["child_session_key"] == "agent:main:subagent:d"


@pytest.mark.asyncio
async def test_token_threshold_rolls_over_to_new_session(isolated_db, monkeypatch):
    monkeypatch.setitem(TASKFLOW_INFRA, "chain_session_reuse_enabled", True)
    monkeypatch.setitem(TASKFLOW_INFRA, "chain_max_tokens", 1000)
    tools = _tools()
    await _make_flow(
        tools,
        [
            {"step_id": "a", "task": "A", "depends_on": [], "status": "ready"},
            {"step_id": "b", "task": "B", "depends_on": ["a"], "status": "blocked"},
        ],
    )
    spawned: list[dict] = []
    keys = iter(["agent:main:subagent:a", "agent:main:subagent:b-new"])

    async def fake_dispatch(task, requester_session_key, **kwargs):
        spawned.append({"task": task, **kwargs})
        return next(keys)

    async def fake_continue(chain_session_key, task, requester_session_key, **kwargs):
        raise AssertionError("rollover must not continue the old session")

    monkeypatch.setattr(dispatch_mod, "dispatch_child", fake_dispatch)
    monkeypatch.setattr(dispatch_mod, "continue_subagent_session", fake_continue)
    await tool_coroutine(tools["taskflow_dispatch"])(
        session_id=SESSION, flow_id="flow-chain", step_ids=["a"]
    )
    state_register_mem.set_state("agent:main:subagent:a", StateKey.TOKEN_BUDGET_INPUT_USED, 5000)
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="a", result="A done"
    )
    assert "TaskFlow resumed" in out, out
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    assert flow["state"]["chain_session_keys"]["chain:a"] == "agent:main:subagent:b-new"
    assert "agent:main:subagent:a" in flow["state"]["chain_retired_session_keys"]
    step_b = next(s for s in flow["state"]["steps"] if s["step_id"] == "b")
    assert step_b["child_session_key"] == "agent:main:subagent:b-new"
    assert len(spawned) == 2


@pytest.mark.asyncio
async def test_chain_cleanup_decision_and_fork_pending(isolated_db):
    await store_sqlite.create_flow(
        "flow-clean",
        {
            "description": "cleanup",
            "steps": [
                {
                    "step_id": "a",
                    "task": "A",
                    "depends_on": [],
                    "status": "done",
                    "chain_id": "chain:a",
                    "chain_position": "tail",
                    "child_session_key": "child-a",
                },
                {
                    "step_id": "b",
                    "task": "B",
                    "depends_on": ["a"],
                    "status": "dispatched",
                    "chain_id": "chain:b",
                    "chain_position": "tail",
                    "child_session_key": "child-b",
                },
                {
                    "step_id": "c",
                    "task": "C",
                    "depends_on": ["a"],
                    "status": "blocked",
                    "chain_id": "chain:c",
                    "chain_position": "tail",
                },
            ],
            "results": [],
        },
        session_id=SESSION,
    )

    def run_for(position: str, step_id: str) -> SubagentRunRecord:
        return SubagentRunRecord(
            run_id=f"run-{position}",
            child_session_key="child-a",
            requester_session_key=f"agent:main:session:{SESSION}",
            task="T",
            flow_id="flow-clean",
            step_id=step_id,
            chain_id="chain:a",
            chain_position=position,
            cleanup="delete",
            execution=ExecutionState(status=ExecutionStatus.TERMINAL),
            delivery=CompletionDeliveryState(status=DeliveryStatus.NOT_REQUIRED),
        )

    head_decision = resolve_deferred_cleanup_decision(run_for("head", "a"))
    assert head_decision == (False, "chain_continues")

    flow = await store_sqlite.get_flow("flow-clean", SESSION)
    flow["state"]["steps"][0]["status"] = "dispatched"
    await store_sqlite.update_flow(
        "flow-clean", flow["expected_revision"], session_id=SESSION, state=flow["state"]
    )
    assert resolve_deferred_cleanup_decision(run_for("tail", "a")) == (
        False,
        "chain_waiting",
    )

    flow = await store_sqlite.get_flow("flow-clean", SESSION)
    flow["state"]["steps"][0]["status"] = "done"
    flow["state"]["steps"][1]["status"] = "blocked"
    flow["state"]["steps"][1].pop("child_session_key", None)
    await store_sqlite.update_flow(
        "flow-clean", flow["expected_revision"], session_id=SESSION, state=flow["state"]
    )
    assert resolve_deferred_cleanup_decision(run_for("tail", "a")) == (
        False,
        "chain_fork_pending",
    )

    flow = await store_sqlite.get_flow("flow-clean", SESSION)
    flow["state"]["steps"][1]["status"] = "done"
    flow["state"]["steps"][1]["child_session_key"] = "child-b"
    flow["state"]["steps"][2]["status"] = "done"
    flow["state"]["steps"][2]["child_session_key"] = "child-c"
    await store_sqlite.update_flow(
        "flow-clean", flow["expected_revision"], session_id=SESSION, state=flow["state"]
    )
    assert resolve_deferred_cleanup_decision(run_for("tail", "a")) == (True, "not_required")


def test_evidence_ledger_filters_by_step_id_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(tmp_path / "evidence.db"))
    EvidenceLedger.for_session("child").append(
        kind="test", command="pytest a", status="passed", flow_id="flow-1", step_id="a"
    )
    EvidenceLedger.for_session("child").append(
        kind="test", command="pytest b", status="passed", flow_id="flow-1", step_id="b"
    )
    all_rows = EvidenceLedger.read_for_flow("flow-1")
    assert len(all_rows) == 2
    only_a = EvidenceLedger.read_for_flow("flow-1", step_id="a")
    assert [r["command"] for r in only_a] == ["pytest a"]


@pytest.mark.asyncio
async def test_judge_failed_retry_continues_same_session(isolated_db, monkeypatch):
    from agent.tools.subagent.registry import memory as run_memory
    from agent.tools.subagent.spawn.completion_judge import CompletionVerdict
    from agent.tools.subagent.types.registry import (
        CompletionState,
        ExecutionState,
        RunOutcome,
        RunOutcomeStatus,
    )

    monkeypatch.setitem(TASKFLOW_INFRA, "chain_session_reuse_enabled", True)
    tools = _tools()
    await _make_flow(
        tools,
        [
            {"step_id": "a", "task": "A", "depends_on": [], "status": "ready"},
            {
                "step_id": "b",
                "task": "B",
                "depends_on": ["a"],
                "status": "blocked",
                "judge_criteria": "must pass",
            },
        ],
    )
    spawned: list[dict] = []
    continued: list[dict] = []

    async def fake_dispatch(task, requester_session_key, **kwargs):
        spawned.append({"task": task, **kwargs})
        return "agent:main:subagent:chain-a"

    async def fake_continue(chain_session_key, task, requester_session_key, **kwargs):
        continued.append({"chain": chain_session_key, "task": task, **kwargs})
        return chain_session_key

    monkeypatch.setattr(dispatch_mod, "dispatch_child", fake_dispatch)
    monkeypatch.setattr(dispatch_mod, "continue_subagent_session", fake_continue)
    await tool_coroutine(tools["taskflow_dispatch"])(
        session_id=SESSION, flow_id="flow-chain", step_ids=["a"]
    )
    await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="a", result="A done"
    )
    assert len(continued) == 1
    run_memory.set_run(
        SubagentRunRecord(
            run_id="run-b-1",
            child_session_key="agent:main:subagent:chain-a",
            requester_session_key=f"agent:main:session:{SESSION}",
            task="B",
            flow_id="flow-chain",
            step_id="b",
            chain_id="chain:a",
            chain_position="tail",
            execution=ExecutionState(
                status=ExecutionStatus.TERMINAL,
                outcome=RunOutcome(status=RunOutcomeStatus.OK),
            ),
            completion=CompletionState(
                required=True,
                result_text="bad result",
                judge_verdict=CompletionVerdict.FAILED.value,
                judge_feedback="missing details",
            ),
        )
    )
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION,
        flow_id="flow-chain",
        step_id="b",
        child_session_key="agent:main:subagent:chain-a",
        result="bad result",
    )
    assert "judge: FAILED RETRY" in out, out
    assert len(continued) == 2
    assert continued[1]["chain"] == "agent:main:subagent:chain-a"
    assert "missing details" in continued[1]["task"]
    assert len(spawned) == 1
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    step_b = next(s for s in flow["state"]["steps"] if s["step_id"] == "b")
    assert step_b["status"] == "dispatched"
    assert step_b["child_session_key"] == "agent:main:subagent:chain-a"
    assert step_b["retry_count"] == 1
    run_memory.clear()


@pytest.mark.asyncio
async def test_timeout_replacement_allocates_new_session_and_updates_chain_map(
    isolated_db, monkeypatch
):
    from agent.tools.subagent.registry import memory as run_memory

    monkeypatch.setitem(TASKFLOW_INFRA, "chain_session_reuse_enabled", True)
    tools = _tools()
    await _make_flow(
        tools,
        [
            {"step_id": "a", "task": "A", "depends_on": [], "status": "ready"},
            {
                "step_id": "b",
                "task": "B",
                "depends_on": ["a"],
                "status": "blocked",
                "retry_policy": {"max_retries": 1, "retry_delay_seconds": 0.0, "retry_on": []},
            },
        ],
    )
    spawned: list[dict] = []
    keys = iter(
        [
            "agent:main:subagent:chain-a",
            "agent:main:subagent:replacement-b",
        ]
    )

    async def fake_dispatch(task, requester_session_key, **kwargs):
        spawned.append({"task": task, **kwargs})
        return next(keys)

    async def fake_continue(chain_session_key, task, requester_session_key, **kwargs):
        return chain_session_key

    monkeypatch.setattr(dispatch_mod, "dispatch_child", fake_dispatch)
    monkeypatch.setattr(dispatch_mod, "continue_subagent_session", fake_continue)
    await tool_coroutine(tools["taskflow_dispatch"])(
        session_id=SESSION, flow_id="flow-chain", step_ids=["a"]
    )
    await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION, flow_id="flow-chain", step_id="a", result="A done"
    )
    run_memory.clear()
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=SESSION,
        flow_id="flow-chain",
        step_id="b",
        child_session_key="agent:main:subagent:chain-a",
        result="timeout while running tests",
        step_outcome="failure",
    )
    assert "re-dispatched" in out, out
    flow = await store_sqlite.get_flow("flow-chain", SESSION)
    step_b = next(s for s in flow["state"]["steps"] if s["step_id"] == "b")
    assert step_b["child_session_key"] == "agent:main:subagent:replacement-b"
    assert flow["state"]["chain_session_keys"]["chain:a"] == "agent:main:subagent:replacement-b"
    assert "agent:main:subagent:chain-a" in flow["state"]["chain_retired_session_keys"]
    run_memory.clear()
