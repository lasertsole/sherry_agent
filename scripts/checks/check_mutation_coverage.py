"""Ratchet gate for per-module mutation scores (nightly, non-blocking on PR).

The gate reads normalized stats produced by :mod:`scripts.checks.mutation_stats`
and enforces three rules: the module set may only grow, ``killed`` may not
decrease, and ``score`` may not fall more than 0.005 below the reviewed
baseline. ``--update`` is reserved for deliberate baseline review commits.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "mutation_coverage_baseline.json"
SCORE_TOLERANCE = 0.005


def load(path: Path) -> dict[str, Any]:
    """Load a normalized mutation stats/baseline JSON file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data.get("modules"), dict):
        raise ValueError(f"{path}: missing 'modules' map")
    return data


def compare(current: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Return ratchet violations for current stats against a baseline."""
    now = current["modules"]
    before = baseline["modules"]
    failures: list[str] = []
    for module, old in before.items():
        if module not in now:
            failures.append(f"module {module}: missing from stats")
            continue
        new = now[module]
        old_killed = int(old.get("killed", 0))
        new_killed = int(new.get("killed", 0))
        if new_killed < old_killed:
            failures.append(f"module {module}: killed {old_killed} -> {new_killed}")
        old_score = float(old.get("score", 0.0))
        new_score = float(new.get("score", 0.0))
        if new_score < old_score - SCORE_TOLERANCE:
            failures.append(f"module {module}: score {old_score:.4f} -> {new_score:.4f}")
    return failures


def write_baseline(path: Path, stats: dict[str, Any]) -> None:
    """Persist a reviewed stats payload as the new baseline."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(stats, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Run the mutation ratchet and return a process exit code."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args(argv)

    try:
        current = load(args.input)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Mutation coverage ratchet FAILED — {exc}", file=sys.stderr)
        return 1

    if args.update:
        try:
            from scripts.checks.ratchet_common import diff_summary, load_any_baseline
        except ModuleNotFoundError:  # direct `python scripts/checks/...` invocation
            from ratchet_common import diff_summary, load_any_baseline

        previous = load_any_baseline(args.baseline)
        write_baseline(args.baseline, current)
        print(
            f"Mutation coverage ratchet: baseline updated "
            f"({len(current['modules'])} modules): {diff_summary(previous, current)}"
        )
        return 0

    try:
        baseline = load(args.baseline)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Mutation coverage ratchet FAILED — malformed baseline: {exc}", file=sys.stderr)
        return 1

    failures = compare(current, baseline)
    if failures:
        print("Mutation coverage ratchet FAILED:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(f"Mutation coverage ratchet: OK ({len(current['modules'])} modules)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
