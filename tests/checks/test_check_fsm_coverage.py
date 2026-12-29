"""Unit tests for the FSM coverage ratchet rules."""

from __future__ import annotations

import json

import pytest

from scripts.checks.check_fsm_coverage import compare, main, merge_shards

pytestmark = [pytest.mark.unit, pytest.mark.fsm]


def _shard(path, fsm, states, transitions, pairs=0, events=0):
    path.write_text(
        json.dumps(
            {
                "schema": 1,
                "side": "backend",
                "shard": path.stem,
                "fsms": {
                    fsm: {
                        "states": {"covered": states},
                        "transitions": {"covered": transitions},
                        "pairs": {"covered": pairs},
                        "events": {"covered": events},
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def test_merge_shards_takes_the_max_per_dimension(tmp_path):
    _shard(tmp_path / "a.json", "A", 3, 4, 5, 6)
    _shard(tmp_path / "b.json", "A", 2, 9, 1, 0)
    merged = merge_shards(tmp_path)
    assert merged["A"]["states"]["covered"] == 3
    assert merged["A"]["transitions"]["covered"] == 9
    assert merged["A"]["pairs"]["covered"] == 5
    assert merged["A"]["events"]["covered"] == 6


def test_compare_flags_regression_and_new_fsm():
    baseline = {
        "A": {name: {"covered": 5} for name in ("states", "transitions", "pairs", "events")}
    }
    current = {
        "A": {
            "states": {"covered": 5},
            "transitions": {"covered": 4},
            "pairs": {"covered": 5},
            "events": {"covered": 5},
        },
        "B": {name: {"covered": 1} for name in ("states", "transitions", "pairs", "events")},
    }
    failures = compare(current, baseline)
    assert any("A.transitions" in failure for failure in failures)
    assert any("B: missing from baseline" in failure for failure in failures)


def test_main_initialises_then_enforces_baseline(tmp_path, capsys):
    output = tmp_path / "shards"
    output.mkdir()
    baseline = tmp_path / "baseline.json"
    _shard(output / "a.json", "A", 3, 4, 5, 6)
    assert main([], baseline_path=baseline, output_dir=output) == 1
    assert main(["--update"], baseline_path=baseline, output_dir=output) == 0
    assert baseline.is_file()

    _shard(output / "a.json", "A", 3, 2, 5, 6)
    assert main([], baseline_path=baseline, output_dir=output) == 1
    assert "may only increase" in capsys.readouterr().err

    assert main(["--update"], baseline_path=baseline, output_dir=output) == 0
    assert json.loads(baseline.read_text(encoding="utf-8"))["A"]["transitions"]["covered"] == 2
