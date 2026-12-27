#!/usr/bin/env python3
"""Ratchet gate: `reportAny` / `reportExplicitAny` on the strict-checked subset.

1.2 of the code-quality audit found that basedpyright's ``standard`` mode does
not flag ``Any`` proliferation, and ``# type: ignore`` suppresses diagnostics
by design. Adding ``reportAny`` / ``reportExplicitAny`` to the whole product
tree at once would drown CI in pre-existing debt, so this gate scopes strict
rules to the subset of files that were cleaned in B4-B8 (WebSocket adapters,
checkpointer, Win32 launcher, PTC stubs, hot-path helpers, code_intel semantic
layer) and ratchets their count so new ``Any`` cannot creep back in.

The checked-in ``pyright_strict_subset.json`` defines the file set; the number
may only decrease. Run ``--update`` in the same commit that intentionally lowers
the debt to ratchet the baseline down.

Usage::

    python scripts/checks/check_strict_subset.py            # gate (CI)
    python scripts/checks/check_strict_subset.py --update   # re-baseline after a drop
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / "scripts" / "checks" / "pyright_strict_subset.json"
BASELINE = REPO_ROOT / "scripts" / "checks" / "strict_subset_baseline.json"
STRICT_RULES = frozenset({"reportAny", "reportExplicitAny"})


def measure(config: Path = CONFIG) -> dict:
    proc = subprocess.run(
        ["uv", "run", "--no-sync", "basedpyright", "-p", str(config), "--outputjson"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    out = proc.stdout.strip()
    start = out.find("{")
    if start < 0:
        raise SystemExit(
            f"check_strict_subset: basedpyright produced no JSON (exit {proc.returncode})\n"
            f"{proc.stderr[-2000:]}"
        )
    report = json.loads(out[start:])
    counts: Counter[str] = Counter()
    for item in report.get("generalDiagnostics") or []:
        rule = str(item.get("rule") or "")
        if rule in STRICT_RULES and item.get("severity") in ("error", "warning"):
            counts[rule] += 1
    return {"total": sum(counts.values()), "by_rule": dict(sorted(counts.items()))}


def _load_baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def _write_baseline(payload: dict) -> None:
    BASELINE.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    current = measure()
    baseline = _load_baseline()
    base_total = int(baseline.get("total") or 0)

    if "--update" in argv:
        _write_baseline({"rule": baseline.get("rule", ""), **current})
        print(f"strict-subset ratchet: baseline updated {base_total} -> {current['total']}")
        return 0

    if current["total"] > base_total:
        print(
            f"strict-subset ratchet FAILED — Any diagnostics may only decrease: "
            f"{base_total} -> {current['total']} (+{current['total'] - base_total})",
            file=sys.stderr,
        )
        for rule, count in current["by_rule"].items():
            before = int((baseline.get("by_rule") or {}).get(rule) or 0)
            if count > before:
                print(f"  {rule}: {before} -> {count} (+{count - before})", file=sys.stderr)
        print("Replace Any with concrete types / Protocols, or narrow the ignore.", file=sys.stderr)
        return 1

    if current["total"] < base_total:
        print(
            f"strict-subset ratchet: OK ({base_total} -> {current['total']}); "
            "run check_strict_subset.py --update to ratchet the baseline down"
        )
    else:
        print(f"strict-subset ratchet: OK (total {current['total']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
