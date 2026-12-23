"""Ratchet gate: the type debt may only go down.

`count_type_debt.py` measures every basedpyright error/warning, attributed to a
first path segment. This script compares that measurement with the checked-in
baseline ``scripts/checks/type_debt_baseline.json`` and FAILS when a tracked subtree (or the
grand total) grew.

Usage::

    python scripts/checks/check_type_debt.py            # gate (CI)
    python scripts/checks/check_type_debt.py --update   # re-baseline after a real drop

Behaviour:

* No baseline yet → FAIL (initialise deliberately with ``--update`` in a reviewed commit).
* A subtree missing from the baseline → FAIL (a new tree cannot slip in
  unmeasured).
* A subtree or the total above its baseline → FAIL naming the delta.
* Everything at or below baseline → pass, and hint that ``--update`` can
  ratchet the baseline down.

Dropping a tree from basedpyright's ``ignore`` legitimately jumps its count;
run ``--update`` in that same commit so the ratchet records the new floor.
"""

from __future__ import annotations

import json
import sys

from count_type_debt import BASELINE, measure


def _load_baseline() -> dict | None:
    if not BASELINE.is_file():
        return None
    try:
        return json.loads(BASELINE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write(payload: dict) -> None:
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    current = measure()
    baseline = _load_baseline()

    if baseline is None and "--update" not in argv:
        print(
            "type-debt ratchet FAILED — baseline missing; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1

    if "--update" in argv:
        try:
            from scripts.checks.ratchet_common import diff_summary
        except ModuleNotFoundError:  # direct `python scripts/checks/...` invocation
            from ratchet_common import diff_summary

        _write(current)
        print(
            f"type-debt ratchet: baseline updated to {current['total']}: "
            f"{diff_summary(baseline, current)}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0

    base_total = int(baseline.get("total") or 0)
    base_sub = {str(k): int(v or 0) for k, v in (baseline.get("by_subtree") or {}).items()}

    failures: list[str] = []
    for tree, count in current["by_subtree"].items():
        if count == 0:
            continue
        if tree not in base_sub:
            failures.append(f"{tree}: {count} (no baseline entry — new tracked tree)")
            continue
        if count > base_sub[tree]:
            failures.append(f"{tree}: {base_sub[tree]} → {count} (+{count - base_sub[tree]})")

    if current["total"] > base_total:
        failures.append(
            f"total: {base_total} → {current['total']} (+{current['total'] - base_total})"
        )

    if failures:
        print("type-debt ratchet FAILED — the debt may only decrease:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        print(
            "Fix the new diagnostics, or re-baseline deliberately after removing a tree "
            "from basedpyright's ignore list: python scripts/checks/check_type_debt.py --update",
            file=sys.stderr,
        )
        return 1

    if current["total"] < base_total:
        print(
            f"type-debt ratchet: OK ({base_total} → {current['total']}); "
            "run check_type_debt.py --update to ratchet the baseline down"
        )
    else:
        print(f"type-debt ratchet: OK (total {current['total']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
