"""Unit tests for the mutation-coverage ratchet gate."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from scripts.checks.check_mutation_coverage import compare, load, main, write_baseline
from scripts.checks.mutation_stats import normalize_modules, payload

pytestmark = [pytest.mark.unit]


def _stats(**modules: dict) -> dict:
    return payload(normalize_modules(modules))


def test_normalize_uses_four_state_denominator() -> None:
    data = _stats(m={"killed": 8, "survived": 1, "timeout": 1, "skipped": 99})
    assert data["modules"]["m"]["score"] == 0.8


def test_compare_allows_small_score_noise() -> None:
    baseline = _stats(m={"killed": 1000, "survived": 0})
    current = _stats(m={"killed": 1000, "survived": 1})
    assert compare(current, baseline) == []


def test_compare_rejects_module_loss_killed_drop_and_score_drop() -> None:
    baseline = _stats(
        m={"killed": 100, "survived": 0},
        n={"killed": 10, "survived": 0},
    )
    current = _stats(m={"killed": 90, "survived": 20})
    failures = compare(current, baseline)
    assert any("module n: missing" in line for line in failures)
    assert any("killed 100 -> 90" in line for line in failures)
    assert any("score" in line for line in failures)


def test_main_update_and_enforce(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    current_path = tmp_path / "current.json"
    current_path.write_text(json.dumps(_stats(m={"killed": 5, "survived": 1})), encoding="utf-8")

    assert main(["--input", str(current_path), "--baseline", str(baseline), "--update"]) == 0
    assert load(baseline)["modules"]["m"]["killed"] == 5
    assert main(["--input", str(current_path), "--baseline", str(baseline)]) == 0

    write_baseline(baseline, _stats(m={"killed": 6, "survived": 0}))
    assert main(["--input", str(current_path), "--baseline", str(baseline)]) == 1


def test_main_rejects_malformed_input(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema": 1}), encoding="utf-8")
    assert main(["--input", str(bad)]) == 1


def test_compare_rejects_an_all_zero_baseline() -> None:
    baseline = _stats(m={"killed": 0, "survived": 10})
    current = _stats(m={"killed": 0, "survived": 10})
    failures = compare(current, baseline)
    assert len(failures) == 1
    assert "zero killed mutants" in failures[0]


def test_main_update_refuses_an_all_zero_baseline(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    current_path = tmp_path / "current.json"
    current_path.write_text(json.dumps(_stats(m={"killed": 0, "survived": 10})), encoding="utf-8")
    assert main(["--input", str(current_path), "--baseline", str(baseline), "--update"]) == 1
    assert not baseline.exists()


def test_module_map_matches_configured_mutmut_source_paths() -> None:
    root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    sources = {f"{p.rstrip('/')}/" for p in pyproject["tool"]["mutmut"]["source_paths"]}
    mapped = set(
        json.loads((root / "scripts/checks/mutation_module_map.json").read_text(encoding="utf-8"))
    )
    assert mapped == sources
