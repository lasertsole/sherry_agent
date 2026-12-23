"""Unit tests for the recovery-coverage ratchet gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks.check_recovery_coverage import compare, main, merge_shards

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def _shard(output_dir: Path, name: str, cells: dict[str, dict]) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{name}.json"
    path.write_text(
        json.dumps({"schema": 1, "side": "backend", "shard": name, "cells": cells}),
        encoding="utf-8",
    )
    return path


def _cell(layer: str = "backend", fault: str = "f", expected: str = "e", covered: int = 1):
    return {"layer": layer, "fault": fault, "expected": expected, "covered": covered}


def test_merge_takes_max_and_rejects_conflicting_metadata(tmp_path: Path) -> None:
    _shard(tmp_path, "a", {"cell": _cell(covered=1)})
    _shard(tmp_path, "b", {"cell": _cell(covered=1)})
    assert merge_shards(tmp_path)["cell"]["covered"] == 1

    _shard(tmp_path, "c", {"other": _cell(layer="frontend")})
    _shard(tmp_path, "d", {"other": _cell(layer="backend")})
    with pytest.raises(ValueError, match="conflicting layer"):
        merge_shards(tmp_path)


def test_merge_requires_a_shard(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no recovery coverage shards"):
        merge_shards(tmp_path)


def test_compare_reports_regressions_and_new_cells() -> None:
    baseline = {"a": _cell(), "b": _cell()}
    current = {"a": _cell(covered=0), "c": _cell()}

    failures = compare(current, baseline)

    assert any("a: 1 -> 0" in line for line in failures)
    assert any("c: missing from baseline" in line for line in failures)
    assert any("b: disappeared" in line for line in failures)


def test_compare_rejects_metadata_drift() -> None:
    baseline = {"a": _cell(fault="old")}
    current = {"a": _cell(fault="new")}

    failures = compare(current, baseline)

    assert any("a.fault" in line for line in failures)


def test_main_bootstraps_then_ratchets(tmp_path: Path, capsys) -> None:
    baseline_path = tmp_path / "baseline.json"
    shards = tmp_path / "shards"
    _shard(shards, "a", {"cell": _cell()})

    assert main([], baseline_path=baseline_path, output_dir=shards) == 1
    assert main(["--update"], baseline_path=baseline_path, output_dir=shards) == 0
    assert baseline_path.is_file()

    _shard(shards, "b", {"cell": _cell(covered=0)})
    assert main([], baseline_path=baseline_path, output_dir=shards) == 1
    assert "coverage may only increase" in capsys.readouterr().err

    assert main(["--update"], baseline_path=baseline_path, output_dir=shards) == 0
    assert main([], baseline_path=baseline_path, output_dir=shards) == 0


def test_main_fails_on_a_malformed_baseline(tmp_path: Path) -> None:
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text("{not json", encoding="utf-8")
    shards = tmp_path / "shards"
    _shard(shards, "a", {"cell": _cell()})

    assert main([], baseline_path=baseline_path, output_dir=shards) == 1
