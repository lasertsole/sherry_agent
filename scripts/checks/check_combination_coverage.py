"""Ratchet gate: data-state and configuration combination coverage.

Combination tests self-report their cells into ``temp/combination-coverage/``
shards. The gate merges them with ``flag`` semantics, enforces the registry's
cell set, the config pairwise matrix, and prevents any ``kind`` bucket from
shrinking relative to the baseline.
"""

from __future__ import annotations

import json
import os
import sys
from itertools import combinations
from pathlib import Path

# Allow ``python scripts/checks/check_combination_coverage.py`` from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.checks import ratchet_common as rc  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "combination_coverage_baseline.json"
DEFAULT_REGISTRY = REPO_ROOT / "scripts" / "checks" / "combination_registry.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "combination-coverage"
FIELDS = ("kind", "layer", "expected")


def _registry(registry_path: Path | None = None) -> dict:
    path = Path(
        registry_path or os.environ.get("COMBINATION_COVERAGE_REGISTRY") or DEFAULT_REGISTRY
    )
    return json.loads(path.read_text(encoding="utf-8"))


def merge_shards(output_dir: Path) -> dict[str, dict]:
    """Merge every shard into the shared flag-based cell map."""
    shards = rc.load_shards(
        output_dir,
        collection_key="cells",
        missing_message=f"no combination coverage shards found in {output_dir}",
    )
    return rc.merge_cells(shards, key="cells", metadata=FIELDS, covered_mode="flag")


def compare(current: dict[str, dict], baseline: dict[str, dict]) -> list[str]:
    """Return ratchet violations against the baseline."""
    return rc.compare_baseline(current, baseline, metadata=FIELDS)


def registry_rules(
    current: dict[str, dict],
    baseline: dict[str, dict] | None = None,
    registry_path: Path | None = None,
) -> list[str]:
    """Ensure every registry cell is covered and no silent cell slipped in."""
    cells = _registry(registry_path).get("cells", {})
    failures: list[str] = []
    for cell in cells:
        if cell not in current:
            failures.append(f"registry cell {cell}: missing from shards")
        elif not current[cell].get("covered"):
            failures.append(f"registry cell {cell}: not covered")
    for cell, data in current.items():
        if data.get("covered") and cell not in cells:
            failures.append(f"cell {cell}: not registered")
    return failures


def kind_rules(current: dict[str, dict], baseline: dict[str, dict]) -> list[str]:
    """Prevent any kind bucket from losing cells relative to the baseline."""
    failures: list[str] = []
    for kind in {data.get("kind") for data in baseline.values()}:
        before = sum(
            1 for data in baseline.values() if data.get("kind") == kind and data.get("covered")
        )
        after = sum(
            1 for data in current.values() if data.get("kind") == kind and data.get("covered")
        )
        if after < before:
            failures.append(f"kind {kind}: {before} -> {after} cells")
    return failures


def pairwise_rules(
    current: dict[str, dict],
    baseline: dict[str, dict] | None = None,
    registry_path: Path | None = None,
) -> list[str]:
    """Require every unordered pair of the registered config fields."""
    fields = _registry(registry_path).get("pairwise_fields", [])
    failures: list[str] = []
    for left, right in combinations(fields, 2):
        cell = f"config.{left}+{right}"
        if cell not in current or not current[cell].get("covered"):
            failures.append(f"pairwise cell {cell}: missing or uncovered")
    return failures


def gate_rules(current: dict[str, dict], baseline: dict[str, dict]) -> list[str]:
    """Combine registry, per-kind and pairwise integrity checks."""
    return (
        registry_rules(current, baseline)
        + kind_rules(current, baseline)
        + pairwise_rules(current, baseline)
    )


def main(
    argv: list[str] | None = None,
    *,
    baseline_path: Path | None = None,
    output_dir: Path | None = None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(
        baseline_path or os.environ.get("COMBINATION_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )
    output_dir = Path(
        output_dir or os.environ.get("COMBINATION_COVERAGE_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR
    )
    return rc.run_gate(
        name="combination",
        gate_label="Combination coverage",
        baseline_path=baseline_path,
        output_dir=output_dir,
        collection_key="cells",
        metadata=FIELDS,
        covered_mode="flag",
        envelope=True,
        extra_rules=gate_rules,
        argv=argv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
