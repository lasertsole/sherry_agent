"""Tests for the dead-config-key ratchet gate (structural sixth dimension).

Uses tmp fixtures so the gate behaviour is verified in isolation from the real
repo: a dead key, a live key, a config-internal helper consumer and a dynamically
unpacked dict. All tests call the script's functions directly (no CI shell).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.checks import check_dead_config_keys as gate

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def fixture_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    """Build a tiny repo: config/features + production tree + baseline path."""
    config = tmp_path / "config" / "features"
    config.mkdir(parents=True)
    (tmp_path / "agent").mkdir()
    # A config dict with: one dead key, one live key, one helper-read key.
    (config / "feature.py").write_text(
        '''"""fixture config."""
from typing import TypedDict


class FeatureConfig(TypedDict):
    live_key: int
    dead_key: int
    helper_key: int


FEATURE: FeatureConfig = {
    "live_key": 1,
    "dead_key": 2,
    "helper_key": 3,
}


def helper_read() -> int:
    """Consume helper_key inside the config package (call-chain consumer)."""
    return int(FEATURE["helper_key"])
''',
        encoding="utf-8",
    )
    (tmp_path / "agent" / "use.py").write_text(
        'from config.features.feature import FEATURE\nX = FEATURE["live_key"]\n',
        encoding="utf-8",
    )
    rg = gate._rg_binary()
    assert rg, "ripgrep must be available (project dev dependency)"
    return tmp_path, config, rg


def test_collect_config_keys_reads_dicts(fixture_repo) -> None:
    _, config, _ = fixture_repo
    keys = gate.collect_config_keys(config)
    assert set(keys["FEATURE"]) == {"live_key", "dead_key", "helper_key"}


def test_scan_detects_dead_and_ambiguous(fixture_repo) -> None:
    repo, config, rg = fixture_repo
    dead, ambiguous = gate.scan_dead_keys(config_dir=config, repo_root=repo, rg=rg)
    # helper_key is read by the helper function via a subscript -> ambiguous.
    # dead_key has no reference anywhere -> dead. live_key is referenced.
    assert dead == ["dead_key"]
    assert ambiguous == ["helper_key"]


def test_new_dead_key_fails_gate(fixture_repo) -> None:
    repo, config, rg = fixture_repo
    dead, ambiguous = gate.scan_dead_keys(config_dir=config, repo_root=repo, rg=rg)
    baseline = {"schema": 1, "dead_keys": [], "ambiguous_keys": []}
    violations, _ = gate.evaluate(dead, ambiguous, baseline)
    assert violations == ["dead_key"]


def test_known_dead_key_passes(fixture_repo) -> None:
    repo, config, rg = fixture_repo
    dead, ambiguous = gate.scan_dead_keys(config_dir=config, repo_root=repo, rg=rg)
    baseline = {"schema": 1, "dead_keys": ["dead_key"], "ambiguous_keys": []}
    violations, _ = gate.evaluate(dead, ambiguous, baseline)
    assert violations == []


def test_removed_baseline_key_is_pruned(fixture_repo) -> None:
    repo, config, rg = fixture_repo
    # Make dead_key live, so it drops out of the scan.
    (repo / "agent" / "use.py").write_text(
        "from config.features.feature import FEATURE\n"
        'X = FEATURE["live_key"]\nY = FEATURE["dead_key"]\n',
        encoding="utf-8",
    )
    # baseline is rebuilt from current scan — no stale entries.
    dead, ambiguous = gate.scan_dead_keys(config_dir=config, repo_root=repo, rg=rg)
    assert "dead_key" not in dead
    baseline = {"schema": 1, "dead_keys": ["dead_key"], "ambiguous_keys": []}
    _, pruned = gate.evaluate(dead, ambiguous, baseline)
    assert pruned == ["dead_key"]


def test_update_writes_baseline(fixture_repo, tmp_path) -> None:
    repo, config, rg = fixture_repo
    baseline_path = tmp_path / "baseline.json"
    rc = gate.main(
        [
            "--update",
            "--config-dir",
            str(config),
            "--repo-root",
            str(repo),
            "--baseline",
            str(baseline_path),
        ]
    )
    assert rc == 0
    payload = json.loads(baseline_path.read_text())
    assert payload["dead_keys"] == ["dead_key"]
    assert payload["ambiguous_keys"] == ["helper_key"]
