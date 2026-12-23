"""Unit tests for the scenario-coverage ratchet gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks.check_scenario_coverage import compare, main, merge_shards

pytestmark = [pytest.mark.unit]


def _shard(output: Path, name: str, cells: dict[str, dict]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / f"{name}.json").write_text(
        json.dumps({"schema": 1, "side": "backend", "shard": name, "cells": cells}),
        encoding="utf-8",
    )


def test_merge_shards_takes_max_and_collects_runners(tmp_path: Path) -> None:
    _shard(tmp_path, "backend-a", {"UC-01": {"covered": 0, "nodeids": ["n1"]}})
    _shard(tmp_path, "backend-b", {"UC-01": {"covered": 1, "nodeids": ["n2"]}})
    merged = merge_shards(tmp_path)
    assert merged["UC-01"]["covered"] == 1
    assert merged["UC-01"]["nodeids"] == ["n1", "n2"]
    assert merged["UC-01"]["runners"] == {"pytest_backend"}


def test_merge_requires_a_shard(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no scenario coverage shards"):
        merge_shards(tmp_path)


def test_compare_flags_missing_runner_unregistered_and_regression() -> None:
    registry = {
        "UC-01": {"kind": "uc", "required_runner": "pytest_backend", "domain": "F1"},
        "F01": {"kind": "feature", "required_runner": "packaged_e2e", "domain": "chat"},
        "F1": {"kind": "domain", "required_runner": "any", "domain": "F1"},
    }
    baseline = {"UC-01": {"covered": 1}, "F01": {"covered": 1}}
    current = {"UC-01": {"covered": 0}, "UNKNOWN": {"covered": 1}}
    failures = compare(
        current,
        baseline,
        registry,
        required_runners=("pytest_backend", "packaged_e2e"),
    )
    assert any("UC-01: 1 -> 0" in line for line in failures)
    assert any("F01: not run" in line for line in failures)
    assert any("UNKNOWN: missing from scenario registry" in line for line in failures)


def test_main_bootstraps_then_enforces(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline.json"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema": 1, "cells": {"UC-01": {}}}), encoding="utf-8")
    shards = tmp_path / "shards"
    _shard(shards, "backend-a", {"UC-01": {"covered": 1, "nodeids": ["n"]}})

    assert main([], baseline_path=baseline, output_dir=shards, registry_path=registry) == 1
    assert (
        main(["--update"], baseline_path=baseline, output_dir=shards, registry_path=registry) == 0
    )
    assert baseline.is_file()

    _shard(shards, "backend-a", {"UC-01": {"covered": 0, "nodeids": ["n"]}})
    assert main([], baseline_path=baseline, output_dir=shards, registry_path=registry) == 1
    assert "may only increase" in capsys.readouterr().err

    assert (
        main(["--update"], baseline_path=baseline, output_dir=shards, registry_path=registry) == 0
    )
    assert main([], baseline_path=baseline, output_dir=shards, registry_path=registry) == 0
