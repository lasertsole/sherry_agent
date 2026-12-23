"""Unit tests for the risk-weighted coverage ratchet gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks import check_risk_coverage as crc

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def _registry() -> dict:
    """A tiny registry with one P0 and one P1 module."""
    return {
        "schema": 1,
        "modules": {
            "core": {
                "path": "core",
                "tier": "P0",
                "weight": 3.0,
                "evidence": {"perf": ["p"], "recovery": ["r"], "fsm": ["F"]},
            },
            "aux": {
                "path": "aux",
                "tier": "P1",
                "weight": 1.0,
                "evidence": {"perf": [], "recovery": [], "fsm": []},
            },
        },
    }


def _coverage(pct_core: int, pct_aux: int) -> dict:
    """Build a pytest-cov shaped report from two integer percentages."""
    files: dict[str, dict] = {}
    for path, pct in (("core/impl.py", pct_core), ("aux/impl.py", pct_aux)):
        covered = pct
        files[path] = {
            "executed_lines": list(range(covered)),
            "missing_lines": list(range(covered, 100)),
            "summary": {"num_statements": 100, "covered_lines": covered},
        }
    return {"files": files}


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _patch_baselines(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point structural-guard baselines at small, controlled fixtures."""
    monkeypatch.setattr(
        crc, "PERF_BASELINE", _write_json(tmp_path / "perf.json", {"cases": {"p": {}}})
    )
    monkeypatch.setattr(
        crc, "RECOVERY_BASELINE", _write_json(tmp_path / "rec.json", {"cells": {"r": {}}})
    )
    monkeypatch.setattr(
        crc, "FSM_BASELINE", _write_json(tmp_path / "fsm.json", {"F": {"pairs": {"covered": 4}}})
    )
    # Keep the "no report" test truly report-free even when CI has already
    # produced a root coverage.json before running the gate's unit tests.
    monkeypatch.setattr(crc, "DEFAULT_COVERAGE", tmp_path / "no-coverage.json")


def test_compute_weighted_score_and_tier_floors() -> None:
    measurement = crc.compute(_coverage(60, 50), _registry())

    # (3 * 60 + 1 * 50) / (3 * 100 + 1 * 100) = 230 / 400.
    assert measurement["weighted_score"] == pytest.approx(0.575)
    assert measurement["tier_floors"] == {"P0": 60, "P1": 50}
    assert measurement["modules"]["core"]["pct"] == pytest.approx(0.6)
    assert measurement["modules"]["aux"]["pct"] == pytest.approx(0.5)
    assert measurement["floor_violations"] == []


def test_compute_flags_tier_below_its_floor() -> None:
    measurement = crc.compute(_coverage(40, 50), _registry())
    assert any("P0 tier floor 40% < 60%" in line for line in measurement["floor_violations"])


def test_compute_assigns_each_file_to_the_longest_prefix() -> None:
    registry = _registry()
    registry["modules"]["core"]["path"] = "core/deep"
    measurement = crc.compute(_coverage(60, 50), registry)
    # core/deep does not match core/impl.py -> the P0 module sees no statements.
    assert measurement["modules"]["core"]["total"] == 0
    assert measurement["modules"]["core"]["pct"] == 0.0


def test_structural_guards_require_p0_perf_and_recovery() -> None:
    registry = _registry()
    perf, recovery = {"p"}, {"r"}
    assert (
        crc.structural_violations(
            registry, perf_cases=perf, recovery_cells=recovery, fsm_has_pairs=True
        )
        == []
    )

    registry["modules"]["core"]["evidence"]["perf"] = []
    violations = crc.structural_violations(
        registry, perf_cases=perf, recovery_cells=recovery, fsm_has_pairs=True
    )
    assert any("no perf guard" in line for line in violations)

    registry["modules"]["core"]["evidence"]["perf"] = ["p"]
    registry["modules"]["core"]["evidence"]["recovery"] = []
    violations = crc.structural_violations(
        registry, perf_cases=perf, recovery_cells=recovery, fsm_has_pairs=True
    )
    assert any("no recovery/boundary cell" in line for line in violations)

    violations = crc.structural_violations(
        _registry(), perf_cases=perf, recovery_cells=recovery, fsm_has_pairs=False
    )
    assert any("core FSM pairs" in line for line in violations)


