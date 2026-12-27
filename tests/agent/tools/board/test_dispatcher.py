"""Board dispatcher and reconcile tests."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent.tools.board import dispatcher, reconcile, store_sqlite

pytestmark = [pytest.mark.unit]


def _raw_spawn(calls: list[dict]):
    async def spawn(**kwargs):
        calls.append(kwargs)
        idx = len(calls)
        return SimpleNamespace(
            status="accepted",
            child_session_key=f"agent:main:subagent:c{idx}",
            run_id=f"run-{idx}",
        )

    return spawn


def test_dispatch_claims_once_and_injects_parent_context():
    calls: list[dict] = []
    store_sqlite.create_task("default", "P", "parent body", task_id="p1")
    store_sqlite.create_task("default", "C", "child body", task_id="c1", depends_on=["p1"])
    first = asyncio.run(dispatcher.dispatch_once("default", spawn_fn=_raw_spawn(calls)))
    assert [r.task_id for r in first] == ["p1"]
    assert len(calls) == 1
    assert "## Board Task" in calls[0]["task"]
    assert calls[0]["board_id"] == "default" and calls[0]["board_task_id"] == "p1"
    task = store_sqlite.get_task("default", "p1")
    assert task["column"] == "running" and task["run_id"] == "run-1"
    assert task["claim_owner"] is None
    # Dependent stays queued until parent done.
    second = asyncio.run(dispatcher.dispatch_once("default", spawn_fn=_raw_spawn(calls)))
    assert second == [] and len(calls) == 1


def test_dispatch_narrowed_to_one_task_leaves_others_queued():
    calls: list[dict] = []
    store_sqlite.create_task("default", "A", "", task_id="a1")
    store_sqlite.create_task("default", "B", "", task_id="b1")
    out = asyncio.run(dispatcher.dispatch_once("default", spawn_fn=_raw_spawn(calls), task_id="b1"))
    assert [r.task_id for r in out] == ["b1"]
    assert store_sqlite.get_task("default", "a1")["column"] == "queued"


def test_dispatch_spawn_failure_blocks_and_releases(monkeypatch):
    async def bad(**_kwargs):
        return SimpleNamespace(status="forbidden", error="no lane", child_session_key="", run_id="")

    store_sqlite.create_task("default", "P", "", task_id="p1")
    out = asyncio.run(dispatcher.dispatch_once("default", spawn_fn=bad))
    assert out[0].status == "blocked"
    task = store_sqlite.get_task("default", "p1")
    assert task["column"] == "blocked" and task["claim_owner"] is None
    assert "spawn failed" in (task["terminal_reason"] or "")


def test_reconcile_done_snapshot_and_unblocks_child(monkeypatch):
    async def spawn(**kwargs):
        return SimpleNamespace(
            status="accepted",
            child_session_key="agent:main:subagent:c1",
            run_id="run-1",
        )

    store_sqlite.create_task("default", "P", "", task_id="p1")
    store_sqlite.create_task("default", "C", "", task_id="c1", depends_on=["p1"])
    asyncio.run(dispatcher.dispatch_once("default", spawn_fn=spawn))
    from agent.tools.subagent.registry import memory
    from agent.tools.subagent.types.registry import (
        CompletionState,
        ExecutionState,
        ExecutionStatus,
        RunOutcome,
        RunOutcomeStatus,
        SubagentRunRecord,
    )

    run = SubagentRunRecord(
        run_id="run-1",
        child_session_key="agent:main:subagent:c1",
        requester_session_key="req",
        task="t",
        execution=ExecutionState(
            status=ExecutionStatus.TERMINAL,
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
        ),
        completion=CompletionState(required=True, result_text="parent done", handoff={"x": 1}),
    )
    memory.set_run(run)
    stats = asyncio.run(reconcile.reconcile_board_tasks("default"))
    assert stats["done"] == 1
    done = store_sqlite.get_task("default", "p1")
    assert done["column"] == "done"
    assert done["metadata"]["result"] == "parent done"

    # Child now dispatches and receives parent snapshot in task prompt.
    seen: list[dict] = []
    asyncio.run(dispatcher.dispatch_once("default", spawn_fn=_raw_spawn(seen)))
    assert seen and "parent done" in seen[0]["task"]


def test_reconcile_expired_unspawned_claim_reclaimed(monkeypatch):
    store_sqlite.create_task("default", "P", "", task_id="p1")
    store_sqlite.claim_task("default", "p1", "dead-owner", ttl_seconds=0.001)
    import time

    time.sleep(0.01)
    stats = asyncio.run(reconcile.reconcile_board_tasks("default"))
    assert stats["reclaimed"] == 1
    task = store_sqlite.get_task("default", "p1")
    assert task["claim_owner"] is None and task["column"] == "queued"


def test_reconcile_failed_run_blocks_and_flow_backed_done(monkeypatch):
    store_sqlite.create_task("default", "P", "", task_id="p1")
    store_sqlite.claim_task("default", "p1", "o", 60)
    store_sqlite.mark_task_running("default", "p1", "run-fail")
    from agent.tools.subagent.registry import memory
    from agent.tools.subagent.types.registry import (
        ExecutionState,
        ExecutionStatus,
        RunOutcome,
        RunOutcomeStatus,
        SubagentRunRecord,
    )

    memory.set_run(
        SubagentRunRecord(
            run_id="run-fail",
            child_session_key="agent:main:subagent:f",
            requester_session_key="req",
            task="t",
            execution=ExecutionState(
                status=ExecutionStatus.TERMINAL,
                outcome=RunOutcome(status=RunOutcomeStatus.ERROR, error="boom"),
            ),
        )
    )
    stats = asyncio.run(reconcile.reconcile_board_tasks("default"))
    assert stats["blocked"] == 1
    assert store_sqlite.get_task("default", "p1")["terminal_reason"] == "run_boom"

    # Flow-backed task with a terminal done flow is marked done.
    store_sqlite.create_task("default", "F", "", task_id="f1")
    store_sqlite.claim_task("default", "f1", "o", 60)
    store_sqlite.mark_task_running("default", "f1", "run-f", flow_id="flow-1")
    monkeypatch.setattr(
        "agent.tools.taskflow.registry.store_sqlite.get_flow_by_id_sync",
        lambda flow_id: {"flow_id": flow_id, "status": "done"} if flow_id == "flow-1" else None,
    )
    stats = asyncio.run(reconcile.reconcile_board_tasks("default"))
    assert stats["done"] == 1
    assert store_sqlite.get_task("default", "f1")["column"] == "done"
