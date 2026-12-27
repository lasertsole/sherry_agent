"""Contract gate for the subagent registry module-level patch surface.

D24's incremental remediation must not relocate or rename the module-level
concurrency primitives / record dicts: ~114 existing tests monkeypatch these
attributes directly, and ``_runs`` / ``_lock`` are referenced hundreds of times.
This test pins the patch surface so any future step that tries to fold state into
``SubagentRunRecord`` fails loudly instead of silently breaking callers.

This is a read-only assertion test; it mutates no state and acquires no locks.
"""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from dataclasses import fields
from types import ModuleType

import pytest

from agent.tools.subagent.registry import (
    SubagentRunView,
    __all__ as registry_exports,
    completion,
    completion_events,
    lifecycle,
    memory,
    session_state,
    settle_wake,
    state,
    store_sqlite,
    task_refs,
    work_admission,
    yield_events,
)

pytestmark = [pytest.mark.unit]

#: (module, attribute, expected runtime type). These are the module-level
#: dictionaries, sets, locks, Events and Task handles that callers/tests patch.
PATCH_SURFACE: list[tuple[ModuleType, str, type]] = [
    (memory, "_runs", OrderedDict),
    (memory, "_lock", threading.Lock),
    (task_refs, "_task_refs", dict),
    (yield_events, "_yield_events", dict),
    (session_state, "_HITL_PENDING", set),
    (session_state, "_HITL_LOCK", threading.Lock),
    (session_state, "_busy_wake_hub", completion_events.WakeRegistry),
    (session_state, "_hook_misses_logged", set),
    (lifecycle, "_terminal_locks", dict),
    (lifecycle, "_cleanup_generations", dict),
    (lifecycle, "_deferred_cleanup_timers", dict),
    (work_admission, "_root_work_tasks", set),
    (completion, "_ended_hook_in_flight", set),
    (state, "_persist_lock", asyncio.Lock),
    (store_sqlite, "_init_lock", asyncio.Lock),
    (settle_wake, "_settle_wake_batch", settle_wake.RequesterSettleWakeBatch),
]


@pytest.mark.parametrize(
    ("module", "attr", "expected_type"),
    PATCH_SURFACE,
    ids=[f"{m.__name__.rsplit('.', 1)[-1]}.{a}" for m, a, _ in PATCH_SURFACE],
)
def test_module_level_patch_surface_is_preserved(
    module: ModuleType, attr: str, expected_type: type
):
    assert hasattr(module, attr), f"D24 must preserve {module.__name__}.{attr}"
    assert isinstance(getattr(module, attr), expected_type)


def test_run_view_exports_and_stored_fields_are_stable():
    assert {
        "SubagentRunView",
        "get_run_view",
        "get_run_view_by_child_session_key",
        "list_run_views",
    } <= set(registry_exports)
    assert [f.name for f in fields(SubagentRunView)] == [
        "run",
        "has_live_task",
        "has_yield_event",
        "is_hitl_pending",
        "is_superseded",
    ]


def test_run_view_derived_properties_are_read_only():
    for name in (
        "execution_status",
        "delivery_status",
        "is_live",
        "has_ended",
        "is_delivery_terminal",
    ):
        prop = getattr(SubagentRunView, name)
        assert isinstance(prop, property)
        assert prop.fset is None
