"""Ratchet gate: failure-recovery matrix coverage may only go up.

Recovery matrix tests (backend pytest + frontend Vitest) self-report the cells
they exercised into ``temp/recovery-coverage/*.json``. This script merges the
shards and compares them with the checked-in baseline:

* a baseline cell with no shard entry -> "disappeared";
* a covered count below the baseline -> regression;
* a cell whose layer/fault/expected changed -> metadata drift;
* a new cell not in the baseline -> the baseline must be updated deliberately.

``--update`` rewrites the baseline and must only be used in a reviewed commit
that adds coverage. The shared merge/compare/driver logic lives in
:mod:`ratchet_common`; the thin wrappers below preserve the original public API.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Allow ``python scripts/checks/check_recovery_coverage.py`` from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.checks import ratchet_common as rc  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "recovery_coverage_baseline.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "recovery-coverage"
FIELDS = ("layer", "fault", "expected")


def merge_shards(output_dir: Path) -> dict[str, dict]:
    """Merge every shard into ``{cell: {layer, fault, expected, covered}}``."""
    shards = rc.load_shards(
        output_dir,
        collection_key="cells",
        missing_message=f"no recovery coverage shards found in {output_dir}",
    )
    return rc.merge_cells(shards, key="cells", metadata=FIELDS, covered_mode="flag")


def compare(current: dict[str, dict], baseline: dict[str, dict]) -> list[str]:
    """Return human-readable ratchet violations."""
    return rc.compare_baseline(current, baseline, metadata=FIELDS)


def main(
    argv: list[str] | None = None,
    *,
    baseline_path: Path | None = None,
    output_dir: Path | None = None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(
        baseline_path or os.environ.get("RECOVERY_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )
    output_dir = Path(
        output_dir or os.environ.get("RECOVERY_COVERAGE_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR
    )
    return rc.run_gate(
        name="recovery",
        gate_label="Recovery coverage",
        baseline_path=baseline_path,
        output_dir=output_dir,
        collection_key="cells",
        metadata=FIELDS,
        covered_mode="flag",
        envelope=True,
        extra_rules=None,
        argv=argv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
