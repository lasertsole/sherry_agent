"""Tests for the eval-side tool ledger, including whole-batch observation."""

from __future__ import annotations

import pytest

from evals.shared import tool_ledger
from runtime import hooks

pytestmark = [pytest.mark.unit]

_HOOKS = (
    hooks.TOOL_CALL_OBSERVED,
    hooks.TOOL_BATCH_OBSERVED,
    hooks.MODEL_CALL_OBSERVED,
)


@pytest.fixture(autouse=True)
def _isolate_ledger(monkeypatch: pytest.MonkeyPatch):
    """Keep the process-level observer registrations out of adjacent tests."""
    saved = {name: hooks.resolve(name) for name in _HOOKS}
    monkeypatch.setattr(tool_ledger, "_ACTIVE", None)
    monkeypatch.setattr(tool_ledger, "_previous_observer", None)
    monkeypatch.setattr(tool_ledger, "_previous_batch_observer", None)
    try:
        yield
    finally:
        tool_ledger.uninstall()
        for name, original in saved.items():
            if original is None:
                hooks.unregister(name)
            else:
                hooks.register(name, original)


def test_record_batch_keeps_the_whole_tool_call_array() -> None:
    ledger = tool_ledger.ToolCallLedger()
    names = ["read_file", "patch_file"]

    ledger.record_batch("main", names, 2)
    snapshot = ledger.batch_snapshot("main")

    assert len(snapshot) == 1
    assert snapshot[0]["tool_names"] == ["read_file", "patch_file"]
    assert snapshot[0]["batch_size"] == 2
    names.append("terminal")
    assert snapshot[0]["tool_names"] == ["read_file", "patch_file"]
    assert ledger.batch_snapshot("main")[0]["batch_size"] == 2


def test_record_batch_normalises_names_and_size() -> None:
    ledger = tool_ledger.ToolCallLedger()

    ledger.record_batch("main", ["", "terminal"], -1)

    entry = ledger.batch_snapshot("main")[0]
    assert entry["tool_names"] == ["", "terminal"]
    assert entry["batch_size"] == 0
    assert ledger.batch_snapshot("other") == []


def test_clear_drops_batches_with_calls_and_models() -> None:
    ledger = tool_ledger.ToolCallLedger()
    ledger.record("main", "read_file", {}, {}, False, 1.0)
    ledger.record_model("main", used=1, cap=2)
    ledger.record_batch("main", ["read_file"], 1)

    ledger.clear(["main"])

    assert ledger.snapshot("main") == []
    assert ledger.model_calls("main") == 0
    assert ledger.batch_snapshot("main") == []


def test_install_registers_the_batch_hook_and_uninstall_restores_it() -> None:
    def previous(*_args: object) -> None:
        return None

    hooks.register(hooks.TOOL_BATCH_OBSERVED, previous)

    ledger = tool_ledger.install(tool_ledger.ToolCallLedger())
    observer = hooks.resolve(hooks.TOOL_BATCH_OBSERVED)
    assert observer is not None
    observer("child", ["patch_file", "terminal"], 2)

    assert ledger.batch_snapshot("child")[0]["tool_names"] == ["patch_file", "terminal"]

    tool_ledger.uninstall()
    assert hooks.resolve(hooks.TOOL_BATCH_OBSERVED) is previous
