"""Ratchet gate: the perf hot-path matrix may only tighten.

Each ``scaled()`` case in ``tests/perf`` writes a small JSON shard to
``temp/perf-coverage/`` (override with ``PERF_COVERAGE_OUTPUT_DIR``). The shard
carries the measured growth ``factor``, the small/large timings, the enforced
``max_factor`` and the ``ceiling_seconds`` catastrophe net. This gate merges
the shards and compares them with the checked-in baseline:

* a baseline case that disappears from the run is a failure;
* a ``max_factor`` or ``ceiling_seconds`` that goes UP is a failure;
* a measured factor above the baseline budget is a failure;
* a large-case timing past the declared ceiling is a failure.

``--update`` may ratchet budgets DOWN and may add cases, but never raises an
existing budget. With no shards the gate fails by default (a silent skip used to
let a broken perf run pass); pass ``--allow-empty`` to skip deliberately.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "perf_coverage_baseline.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "temp" / "perf-coverage"

SCHEMA = 1


def _num(value) -> float | None:
    """Return a float for a numeric value, or None for missing/invalid data."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _tighter(old: float | None, new: float | None) -> float | None:
    """Return the stricter (smaller) of two budgets, ignoring missing values."""
    if old is None:
        return new
    if new is None:
        return old
    return min(old, new)


def load_shards(output_dir: Path) -> dict[str, dict]:
    """Merge every shard in ``output_dir`` into ``{case: measurement}``.

    When several shards describe one case, the worst measured factor and the
    strictest declared budgets win, so one lenient shard cannot mask another.
    """
    shard_paths = sorted(Path(output_dir).glob("*.json"))
    if not shard_paths:
        raise ValueError(f"no perf coverage shards found in {output_dir}")
    merged: dict[str, dict] = {}
    for path in shard_paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema") != SCHEMA:
            raise ValueError(f"unsupported perf shard schema in {path}")
        case = str(payload.get("case") or "")
        if not case:
            raise ValueError(f"perf shard {path} has no case name")
        current = merged.get(case)
        if current is None:
            merged[case] = dict(payload)
            continue
        current["factor"] = max(_num(current.get("factor")) or 0, _num(payload.get("factor")) or 0)
        # Keep the strictest values for the declared budgets.
        for field in ("max_factor", "ceiling_seconds"):
            current[field] = _tighter(_num(current.get(field)), _num(payload.get(field)))
    return dict(sorted(merged.items()))


def _baseline_cases(baseline: dict) -> dict:
    """Return the validated ``cases`` object of a baseline payload."""
    cases = baseline.get("cases")
    if not isinstance(cases, dict):
        raise ValueError("perf baseline has no 'cases' object")
    return cases


def compare(current: dict[str, dict], baseline: dict) -> list[str]:
    """Return human-readable ratchet violations.

    @param current Merged shard map keyed by case name.
    @param baseline A baseline dict from :func:`read_baseline`.
    @returns Violations; an empty list means the gate passes.
    """
    cases = _baseline_cases(baseline)
    failures: list[str] = []

    for case in sorted(set(cases) - set(current)):
        failures.append(f"{case}: disappeared from the perf run")

    for case in sorted(set(cases) & set(current)):
        before = cases[case] if isinstance(cases[case], dict) else {}
        now = current[case]

        old_max = _num(before.get("max_factor"))
        new_max = _num(now.get("max_factor"))
        if old_max is not None and new_max is not None and new_max > old_max:
            failures.append(f"{case}.max_factor: {old_max:g} -> {new_max:g} (raised)")

        factor = _num(now.get("factor"))
        budget = old_max if old_max is not None else new_max
        if factor is not None and budget is not None and factor > budget:
            failures.append(f"{case}: measured x{factor:.2f} exceeds baseline budget x{budget:g}")

        old_ceiling = _num(before.get("ceiling_seconds"))
        new_ceiling = _num(now.get("ceiling_seconds"))
        if old_ceiling is not None and new_ceiling is not None and new_ceiling > old_ceiling:
            failures.append(f"{case}.ceiling_seconds: {old_ceiling:g} -> {new_ceiling:g} (raised)")

        big = _num(now.get("big_s"))
        if new_ceiling is not None and big is not None and big >= new_ceiling:
            failures.append(f"{case}: large case {big:.3f}s past ceiling {new_ceiling:g}s")
    return failures


