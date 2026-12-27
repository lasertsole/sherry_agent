"""Ratchet gate: FSM matrix coverage may only go up.

Matrix tests write structured JSON shards to ``temp/fsm-coverage/`` (override
with ``FSM_COVERAGE_OUTPUT_DIR``). This script merges the shards and compares
them with the checked-in baseline. A missing FSM, a missing dimension, or a
lower covered count fails the gate. ``--update`` deliberately rewrites the
baseline and must be used only in a reviewed commit that adds coverage.

Shard loading and schema validation come from :mod:`ratchet_common`. The merge
and compare steps keep the legacy nested shape (one entry per FSM with four
dimension counts) so the checked-in baseline file format is unchanged.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Allow ``python scripts/checks/check_fsm_coverage.py`` from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.checks import ratchet_common as rc  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "fsm_coverage_baseline.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "fsm-coverage"
DIMENSIONS = ("states", "transitions", "pairs", "events")


def merge_shards(output_dir: Path) -> dict:
    """Merge every shard into one ``{fsm: {dimension: {"covered": n}}}`` map."""
    shards = rc.load_shards(
        output_dir,
        collection_key="fsms",
        missing_message=f"no FSM coverage shards found in {output_dir}",
    )
    merged: dict[str, dict[str, int]] = {}
    for shard in shards:
        for fsm, dimensions in (shard.get("fsms") or {}).items():
            target = merged.setdefault(fsm, {})
            for dimension in DIMENSIONS:
                covered = int((dimensions.get(dimension) or {}).get("covered") or 0)
                target[dimension] = max(target.get(dimension, 0), covered)
    return {
        fsm: {dimension: {"covered": int(dimensions.get(dimension, 0))} for dimension in DIMENSIONS}
        for fsm, dimensions in sorted(merged.items())
    }


def compare(current: dict, baseline: dict) -> list[str]:
    """Return human-readable ratchet violations."""
    failures: list[str] = []
    for fsm, dimensions in current.items():
        if fsm not in baseline:
            failures.append(f"{fsm}: missing from baseline")
            continue
        for dimension in DIMENSIONS:
            now = int((dimensions.get(dimension) or {}).get("covered") or 0)
            before = int((baseline[fsm].get(dimension) or {}).get("covered") or 0)
            if now < before:
                failures.append(f"{fsm}.{dimension}: {before} -> {now} (-{before - now})")
    for fsm in baseline:
        if fsm not in current:
            failures.append(f"{fsm}: disappeared from the matrix run")
    return failures


def main(
    argv: list[str] | None = None,
    *,
    baseline_path: Path | None = None,
    output_dir: Path | None = None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(
        baseline_path or os.environ.get("FSM_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )
    output_dir = Path(output_dir or os.environ.get("FSM_COVERAGE_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR)
    try:
        current = merge_shards(output_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"FSM coverage ratchet FAILED — no usable shards: {exc}", file=sys.stderr)
        return 1

    if "--update" in argv:
        previous = rc.load_any_baseline(baseline_path)
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(current, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(
            f"FSM coverage ratchet: baseline updated ({len(current)} FSMs): "
            f"{rc.diff_summary(previous, current)}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0

    if not baseline_path.is_file():
        print(
            f"FSM coverage ratchet FAILED — baseline missing at {baseline_path}; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    failures = compare(current, baseline)
    if failures:
        print("FSM coverage ratchet FAILED — coverage may only increase:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        print(
            "Add or fix the matrix tests; do not update the baseline unless the "
            "coverage increase is intentional: python scripts/checks/check_fsm_coverage.py --update",
            file=sys.stderr,
        )
        return 1
    print(f"FSM coverage ratchet: OK ({len(current)} FSMs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
