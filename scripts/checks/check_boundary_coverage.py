"""Ratchet gate: boundary and exception-flow coverage may only go up.

Boundary matrix tests (backend pytest + property tests) self-report the cells
they exercised into ``temp/boundary-coverage/`` shards. The gate merges them
with ``flag`` semantics (a cell counts only when every shard that saw it
covered it) and compares with the checked-in baseline. Seven boundary
categories must always be represented.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Allow ``python scripts/checks/check_boundary_coverage.py`` from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.checks import ratchet_common as rc  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "boundary_coverage_baseline.json"
DEFAULT_REGISTRY = REPO_ROOT / "scripts" / "checks" / "boundary_registry.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "boundary-coverage"
FIELDS = ("category", "layer", "expected")
REQUIRED_CATEGORIES = (
    "null",
    "oversize",
    "concurrency",
    "timeout",
    "third_party",
    "corruption",
    "injection",
)


def merge_shards(output_dir: Path) -> dict[str, dict]:
    """Merge every shard into the shared flag-based cell map."""
    shards = rc.load_shards(
        output_dir,
        collection_key="cells",
        missing_message=f"no boundary coverage shards found in {output_dir}",
    )
    return rc.merge_cells(shards, key="cells", metadata=FIELDS, covered_mode="flag")


def compare(current: dict[str, dict], baseline: dict[str, dict]) -> list[str]:
    """Return ratchet violations (coverage, metadata and category breadth)."""
    failures = rc.compare_baseline(current, baseline, metadata=FIELDS)
    failures.extend(category_rules(current))
    return failures


def category_rules(current: dict[str, dict], baseline: dict[str, dict] | None = None) -> list[str]:
    """Return violations for missing boundary categories (used as gate extra_rules)."""
    failures: list[str] = []
    categories = {data.get("category") for data in current.values() if data.get("covered")}
    for category in REQUIRED_CATEGORIES:
        if category not in categories:
            failures.append(f"category {category}: no covered cell")
    return failures


def registry_rules(
    current: dict[str, dict],
    baseline: dict[str, dict] | None = None,
    registry_path: Path | None = None,
) -> list[str]:
    """Ensure every registry cell is covered and no silent cell slipped in."""
    path = Path(registry_path or os.environ.get("BOUNDARY_COVERAGE_REGISTRY") or DEFAULT_REGISTRY)
    registry = json.loads(path.read_text(encoding="utf-8"))
    cells = registry.get("cells", registry)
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


def gate_rules(current: dict[str, dict], baseline: dict[str, dict]) -> list[str]:
    """Combine category breadth and registry integrity checks."""
    return category_rules(current, baseline) + registry_rules(current, baseline)


def main(
    argv: list[str] | None = None,
    *,
    baseline_path: Path | None = None,
    output_dir: Path | None = None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(
        baseline_path or os.environ.get("BOUNDARY_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )
    output_dir = Path(
        output_dir or os.environ.get("BOUNDARY_COVERAGE_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR
    )
    return rc.run_gate(
        name="boundary",
        gate_label="Boundary coverage",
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
