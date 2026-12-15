"""Unit tests for the shared coverage-ratchet building blocks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks import ratchet_common as rc

pytestmark = [pytest.mark.unit]


def _shard(directory: Path, name: str, cells: dict[str, dict]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.json").write_text(
        json.dumps({"schema": 1, "side": "backend", "shard": name, "cells": cells}),
        encoding="utf-8",
    )


def _run(shards: Path, baseline: Path, *, argv: list[str] | None = None) -> int:
    return rc.run_gate(
        name="demo",
        gate_label="Demo coverage",
        baseline_path=baseline,
        output_dir=shards,
        collection_key="cells",
        covered_mode="flag",
        extra_rules=None,
        argv=argv if argv is not None else [],
    )


def test_load_shards_requires_a_shard(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no coverage shards"):
        rc.load_shards(tmp_path, collection_key="cells")


def test_load_shards_rejects_bad_schema(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text(json.dumps({"schema": 2, "cells": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported coverage schema"):
        rc.load_shards(tmp_path, collection_key="cells")


def test_merge_flag_takes_min_count_takes_max() -> None:
    shards = [{"cells": {"x": {"covered": 1}}}, {"cells": {"x": {"covered": 0}}}]
    flag = rc.merge_cells(shards, key="cells", covered_mode="flag")
    count = rc.merge_cells(shards, key="cells", covered_mode="count")
    assert flag["x"]["covered"] == 0
    assert count["x"]["covered"] == 1


def test_merge_detects_metadata_conflict() -> None:
    shards = [
        {"cells": {"x": {"layer": "backend", "covered": 1}}},
        {"cells": {"x": {"layer": "frontend", "covered": 1}}},
    ]
    with pytest.raises(ValueError, match="conflicting layer"):
        rc.merge_cells(shards, key="cells", metadata=("layer",))


def test_compare_reports_all_violation_kinds() -> None:
    baseline = {"a": {"layer": "backend", "covered": 1}, "gone": {"covered": 1}}
    current = {"a": {"layer": "frontend", "covered": 0}, "new": {"covered": 1}}
    failures = rc.compare_baseline(current, baseline, metadata=("layer",))
    assert any("a: 1 -> 0" in line for line in failures)
    assert any("a.layer" in line for line in failures)
    assert any("new: missing from baseline" in line for line in failures)
    assert any("gone: disappeared" in line for line in failures)


def test_compare_allow_new_cells() -> None:
    baseline = {"a": {"covered": 1}}
    current = {"a": {"covered": 1}, "new": {"covered": 1}}
    assert rc.compare_baseline(current, baseline)  # new cell rejected by default
    assert rc.compare_baseline(current, baseline, allow_new_cells=True) == []


def test_run_gate_bootstraps_then_ratchets(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline.json"
    shards = tmp_path / "shards"
    _shard(shards, "a", {"cell": {"covered": 1}})

    assert _run(shards, baseline) == 0
    assert baseline.is_file()
    assert rc.read_baseline(baseline)["cell"]["covered"] == 1

    _shard(shards, "b", {"cell": {"covered": 0}})
    assert _run(shards, baseline) == 1
    assert "may only increase" in capsys.readouterr().err

    assert _run(shards, baseline, argv=["--update"]) == 0
    assert _run(shards, baseline) == 0


def test_run_gate_malformed_baseline_fails(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline.json"
    baseline.write_text("{not json", encoding="utf-8")
    shards = tmp_path / "shards"
    _shard(shards, "a", {"cell": {"covered": 1}})
    assert _run(shards, baseline) == 1
    assert "malformed baseline" in capsys.readouterr().err
