"""Unit tests for the perf-coverage ratchet gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks import check_perf_coverage as cpc

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def _baseline(*cases: tuple[str, float, float]) -> dict:
    """Build a baseline from ``(case, max_factor, ceiling)`` triples."""
    return {
        "schema": 1,
        "cases": {
            case: {"max_factor": factor, "ceiling_seconds": ceiling}
            for case, factor, ceiling in cases
        },
    }


def _shard(
    directory: Path,
    case: str,
    *,
    factor: float = 2.0,
    small: float = 0.001,
    big: float = 0.002,
    max_factor: float = 30.0,
    ceiling: float = 3.0,
    name: str | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name or case.replace(' ', '_').replace('(', '').replace(')', '')}.json"
    path.write_text(
        json.dumps(
            {
                "schema": 1,
                "case": case,
                "factor": factor,
                "small_s": small,
                "big_s": big,
                "max_factor": max_factor,
                "ceiling_seconds": ceiling,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_compare_rejects_raised_max_factor() -> None:
    baseline = _baseline(("hot", 10.0, 3.0))
    current = {"hot": {"max_factor": 11.0, "factor": 2.0, "big_s": 0.1, "ceiling_seconds": 3.0}}
    assert any("max_factor" in line for line in cpc.compare(current, baseline))


def test_compare_rejects_measured_factor_over_baseline_budget() -> None:
    baseline = _baseline(("hot", 10.0, 3.0))
    current = {"hot": {"max_factor": 10.0, "factor": 12.0, "big_s": 0.1, "ceiling_seconds": 3.0}}
    assert any("exceeds baseline budget" in line for line in cpc.compare(current, baseline))


def test_compare_rejects_disappeared_case() -> None:
    baseline = _baseline(("hot", 10.0, 3.0), ("cold", 10.0, 3.0))
    current = {"hot": {"max_factor": 10.0, "factor": 2.0, "big_s": 0.1, "ceiling_seconds": 3.0}}
    violations = cpc.compare(current, baseline)
    assert any("cold: disappeared" in line for line in violations)


def test_compare_rejects_raised_ceiling_and_past_ceiling() -> None:
    baseline = _baseline(("hot", 10.0, 3.0))
    raised = {"hot": {"max_factor": 10.0, "factor": 2.0, "big_s": 0.1, "ceiling_seconds": 4.0}}
    assert any("ceiling_seconds" in line for line in cpc.compare(raised, baseline))

    over = {"hot": {"max_factor": 10.0, "factor": 2.0, "big_s": 3.5, "ceiling_seconds": 3.0}}
    assert any("past ceiling" in line for line in cpc.compare(over, baseline))


def test_compare_accepts_tightened_budgets() -> None:
    baseline = _baseline(("hot", 30.0, 3.0))
    current = {"hot": {"max_factor": 12.0, "factor": 3.0, "big_s": 0.5, "ceiling_seconds": 2.0}}
    assert cpc.compare(current, baseline) == []


def test_build_baseline_only_tightens_and_never_shrinks() -> None:
    previous = _baseline(("keep", 10.0, 2.0), ("drop", 8.0, 1.0))
    current = {
        "keep": {"max_factor": 20.0, "ceiling_seconds": 3.0},
        "new": {"max_factor": 5.0, "ceiling_seconds": 1.5},
    }
    baseline = cpc.build_baseline(current, previous)
    assert baseline["cases"]["keep"] == {"max_factor": 10.0, "ceiling_seconds": 2.0}
    assert baseline["cases"]["drop"] == {"max_factor": 8.0, "ceiling_seconds": 1.0}
    assert baseline["cases"]["new"] == {"max_factor": 5.0, "ceiling_seconds": 1.5}


def test_load_shards_keeps_worst_factor_and_strictest_budget(tmp_path: Path) -> None:
    _shard(tmp_path, "hot", name="a", factor=3.0, max_factor=30.0, ceiling=3.0)
    _shard(tmp_path, "hot", name="b", factor=5.0, max_factor=12.0, ceiling=2.0)
    loaded = cpc.load_shards(tmp_path)["hot"]
    assert loaded["factor"] == 5.0
    assert loaded["max_factor"] == 12.0
    assert loaded["ceiling_seconds"] == 2.0


def test_main_update_cannot_raise_a_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PERF_COVERAGE_OUTPUT_DIR", raising=False)
    shards = tmp_path / "shards"
    baseline_path = tmp_path / "baseline.json"
    _shard(shards, "hot", factor=2.0, max_factor=30.0, ceiling=3.0)

    assert cpc.main([], baseline_path=baseline_path, output_dir=shards) == 1
    assert cpc.main(["--update"], baseline_path=baseline_path, output_dir=shards) == 0
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert baseline["cases"]["hot"]["max_factor"] == 30.0

    # The test authors raise their budget; the gate catches it.
    _shard(shards, "hot", factor=2.0, max_factor=60.0, ceiling=3.0)
    assert cpc.main([], baseline_path=baseline_path, output_dir=shards) == 1

    # --update tightens to the min but must not raise the checked-in budget.
    assert cpc.main(["--update"], baseline_path=baseline_path, output_dir=shards) == 0
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert baseline["cases"]["hot"]["max_factor"] == 30.0

    # Lowering the budget passes and --update ratchets the baseline down.
    _shard(shards, "hot", factor=2.0, max_factor=20.0, ceiling=3.0)
    assert cpc.main([], baseline_path=baseline_path, output_dir=shards) == 0
    assert cpc.main(["--update"], baseline_path=baseline_path, output_dir=shards) == 0
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert baseline["cases"]["hot"]["max_factor"] == 20.0


def test_main_no_shards_fails_unless_allow_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PERF_COVERAGE_OUTPUT_DIR", raising=False)
    monkeypatch.setattr(cpc, "DEFAULT_OUTPUT_DIR", tmp_path / "empty")
    baseline = tmp_path / "baseline.json"
    assert cpc.main([], baseline_path=baseline) == 1
    assert cpc.main(["--allow-empty"], baseline_path=baseline) == 0
