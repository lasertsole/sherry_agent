"""Completion coalescing: one main continuation per dispatch wave.

While another step in the same TaskFlow is still DISPATCHED, an intermediate
completion only parks in the steering queue (no EventBus dual-path, no
auto-turn). The last completion wakes the main agent once; its turn drains
every queued result.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent.tools.subagent.announce import delivery as dl
from agent.tools.subagent.announce.dispatch import AnnounceDeliveryResult
from agent.tools.subagent.announce.idempotency import build_idempotency_key
from agent.tools.subagent.registry.memory import clear as clear_registry_memory
from agent.tools.subagent.registry.pending_injections import PendingInjectionStore
from agent.tools.subagent.types.registry import (
    CompletionState,
    ExecutionState,
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)

pytestmark = pytest.mark.unit


def _make_run(**overrides: Any) -> SubagentRunRecord:
    defaults: dict[str, Any] = dict(
        run_id="run-coalesce-1",
        child_session_key="agent:main:subagent:uuid-9",
        requester_session_key="agent:main:session:p1",
        task="test task",
        label="worker-1",
        flow_id="flow-coalesce",
        execution=ExecutionState(
            status=ExecutionStatus.TERMINAL,
            outcome=RunOutcome(status=RunOutcomeStatus.OK),
        ),
        completion=CompletionState(required=True, result_text="All done"),
    )
    defaults.update(overrides)
    return SubagentRunRecord(**defaults)


@pytest.fixture(autouse=True)
def _seams(monkeypatch, tmp_path):
    calls: dict[str, list] = {"steering": [], "turns": [], "detect": []}
    state = {"busy": False, "ws": True, "turn_outcome": "triggered"}

    async def fake_enqueue_steering(session_key, injection, **_kwargs):
        calls["steering"].append((session_key, injection))

    async def fake_trigger_auto_turn(session_key, injection):
        calls["turns"].append((session_key, injection))
        return SimpleNamespace(outcome=state["turn_outcome"])

    def fake_detect_state(session_key):
        calls["detect"].append(session_key)
        return SimpleNamespace(
            session_id=session_key,
            busy=state["busy"],
            reason="ws_task" if state["busy"] else "idle",
        )

    def fake_get_bound_websocket(session_id):
        return SimpleNamespace(id=session_id) if state["ws"] else None

    store = PendingInjectionStore(db_path=tmp_path / "pending.db")
    monkeypatch.setattr(dl, "_enqueue_steering", fake_enqueue_steering)
    monkeypatch.setattr(dl, "_trigger_auto_turn", fake_trigger_auto_turn)
    monkeypatch.setattr(dl, "_detect_session_state", fake_detect_state)
    monkeypatch.setattr(dl, "_get_bound_websocket", fake_get_bound_websocket)
    monkeypatch.setattr(dl, "_get_injection_store", lambda: store)

    clear_registry_memory()
    dl._delivered_keys.clear()
    dl._delivery_mirror.clear()
    yield {"calls": calls, "state": state, "store": store}
    clear_registry_memory()
    dl._delivered_keys.clear()
    dl._delivery_mirror.clear()


@pytest.mark.asyncio
async def test_remaining_step_coalesces_to_steering_only(_seams, monkeypatch):
    run = _make_run()
    monkeypatch.setattr(dl, "_remaining_dispatched_steps", AsyncMock(return_value=1))

    await dl._maybe_route_third_path(run, AnnounceDeliveryResult(success=True))

    assert len(_seams["calls"]["steering"]) == 1
    bare, msg = _seams["calls"]["steering"][0]
    assert bare == "p1"
    assert msg.content.startswith("[subagent:worker-1 completed]")
    assert _seams["calls"]["turns"] == []
    assert _seams["calls"]["detect"] == []


@pytest.mark.asyncio
async def test_last_completion_triggers_auto_turn(_seams, monkeypatch):
    run = _make_run()
    monkeypatch.setattr(dl, "_remaining_dispatched_steps", AsyncMock(return_value=0))

    await dl._maybe_route_third_path(run, AnnounceDeliveryResult(success=True))

    assert len(_seams["calls"]["turns"]) == 1
    assert _seams["calls"]["steering"] == []
    assert _seams["calls"]["detect"] == ["p1"]


@pytest.mark.asyncio
async def test_remaining_dispatched_helper_requires_enabled_main_flow(monkeypatch):
    from agent.tools.taskflow.registry import store_sqlite

    monkeypatch.setattr(store_sqlite, "count_dispatched_steps", AsyncMock(return_value=2))
    monkeypatch.setitem(dl.SUBAGENT_INFRA, "completion_coalesce_enabled", True)

    assert await dl._remaining_dispatched_steps(_make_run()) == 2
    assert await dl._remaining_dispatched_steps(_make_run(flow_id=None)) == 0
    assert (
        await dl._remaining_dispatched_steps(
            _make_run(requester_session_key="agent:main:subagent:parent")
        )
        == 0
    )

    monkeypatch.setitem(dl.SUBAGENT_INFRA, "completion_coalesce_enabled", False)
    assert await dl._remaining_dispatched_steps(_make_run()) == 0


@pytest.mark.asyncio
async def test_deliver_impl_skips_eventbus_dispatch_while_steps_remain(_seams, monkeypatch):
    from agent.tools.subagent import registry as subagent_registry

    run = _make_run()
    dispatched = {"called": 0}

    async def fake_dispatch(run_arg, deliver_fn):
        dispatched["called"] += 1
        return AnnounceDeliveryResult(success=True)

    async def fake_auto_resume(run_arg):
        return False

    third_path = AsyncMock()
    monkeypatch.setattr(dl, "_is_already_delivered", lambda _run: False)
    monkeypatch.setattr(dl, "_check_delivery_mirror", lambda _run: False)
    monkeypatch.setattr(subagent_registry, "count_pending_descendant_runs", lambda _key: 0)
    monkeypatch.setattr(subagent_registry, "mark_delivery_in_progress", lambda _run: _run)
    monkeypatch.setattr(subagent_registry, "mark_delivery_delivered", lambda _run: _run)
    monkeypatch.setattr(subagent_registry, "set_run_durable", lambda _run: None)
    monkeypatch.setattr(dl, "_try_auto_resume_taskflow", fake_auto_resume)
    monkeypatch.setattr(dl, "_remaining_dispatched_steps", AsyncMock(return_value=2))
    monkeypatch.setattr(dl, "run_announce_dispatch", fake_dispatch)
    monkeypatch.setattr(dl, "_maybe_route_third_path", third_path)

    result = await dl._deliver_subagent_announcement_impl(run)

    assert result.success is True
    assert result.dispatch_path == ["coalesced"]
    assert dispatched["called"] == 0
    third_path.assert_awaited_once()
    assert build_idempotency_key(run.run_id, run.generation) in dl._delivered_keys


@pytest.mark.asyncio
async def test_deliver_impl_runs_normal_dispatch_on_last_completion(_seams, monkeypatch):
    from agent.tools.subagent import registry as subagent_registry

    run = _make_run()
    dispatched = {"called": 0}

    async def fake_dispatch(run_arg, deliver_fn):
        dispatched["called"] += 1
        return AnnounceDeliveryResult(success=True, dispatch_path=["direct-primary"])

    async def fake_auto_resume(run_arg):
        return False

    third_path = AsyncMock()
    monkeypatch.setattr(dl, "_is_already_delivered", lambda _run: False)
    monkeypatch.setattr(dl, "_check_delivery_mirror", lambda _run: False)
    monkeypatch.setattr(subagent_registry, "count_pending_descendant_runs", lambda _key: 0)
    monkeypatch.setattr(subagent_registry, "mark_delivery_in_progress", lambda _run: _run)
    monkeypatch.setattr(subagent_registry, "mark_delivery_delivered", lambda _run: _run)
    monkeypatch.setattr(subagent_registry, "set_run_durable", lambda _run: None)
    monkeypatch.setattr(dl, "_try_auto_resume_taskflow", fake_auto_resume)
    monkeypatch.setattr(dl, "_remaining_dispatched_steps", AsyncMock(return_value=0))
    monkeypatch.setattr(dl, "run_announce_dispatch", fake_dispatch)
    monkeypatch.setattr(dl, "_maybe_route_third_path", third_path)

    result = await dl._deliver_subagent_announcement_impl(run)

    assert result.success is True
    assert dispatched["called"] == 1
    third_path.assert_awaited_once()
    assert build_idempotency_key(run.run_id, run.generation) in dl._delivered_keys
