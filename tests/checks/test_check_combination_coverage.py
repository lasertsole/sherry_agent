"""Unit tests for the combination-coverage ratchet gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks.check_combination_coverage import (
    compare,
    kind_rules,
    merge_shards,
    pairwise_rules,
    registry_rules,
)

pytestmark = [pytest.mark.unit]


def _shard(output: Path, name: str, cells: dict[str, dict]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / f"{name}.json").write_text(
        json.dumps({"schema": 1, "side": "backend", "shard": name, "cells": cells}),
        encoding="utf-8",
    )


def _cell(kind: str, covered: int = 1) -> dict:
    return {"kind": kind, "layer": "backend", "expected": "stable", "covered": covered}


def test_merge_takes_min_flag_and_rejects_conflict(tmp_path: Path) -> None:
    _shard(tmp_path, "a", {"x": _cell("config")})
    _shard(tmp_path, "b", {"x": _cell("config", 0)})
    assert merge_shards(tmp_path)["x"]["covered"] == 0

    _shard(tmp_path, "c", {"y": _cell("config")})
    _shard(tmp_path, "d", {"y": _cell("tenant")})
    with pytest.raises(ValueError, match="conflicting kind"):
        merge_shards(tmp_path)


def test_compare_reports_regression() -> None:
    failures = compare({"x": _cell("config", 0)}, {"x": _cell("config")})
    assert any("x: 1 -> 0" in line for line in failures)


def test_kind_rules_prevent_bucket_shrink() -> None:
    baseline = {"a": _cell("config"), "b": _cell("tenant")}
    current = {"a": _cell("config")}
    assert any("kind tenant" in line for line in kind_rules(current, baseline))


def test_registry_rules_require_exact_cell_set(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"schema": 1, "cells": {"known": {"kind": "config"}}}), encoding="utf-8"
    )
    assert registry_rules({"known": _cell("config")}, registry_path=registry) == []

    failures = registry_rules({"other": _cell("config")}, registry_path=registry)
    assert any("registry cell known" in line for line in failures)
    assert any("cell other: not registered" in line for line in failures)


def test_pairwise_rules_require_every_field_pair(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema": 1,
                "pairwise_fields": ["a", "b", "c"],
                "cells": {
                    "config.a+b": {},
                    "config.a+c": {},
                    "config.b+c": {},
                },
            }
        ),
        encoding="utf-8",
    )
    current = {"config.a+b": _cell("config"), "config.a+c": _cell("config")}
    failures = pairwise_rules(current, registry_path=registry)
    assert any("config.b+c" in line for line in failures)
