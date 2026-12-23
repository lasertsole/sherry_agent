"""Tests for the strict-subset Any ratchet gate (audit 1.2, B4-B8)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "checks"))

import check_strict_subset as gate  # noqa: E402

pytestmark = pytest.mark.unit


def test_baseline_is_checked_in_and_consistent() -> None:
    baseline = gate._load_baseline()
    assert baseline["total"] >= 0
    assert sum((baseline.get("by_rule") or {}).values()) == baseline["total"]


def test_measure_on_real_config_matches_baseline_floor() -> None:
    measured = gate.measure()
    assert measured["total"] <= gate._load_baseline()["total"]
    assert set(measured["by_rule"]) <= gate.STRICT_RULES


def test_gate_passes_when_debt_is_at_or_below_baseline(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    baseline = gate._load_baseline()
    monkeypatch.setattr(gate, "measure", lambda: {"total": baseline["total"], "by_rule": {}})
    assert gate.main([]) == 0
    assert "OK" in capsys.readouterr().out


def test_gate_fails_when_any_debt_grows(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    baseline = gate._load_baseline()
    monkeypatch.setattr(
        gate,
        "measure",
        lambda: {"total": baseline["total"] + 1, "by_rule": {"reportAny": 1}},
    )
    assert gate.main([]) == 1
    assert "FAILED" in capsys.readouterr().err


def test_update_rewrites_baseline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "baseline.json"
    target.write_text('{"total": 10, "by_rule": {}}', encoding="utf-8")
    monkeypatch.setattr(gate, "BASELINE", target)
    monkeypatch.setattr(gate, "measure", lambda: {"total": 3, "by_rule": {"reportAny": 3}})
    assert gate.main(["--update"]) == 0
    assert json.loads(target.read_text(encoding="utf-8"))["total"] == 3
