"""Unit tests for the boundary-coverage ratchet gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks.check_boundary_coverage import (
    category_rules,
    compare,
    merge_shards,
    registry_rules,
)

pytestmark = [pytest.mark.unit]


def _shard(output: Path, name: str, cells: dict[str, dict]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / f"{name}.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "side": "backend",
                "shard": name,
                "cells": cells,
            }
        ),
        encoding="utf-8",
    )


def _cell(category: str, covered: int = 1) -> dict:
    return {"category": category, "layer": "backend", "expected": "defensive", "covered": covered}


def test_merge_takes_min_flag_and_rejects_conflict(tmp_path: Path) -> None:
    _shard(tmp_path, "a", {"x": _cell("null", 1)})
    _shard(tmp_path, "b", {"x": _cell("null", 0)})
    assert merge_shards(tmp_path)["x"]["covered"] == 0

    _shard(tmp_path, "c", {"y": _cell("null", 1)})
    _shard(tmp_path, "d", {"y": _cell("injection", 1)})
    with pytest.raises(ValueError, match="conflicting category"):
        merge_shards(tmp_path)


def test_compare_reports_regression_and_drift() -> None:
    baseline = {"x": _cell("null", 1)}
    current = {"x": _cell("injection", 0)}
    failures = compare(current, baseline)
    assert any("x: 1 -> 0" in line for line in failures)
    assert any("x.category" in line for line in failures)


def test_category_rules_require_all_seven_categories() -> None:
    current = {"x": _cell("null", 1)}
    failures = category_rules(current)
    assert any("category timeout" in line for line in failures)
    assert any("category corruption" in line for line in failures)


def test_category_rules_pass_when_all_present() -> None:
    current = {
        cat: _cell(cat, 1)
        for cat in (
            "null",
            "oversize",
            "concurrency",
            "timeout",
            "third_party",
            "corruption",
            "injection",
        )
    }
    assert category_rules(current) == []


def test_registry_rules_require_exact_cell_set(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"schema": 1, "cells": {"known": {"category": "null"}}}), encoding="utf-8"
    )
    assert registry_rules({"known": _cell("null")}, registry_path=registry) == []

    failures = registry_rules({"other": _cell("null")}, registry_path=registry)
    assert any("registry cell known" in line for line in failures)
    assert any("cell other: not registered" in line for line in failures)
