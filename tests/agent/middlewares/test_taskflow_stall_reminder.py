"""taskflow_stall reminder: a paused flow stays visible until a decision.

The original plan paired ``cooldown_turns=1`` with ``only_if_changed=True``;
the change-gate then suppressed an unchanged stall forever. These tests pin the
corrected design (no change gate) and the scope boundary with taskflow_status:
this source asks for a decision, it does not re-list blocked steps.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent.middlewares.reminder_catalog import (
    ReminderSource,
    registered_sources,
)
from agent.middlewares.reminder_catalog.core import resolve_injections
from agent.middlewares.reminder_catalog.sources import (
    _build_taskflow_stall_block,
    _taskflow_stall_active,
    register_default_sources,
)

pytestmark = [pytest.mark.unit]

_SESSION = "s1"


def _flow(flow_id: str, *, reason: str | None = None) -> dict[str, Any]:
    state: dict[str, Any] = {"steps": []}
    if reason is not None:
        state["pause_reason"] = reason
    return {"flow_id": flow_id, "status": "running", "state": state}


@pytest.fixture
def flows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Patch the sync flow reader at its source module; no DB touched."""
    import agent.tools.taskflow.registry.store_sqlite as store

    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(store, "get_active_flows_sync", lambda _sid: rows)
    return rows


def _source() -> ReminderSource:
    register_default_sources()
    return registered_sources()["taskflow_stall"]


def test_inactive_when_no_paused_flow(flows: list[dict[str, Any]]) -> None:
    flows.append(_flow("flow-ok"))
    assert _taskflow_stall_active(_SESSION, {}) is False
    assert _build_taskflow_stall_block(_SESSION) == ""


def test_active_and_content_names_flow_and_reason(flows: list[dict[str, Any]]) -> None:
    flows.append(_flow("flow-1", reason="structural_deadlock"))

    assert _taskflow_stall_active(_SESSION, {}) is True
    text = _build_taskflow_stall_block(_SESSION)
    assert "flow-1" in text
    assert "structural_deadlock" in text
    assert "taskflow(action='replan')" in text
    assert "taskflow(action='cancel')" in text


def test_scope_boundary_does_not_relist_blocked_steps(
    flows: list[dict[str, Any]],
) -> None:
    """taskflow_status owns the board; this source only asks for a decision."""
    flows.append(
        {
            "flow_id": "flow-1",
            "status": "running",
            "state": {
                "pause_reason": "structural_deadlock",
                "steps": [
                    {"step_id": "step-a", "status": "blocked", "block_reason": "upstream failed"}
                ],
            },
        }
    )
    text = _build_taskflow_stall_block(_SESSION)
    assert "step-a" not in text
    assert "upstream failed" not in text


def test_only_three_paused_flows_are_listed(flows: list[dict[str, Any]]) -> None:
    flows.extend(_flow(f"flow-{i}", reason="structural_deadlock") for i in range(5))
    text = _build_taskflow_stall_block(_SESSION)
    assert text.count("paused (structural_deadlock)") == 3


def test_injected_every_turn_while_stall_persists(
    flows: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: cooldown=1 alone is not enough with the change gate on."""
    flows.append(_flow("flow-1", reason="structural_deadlock"))

    import agent.middlewares.reminder_catalog.core as core_mod

    source = _source()
    assert source.only_if_changed is False
    assert source.cooldown_turns == 1
    monkeypatch.setattr(core_mod, "_SOURCES", {"taskflow_stall": source})
    monkeypatch.setattr(core_mod, "_THROTTLE_STATE", {})

    first = resolve_injections(_SESSION, {}, current_turn=1)
    second = resolve_injections(_SESSION, {}, current_turn=2)
    third = resolve_injections(_SESSION, {}, current_turn=3)
    assert "taskflow_stall" in first and "taskflow_stall" in second and "taskflow_stall" in third
    assert first["taskflow_stall"] == second["taskflow_stall"] == third["taskflow_stall"]


def test_stops_injecting_once_pause_cleared(
    flows: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    flows.append(_flow("flow-1", reason="structural_deadlock"))

    import agent.middlewares.reminder_catalog.core as core_mod

    source = _source()
    monkeypatch.setattr(core_mod, "_SOURCES", {"taskflow_stall": source})
    monkeypatch.setattr(core_mod, "_THROTTLE_STATE", {})

    assert "taskflow_stall" in resolve_injections(_SESSION, {}, current_turn=1)
    flows.clear()  # the decision cleared pause_reason; flow no longer active
    assert "taskflow_stall" not in resolve_injections(_SESSION, {}, current_turn=2)


def test_fail_closed_on_reader_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.tools.taskflow.registry.store_sqlite as store

    def boom(*_args: Any) -> None:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(store, "get_active_flows_sync", boom)
    assert _taskflow_stall_active(_SESSION, {}) is False
    assert _build_taskflow_stall_block(_SESSION) == ""
