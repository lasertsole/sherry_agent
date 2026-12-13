"""Ratchet gate: failure-recovery matrix coverage may only go up.

Recovery matrix tests (backend pytest + frontend Vitest) self-report the cells
they exercised into ``temp/recovery-coverage/*.json``. This script merges the
shards and compares them with the checked-in baseline:

* a baseline cell with no shard entry -> "disappeared";
* a covered count below the baseline -> regression;
* a cell whose layer/fault/expected changed -> metadata drift;
* a new cell not in the baseline -> the baseline must be updated deliberately.

``--update`` rewrites the baseline and must only be used in a reviewed commit
that adds coverage.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "recovery_coverage_baseline.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "recovery-coverage"
FIELDS = ("layer", "fault", "expected")


def merge_shards(output_dir: Path) -> dict[str, dict]:
    """Merge every shard into ``{cell: {layer, fault, expected, covered}}``."""
    merged: dict[str, dict] = {}
    shard_paths = sorted(output_dir.glob("*.json"))
    if not shard_paths:
        raise ValueError(f"no recovery coverage shards found in {output_dir}")
    for path in shard_paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema") != 1:
            raise ValueError(f"unsupported recovery coverage schema in {path}")
        for cell, data in (payload.get("cells") or {}).items():
            if not isinstance(data, dict):
                raise ValueError(f"cell {cell!r} in {path} is not an object")
            entry = {
                "layer": str(data.get("layer") or ""),
                "fault": str(data.get("fault") or ""),
                "expected": str(data.get("expected") or ""),
                "covered": int(data.get("covered") or 0),
            }
            existing = merged.get(cell)
            if existing is None:
                merged[cell] = entry
                continue
            for field in FIELDS:
                if existing[field] != entry[field]:
                    raise ValueError(
                        f"cell {cell!r} has conflicting {field}: "
                        f"{existing[field]!r} vs {entry[field]!r} ({path})"
                    )
            # `covered` is a flag: a shard reporting 0 means the cell's test
            # ran but did not cover it, so one bad shard must not be masked by
            # a good one from another worker/suite.
            existing["covered"] = min(existing["covered"], entry["covered"])
    return dict(sorted(merged.items()))


def compare(current: dict[str, dict], baseline: dict[str, dict]) -> list[str]:
    """Return human-readable ratchet violations."""
    failures: list[str] = []
    for cell, data in current.items():
        before = baseline.get(cell)
        if before is None:
            failures.append(f"{cell}: missing from baseline")
            continue
        for field in FIELDS:
            if str(before.get(field) or "") != str(data.get(field) or ""):
                failures.append(f"{cell}.{field}: {before.get(field)!r} -> {data.get(field)!r}")
        now = int(data.get("covered") or 0)
        was = int(before.get("covered") or 0)
        if now < was:
            failures.append(f"{cell}: {was} -> {now} (-{was - now})")
    for cell in baseline:
        if cell not in current:
            failures.append(f"{cell}: disappeared from the matrix run")
    return failures


def _write_baseline(path: Path, cells: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": 1,
        "cells": {
            cell: {field: data[field] for field in (*FIELDS, "covered")}
            for cell, data in cells.items()
        },
    }
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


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
    try:
        current = merge_shards(output_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Recovery coverage ratchet FAILED — no usable shards: {exc}", file=sys.stderr)
        return 1

    if "--update" in argv:
        _write_baseline(baseline_path, current)
        print(f"Recovery coverage ratchet: baseline updated ({len(current)} cells)")
        return 0

    if not baseline_path.is_file():
        _write_baseline(baseline_path, current)
        print(f"Recovery coverage ratchet: baseline initialised ({len(current)} cells)")
        return 0

    try:
        baseline_payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Recovery coverage ratchet FAILED — malformed baseline: {exc}", file=sys.stderr)
        return 1
    if baseline_payload.get("schema") != 1:
        print("Recovery coverage ratchet FAILED — unsupported baseline schema", file=sys.stderr)
        return 1
    baseline = baseline_payload.get("cells") or {}
    if not isinstance(baseline, dict):
        print("Recovery coverage ratchet FAILED — baseline.cells is not an object", file=sys.stderr)
        return 1

    failures = compare(current, baseline)
    if failures:
        print(
            "Recovery coverage ratchet FAILED — coverage may only increase:",
            file=sys.stderr,
        )
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        print(
            "Add or fix the recovery matrix tests; do not update the baseline unless "
            "the coverage increase is intentional: "
            "python scripts/checks/check_recovery_coverage.py --update",
            file=sys.stderr,
        )
        return 1
    print(f"Recovery coverage ratchet: OK ({len(current)} cells)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