def test_structural_guards_reject_absent_baseline_cells() -> None:
    violations = crc.structural_violations(
        _registry(), perf_cases=set(), recovery_cells=set(), fsm_has_pairs=True
    )
    assert len(violations) == 2


def test_compare_ratchets_score_floors_and_p0_set() -> None:
    registry = _registry()
    current = crc.compute(_coverage(60, 50), registry)  # score 0.575
    structure: list[str] = []

    baseline = {
        "weighted_score": 0.6,
        "tier_floors": {"P0": 60, "P1": 50},
        "p0_modules": ["core"],
    }
    assert any(
        "weighted score" in line
        for line in crc.compare(current, baseline, registry, structure=structure)
    )

    baseline["weighted_score"] = 0.573  # within the 0.5% noise band.
    assert crc.compare(current, baseline, registry, structure=structure) == []

    baseline["tier_floors"] = {"P0": 70, "P1": 50}
    assert any(
        "tier floor" in line
        for line in crc.compare(current, baseline, registry, structure=structure)
    )

    baseline["tier_floors"] = {"P0": 60, "P1": 50}
    baseline["p0_modules"] = ["core", "gone"]
    assert any(
        "P0 module set shrank" in line
        for line in crc.compare(current, baseline, registry, structure=structure)
    )


def test_compare_skips_coverage_checks_without_a_report() -> None:
    registry = _registry()
    current = crc.compute(None, registry)
    baseline = {
        "weighted_score": 0.99,
        "tier_floors": {"P0": 99},
        "p0_modules": ["core"],
    }
    assert crc.compare(current, baseline, registry, coverage_present=False, structure=[]) == []


def test_main_bootstraps_then_ratchets_with_fake_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _patch_baselines(monkeypatch, tmp_path)
    monkeypatch.delenv("RISK_COVERAGE_JSON", raising=False)
    monkeypatch.delenv("RISK_COVERAGE_BASELINE", raising=False)

    registry_path = _write_json(tmp_path / "registry.json", _registry())
    baseline_path = tmp_path / "baseline.json"
    cov_path = _write_json(tmp_path / "coverage.json", _coverage(70, 55))

    assert (
        crc.main(
            ["--coverage-json", str(cov_path)],
            registry_path=registry_path,
            baseline_path=baseline_path,
        )
        == 1
    )
    assert (
        crc.main(
            ["--coverage-json", str(cov_path), "--update"],
            registry_path=registry_path,
            baseline_path=baseline_path,
        )
        == 0
    )
    assert baseline_path.is_file()
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert baseline["weighted_score"] == pytest.approx(0.6625)

    # A coverage regression fails the gate (both levels stay above their floors).
    _write_json(cov_path, _coverage(65, 55))
    assert (
        crc.main(
            ["--coverage-json", str(cov_path)],
            registry_path=registry_path,
            baseline_path=baseline_path,
        )
        == 1
    )
    assert "may only increase" in capsys.readouterr().err

    # An explicit --update rebaselines, and the new level then passes.
    assert (
        crc.main(
            ["--update", "--coverage-json", str(cov_path)],
            registry_path=registry_path,
            baseline_path=baseline_path,
        )
        == 0
    )
    assert (
        crc.main(
            ["--coverage-json", str(cov_path)],
            registry_path=registry_path,
            baseline_path=baseline_path,
        )
        == 0
    )


def test_main_explicit_missing_coverage_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_baselines(monkeypatch, tmp_path)
    monkeypatch.delenv("RISK_COVERAGE_JSON", raising=False)
    registry_path = _write_json(tmp_path / "registry.json", _registry())
    assert (
        crc.main(
            ["--coverage-json", str(tmp_path / "missing.json")],
            registry_path=registry_path,
            baseline_path=tmp_path / "baseline.json",
        )
        == 1
    )


def test_main_without_a_report_enforces_only_structure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_baselines(monkeypatch, tmp_path)
    monkeypatch.delenv("RISK_COVERAGE_JSON", raising=False)
    monkeypatch.delenv("RISK_COVERAGE_BASELINE", raising=False)
    registry_path = _write_json(tmp_path / "registry.json", _registry())
    baseline_path = _write_json(
        tmp_path / "baseline.json",
        {
            "schema": 1,
            "weighted_score": 0.99,
            "tier_floors": {"P0": 99},
            "p0_modules": ["core"],
        },
    )
    assert crc.main([], registry_path=registry_path, baseline_path=baseline_path) == 0
