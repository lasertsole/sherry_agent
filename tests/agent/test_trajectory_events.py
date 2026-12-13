"""Gate / experience event helpers: kind, payload and bounded reasons."""

from __future__ import annotations

import pytest

from agent.trajectory_events import record_experience_event, record_gate_event
from runtime import hooks

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def captured() -> list[tuple[str, str, dict]]:
    events: list[tuple[str, str, dict]] = []
    hooks.register(
        hooks.RECORD_TRAJECTORY_EVENT,
        lambda session_id, kind, payload: events.append((session_id, kind, payload)),
    )
    yield events
    hooks.unregister(hooks.RECORD_TRAJECTORY_EVENT)


def test_gate_event_payload(captured) -> None:
    record_gate_event("s1", "unresolved_steps", False, "blocked step", flow_id="f1", count=2)

    session_id, kind, payload = captured[0]
    assert (session_id, kind) == ("s1", "gate")
    assert payload == {
        "gate": "unresolved_steps",
        "passed": False,
        "reason": "blocked step",
        "flow_id": "f1",
        "count": 2,
    }


def test_experience_event_payload(captured) -> None:
    record_experience_event("s1", "ptc", "prefill", False, "status=partial", calls=3)

    _session_id, kind, payload = captured[0]
    assert kind == "experience"
    assert payload == {
        "system": "ptc",
        "action": "prefill",
        "ok": False,
        "reason": "status=partial",
        "calls": 3,
    }


def test_reason_and_detail_strings_are_bounded(captured) -> None:
    record_gate_event("s1", "taskflow_finish", False, "x" * 5000, detail="y" * 5000)

    payload = captured[0][2]
    assert len(payload["reason"]) <= 500
    assert len(payload["detail"]) <= 500
