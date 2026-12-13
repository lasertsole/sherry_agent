"""Eval-side event ledger wraps the trajectory recorder without losing events."""

from __future__ import annotations

import pytest

from evals.shared import event_ledger
from runtime import hooks

pytestmark = [pytest.mark.unit]


def test_install_wraps_the_previous_recorder_and_records_everything() -> None:
    stored: list[tuple[str, str, dict]] = []
    hooks.register(
        hooks.RECORD_TRAJECTORY_EVENT,
        lambda sid, kind, payload: stored.append((sid, kind, payload)),
    )
    ledger = event_ledger.EventLedger()
    try:
        event_ledger.install(ledger)
        hooks.resolve(hooks.RECORD_TRAJECTORY_EVENT)("s1", "gate", {"gate": "x", "passed": True})
    finally:
        event_ledger.uninstall()

    assert stored == [("s1", "gate", {"gate": "x", "passed": True})], "store recorder kept"
    assert ledger.snapshot("s1")[0]["kind"] == "gate"


def test_events_outside_a_turn_still_reach_the_ledger() -> None:
    """The store recorder may drop events without a turn scope; the ledger must not."""
    hooks.unregister(hooks.RECORD_TRAJECTORY_EVENT)
    ledger = event_ledger.EventLedger()
    try:
        event_ledger.install(ledger)
        hooks.resolve(hooks.RECORD_TRAJECTORY_EVENT)("s2", "experience", {"system": "ptc"})
    finally:
        event_ledger.uninstall()

    assert ledger.snapshot("s2")[0]["payload"] == {"system": "ptc"}


def test_uninstall_restores_the_previous_recorder() -> None:
    previous = lambda *args: None  # noqa: E731 - identity check only
    hooks.register(hooks.RECORD_TRAJECTORY_EVENT, previous)
    try:
        event_ledger.install(event_ledger.EventLedger())
        event_ledger.uninstall()
        assert hooks.resolve(hooks.RECORD_TRAJECTORY_EVENT) is previous
    finally:
        hooks.unregister(hooks.RECORD_TRAJECTORY_EVENT)
