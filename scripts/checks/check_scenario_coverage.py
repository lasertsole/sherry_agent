"""Ratchet gate: business-scenario coverage may only go up.

The registry (``scenario_registry.json``) is the single source of truth for user
scenarios: 18 domains, 16 user cases, 16 edge cases, 70 packaged E2E features
and 16 real-LLM E2E files. Backend/frontend matrix tests and the packaged E2E
runner self-report covered cells into ``temp/scenario-coverage/`` shards. The
gate merges them and compares the merged view with a checked-in baseline.

Runner-specific cells (``packaged_e2e``, ``llm_e2e``) are only enforced when the
corresponding ``--require-runner`` is passed, so PR gates can run offline while
nightly jobs require the full matrix.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "scenario_coverage_baseline.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "scenario-coverage"
DEFAULT_REGISTRY = REPO_ROOT / "scripts" / "checks" / "scenario_registry.json"

RUNNERS = ("pytest_backend", "vitest_frontend", "packaged_e2e", "llm_e2e")


def _load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_registry(path: Path | None = None) -> dict[str, dict]:
    """Load the scenario registry cell map."""
    path = Path(path or os.environ.get("SCENARIO_REGISTRY") or DEFAULT_REGISTRY)
    payload = _load_json(path)
    return payload.get("cells") or {}


def merge_shards(output_dir: Path) -> dict[str, dict]:
    """Merge coverage shards into ``{cell: {covered, nodeids, runners}}``."""
    directory = Path(output_dir)
    paths = sorted(directory.glob("*.json"))
    if not paths:
        raise ValueError(f"no scenario coverage shards found in {directory}")
    merged: dict[str, dict] = {}
    for path in paths:
        payload = _load_json(path)
        if payload.get("schema") != 1:
            raise ValueError(f"unsupported scenario coverage schema in {path}")
        shard_name = str(payload.get("shard") or path.stem)
        runner = (
            "packaged_e2e"
            if "packaged" in shard_name
            else "llm_e2e"
            if "llm" in shard_name
            else "vitest_frontend"
            if "frontend" in shard_name
            else "pytest_backend"
        )
        for cell, data in (payload.get("cells") or {}).items():
            entry = merged.setdefault(cell, {"covered": 0, "nodeids": [], "runners": set()})
            covered = int((data.get("covered") or 0) if isinstance(data, dict) else 0)
            entry["covered"] = max(entry["covered"], covered)
            for nodeid in (data.get("nodeids") or []) if isinstance(data, dict) else []:
                if nodeid not in entry["nodeids"]:
                    entry["nodeids"].append(nodeid)
            if covered:
                entry["runners"].add(runner)
    return dict(sorted(merged.items()))


def _serialisable(current: dict[str, dict]) -> dict[str, dict]:
    return {
        cell: {
            "covered": data["covered"],
            "nodeids": data["nodeids"],
            "runners": sorted(data["runners"]),
        }
        for cell, data in current.items()
    }


def compare(
    current: dict[str, dict],
    baseline: dict[str, dict],
    registry: dict[str, dict],
    *,
    required_runners: tuple[str, ...] = (),
) -> list[str]:
    """Return ratchet and registry violations."""
    failures: list[str] = []
    for cell in registry:
        if cell not in current:
            meta = registry[cell]
            kind = meta.get("kind")
            runner = meta.get("required_runner")
            if kind == "domain":
                # A domain is covered indirectly by any uc/ec in the same domain.
                continue
            if runner in required_runners:
                failures.append(f"{cell}: not run ({runner})")
    for cell, data in current.items():
        if cell not in registry:
            failures.append(f"{cell}: missing from scenario registry")
        if cell not in baseline:
            failures.append(f"{cell}: missing from baseline")
        else:
            was = int(baseline[cell].get("covered") or 0)
            now = int(data["covered"])
            if now < was:
                failures.append(f"{cell}: {was} -> {now} (-{was - now})")
    # Runner-specific cells that were not executed are allowed to be absent:
    # a PR gate runs only backend/frontend, so packaged/llm cells are simply not
    # present in the merged shards. They are enforced when their runner is in
    # ``required_runners`` (handled in the registry loop above).
    for cell in baseline:
        if cell in current:
            continue
        meta = registry.get(cell, {})
        runner = meta.get("required_runner")
        kind = meta.get("kind")
        if kind == "domain":
            # Domains are an aggregate view covered indirectly by their uc/ec cells.
            continue
        if runner in ("packaged_e2e", "llm_e2e") and runner not in required_runners:
            continue
        failures.append(f"{cell}: disappeared from the scenario run")
    return failures


def main(
    argv: list[str] | None = None,
    *,
    baseline_path: Path | None = None,
    output_dir: Path | None = None,
    registry_path: Path | None = None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(
        baseline_path or os.environ.get("SCENARIO_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )
    output_dir = Path(
        output_dir or os.environ.get("SCENARIO_COVERAGE_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR
    )
    registry = load_registry(registry_path)
    try:
        current = merge_shards(output_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Scenario coverage ratchet FAILED — no usable shards: {exc}", file=sys.stderr)
        return 1
    serialisable = _serialisable(current)

    if "--update" in argv:
        try:
            from scripts.checks.ratchet_common import diff_summary, load_any_baseline
        except ModuleNotFoundError:  # direct `python scripts/checks/...` invocation
            from ratchet_common import diff_summary, load_any_baseline

        previous = load_any_baseline(baseline_path)
        write_baseline(baseline_path, serialisable)
        print(
            f"Scenario coverage ratchet: baseline updated ({len(current)} cells): "
            f"{diff_summary(previous, {'schema': 1, 'cells': serialisable})}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0
    if not baseline_path.is_file():
        print(
            f"Scenario coverage ratchet FAILED — baseline missing at {baseline_path}; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1

    baseline = _load_json(baseline_path).get("cells") or {}
    required = tuple(a.split("=", 1)[1] for a in argv if a.startswith("--require-runner="))
    failures = compare(current, baseline, registry, required_runners=required)
    if failures:
        print("Scenario coverage ratchet FAILED — coverage may only increase:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"Scenario coverage ratchet: OK ({len(current)} cells)")
    return 0


def write_baseline(path: Path, cells: dict[str, dict]) -> None:
    """Write a schema-1 baseline envelope."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"schema": 1, "cells": cells}, indent=2, sort_keys=True, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    raise SystemExit(main())
