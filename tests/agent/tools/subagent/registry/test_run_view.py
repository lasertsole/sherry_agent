"""Read-only aggregated run view: D24 incremental step without state relocation."""

from __future__ import annotations

import pytest

from agent.tools.subagent.registry import (
    SubagentRunView,
    __all__ as registry_exports,
    clear,
    get_run_view,
    get_run_view_by_child_session_key,
    list_run_views,
)
from agent.tools.subagent.registry import session_state, task_refs, yield_events
from agent.tools.subagent.registry.memory import set_run
from agent.tools.subagent.types.registry import SubagentRunRecord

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
    task_refs._task_refs["r1"] = object()
    yield_events._yield_events[run.child_session_key] = object()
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

    assert get_run_view("r1").is_superseded is True
    assert get_run_view("r2").is_superseded is False


def test_module_level_patch_contracts_remain_effective(monkeypatch: pytest.MonkeyPatch):
    run = _make_run("r1")
    monkeypatch.setattr(task_refs, "_task_refs", {"r1": object()})
    monkeypatch.setattr(yield_events, "_yield_events", {run.child_session_key: object()})
    monkeypatch.setattr(session_state, "_HITL_PENDING", {run.child_session_key})

    view = get_run_view("r1")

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
