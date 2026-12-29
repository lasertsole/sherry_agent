"""Read-only aggregated run view: D24 incremental step without state relocation."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from agent.tools.subagent.registry import (
    SubagentRunView,
    __all__ as registry_exports,
    clear,
    get_run_view,
    get_run_view_by_child_session_key,
    list_run_views,
)
from agent.tools.subagent.registry import (
    delivery_state,
    helpers,
    session_state,
    task_refs,
    yield_events,
)
from agent.tools.subagent.registry.memory import set_run
from agent.tools.subagent.types.registry import (
    CompletionDeliveryState,
    DeliveryStatus,
    ExecutionState,
    ExecutionStatus,
    SubagentRunRecord,
)

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean():
    clear()
    yield
    clear()
    task_refs._task_refs.clear()
    yield_events._yield_events.clear()
    with session_state._HITL_LOCK:
        session_state._HITL_PENDING.clear()


def _make_run(
    run_id: str, *, generation: int = 1, child_session_key: str | None = None
) -> SubagentRunRecord:
    run = SubagentRunRecord(
        run_id=run_id,
        child_session_key=child_session_key or f"agent:main:subagent:{run_id}",
        requester_session_key="agent:main:session:requester",
        task=f"task {run_id}",
        generation=generation,
    )
    set_run(run)
    return run


def test_run_view_api_is_exported_from_registry_root():
    assert {
        "SubagentRunView",
        "get_run_view",
        "get_run_view_by_child_session_key",
        "list_run_views",
    } <= set(registry_exports)


def test_missing_run_returns_none():
    assert get_run_view("missing") is None
    assert get_run_view_by_child_session_key("agent:main:subagent:missing") is None
    assert list_run_views() == []


def test_aggregates_state_across_modules_without_mutation():
    run = _make_run("r1", generation=1)
    task_refs._task_refs["r1"] = cast("asyncio.Task", object())
    yield_events._yield_events[run.child_session_key] = cast("asyncio.Event", object())
    session_state.set_hitl_pending(run.child_session_key, True)
    before = (
        len(task_refs._task_refs),
        len(yield_events._yield_events),
        len(session_state._HITL_PENDING),
    )

    view = get_run_view("r1")

    assert isinstance(view, SubagentRunView)
    assert view.run.run_id == "r1"
    assert view.has_live_task is True
    assert view.has_yield_event is True
    assert view.is_hitl_pending == session_state.is_hitl_pending(run.child_session_key)
    assert view.is_superseded is False
    assert (
        len(task_refs._task_refs),
        len(yield_events._yield_events),
        len(session_state._HITL_PENDING),
    ) == before


def test_superseded_flag_reads_generation_module():
    _make_run("r1", generation=1, child_session_key="agent:main:subagent:shared")
    _make_run("r2", generation=2, child_session_key="agent:main:subagent:shared")

    v1 = get_run_view("r1")
    v2 = get_run_view("r2")
    assert v1 is not None and v1.is_superseded is True
    assert v2 is not None and v2.is_superseded is False


def test_module_level_patch_contracts_remain_effective(monkeypatch: pytest.MonkeyPatch):
    run = _make_run("r1")
    monkeypatch.setattr(task_refs, "_task_refs", {"r1": object()})
    monkeypatch.setattr(yield_events, "_yield_events", {run.child_session_key: object()})
    monkeypatch.setattr(session_state, "_HITL_PENDING", {run.child_session_key})

    view = get_run_view("r1")

    assert view is not None
    assert view.has_live_task is True
    assert view.has_yield_event is True
    assert view.is_hitl_pending is True


def test_lookup_by_child_session_key_and_listing():
    _make_run("r1", generation=1)
    newer = _make_run("r2", generation=2)

    by_key = get_run_view_by_child_session_key(newer.child_session_key)
    assert by_key is not None
    assert by_key.run.run_id == "r2"
    assert {view.run.run_id for view in list_run_views()} == {"r1", "r2"}


def test_derived_properties_match_pure_helpers():
    run = _make_run("r1")
    view = get_run_view("r1")
    assert view is not None

    assert view.execution_status == ExecutionStatus.RUNNING
    assert view.delivery_status == DeliveryStatus.NOT_REQUIRED
    assert view.is_live == helpers.is_live_unended_run(run) is True
    assert view.has_ended == helpers.has_run_ended(run) is False
    assert view.is_delivery_terminal == delivery_state.is_delivery_terminal(run) is False


@pytest.mark.parametrize("status", list(ExecutionStatus))
def test_derived_execution_flags_cover_every_execution_status(status: ExecutionStatus):
    run = _make_run("r1")
    set_run(run.model_copy(update={"execution": ExecutionState(status=status)}))

    view = get_run_view("r1")
    assert view is not None
    assert view.execution_status == status
    assert view.is_live == helpers.is_live_unended_run(view.run)
    assert view.has_ended == helpers.has_run_ended(view.run)


@pytest.mark.parametrize("status", list(DeliveryStatus))
def test_derived_delivery_terminal_covers_every_delivery_status(status: DeliveryStatus):
    run = _make_run("r1")
    set_run(run.model_copy(update={"delivery": CompletionDeliveryState(status=status)}))

    view = get_run_view("r1")
    assert view is not None
    assert view.delivery_status == status
    assert view.is_delivery_terminal == delivery_state.is_delivery_terminal(view.run)