def build_baseline(current: dict[str, dict], previous: dict | None = None) -> dict:
    """Build a baseline that never raises an existing budget.

    Cases from the previous baseline are retained so ``--update`` cannot shrink
    the case set; each budget is the minimum of the old and the new value.
    """
    prior = _baseline_cases(previous) if previous is not None else {}
    cases: dict[str, dict] = {}
    for case in sorted(set(prior) | set(current)):
        old_raw = prior.get(case)
        old = old_raw if isinstance(old_raw, dict) else {}
        new = current.get(case, {})
        max_factor = _tighter(_num(old.get("max_factor")), _num(new.get("max_factor")))
        ceiling = _tighter(_num(old.get("ceiling_seconds")), _num(new.get("ceiling_seconds")))
        cases[case] = {
            "max_factor": max_factor if max_factor is not None else 0,
            "ceiling_seconds": ceiling if ceiling is not None else 0,
        }
    return {"schema": SCHEMA, "cases": cases}


def write_baseline(path: Path, baseline: dict) -> None:
    """Persist a baseline as deterministic, pretty JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(baseline, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def read_baseline(path: Path) -> dict:
    """Read and validate a schema-1 perf baseline."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema") != SCHEMA:
        raise ValueError("unsupported perf baseline schema")
    _baseline_cases(payload)
    return payload


def main(
    argv: list[str] | None = None,
    *,
    baseline_path: Path | None = None,
    output_dir: Path | None = None,
) -> int:
    """Run the perf coverage gate.

    @param argv CLI args (defaults to ``sys.argv[1:]``); ``--update`` rebuilds
        the baseline.
    @param baseline_path Override the perf baseline JSON path.
    @param output_dir Override the shard directory (used by tests).
    @returns Process exit code (0 pass, 1 fail).
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(
        baseline_path or os.environ.get("PERF_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )
    env_dir = os.environ.get("PERF_COVERAGE_OUTPUT_DIR", "").strip()
    output_dir = Path(output_dir or env_dir or DEFAULT_OUTPUT_DIR)

    if not any(Path(output_dir).glob("*.json")):
        if "--allow-empty" in argv:
            print("Perf coverage ratchet: OK (no perf shards; --allow-empty)")
            return 0
        print(
            f"Perf coverage ratchet FAILED — no shards in {output_dir}; "
            "run the perf tests or pass --allow-empty explicitly to skip",
            file=sys.stderr,
        )
        return 1

    try:
        current = load_shards(output_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Perf coverage ratchet FAILED — unusable shards: {exc}", file=sys.stderr)
        return 1

    if "--update" in argv:
        try:
            from scripts.checks.ratchet_common import diff_summary, load_any_baseline
        except ModuleNotFoundError:  # direct `python scripts/checks/...` invocation
            from ratchet_common import diff_summary, load_any_baseline

        previous: dict | None = None
        if baseline_path.is_file():
            try:
                previous = read_baseline(baseline_path)
            except (OSError, ValueError, json.JSONDecodeError):
                previous = None
        previous_payload = load_any_baseline(baseline_path)
        new_payload = build_baseline(current, previous)
        write_baseline(baseline_path, new_payload)
        print(
            f"Perf coverage ratchet: baseline updated ({len(current)} cases): "
            f"{diff_summary(previous_payload, new_payload)}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0

    if not baseline_path.is_file():
        print(
            f"Perf coverage ratchet FAILED — baseline missing at {baseline_path}; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1

    try:
        baseline = read_baseline(baseline_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Perf coverage ratchet FAILED — malformed baseline: {exc}", file=sys.stderr)
        return 1

    violations = compare(current, baseline)
    if violations:
        print("Perf coverage ratchet FAILED — budgets may only tighten:", file=sys.stderr)
        for line in violations:
            print(f"  - {line}", file=sys.stderr)
        print(
            "Fix the perf regression or adjust the baseline deliberately with "
            "python scripts/checks/check_perf_coverage.py --update",
            file=sys.stderr,
        )
        return 1
    print(f"Perf coverage ratchet: OK ({len(current)} cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
