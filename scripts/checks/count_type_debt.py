"""Measure the basedpyright type debt, per subtree.

The 2026-12-07 engineering plan (stage 10, §8) needs a NUMBER for the type
debt so a ratchet can stop it from growing. ``ignore`` in pyproject.toml
suppresses the diagnostics of the listed trees entirely, so this script runs
ONE basedpyright pass over the PRODUCT trees and attributes every diagnostic
to the first path segment.

Usage::

    python scripts/checks/count_type_debt.py             # JSON on stdout
    python scripts/checks/count_type_debt.py --write     # rewrite scripts/checks/type_debt_baseline.json

A tree still listed under basedpyright ``ignore`` reports 0 here — that number
is honest for the ratchet (an ignored tree cannot regress), and removing the
tree from ``ignore`` makes its real count appear at once, which the plan
handles by re-baselining that one time.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "scripts" / "checks" / "type_debt_baseline.json"

# Trees the ratchet owns, one first path segment each. The measured set is
# EXACTLY these roots: a whole-repo basedpyright pass crawls skills/evals/
# scripts and takes ~1 h on the PRoot dev host, while these trees finish in
# minutes. tests/ joined on 2026-12-08 once its 3,083-diagnostic burn-down
# reached zero (see the now-deleted type-debt plan); docs/vendor hold no
# analyzed Python.
TRACKED = (
    "agent",
    "models",
    "server",
    "runtime",
    "pub",
    "config",
    "context_engine",
    "fleet",
    "channels",
    "plugins",
    "superagent",
    "tests",
)
_TRACKED = set(TRACKED)


def _run_basedpyright() -> dict:
    proc = subprocess.run(
        ["uv", "run", "--no-sync", "basedpyright", "--outputjson", *TRACKED],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    out = proc.stdout.strip()
    start = out.find("{")
    if start < 0:
        raise SystemExit(
            "count_type_debt: basedpyright produced no JSON output "
            f"(exit {proc.returncode})\n{proc.stderr[-2000:]}"
        )
    try:
        return json.loads(out[start:])
    except json.JSONDecodeError as exc:
        raise SystemExit(f"count_type_debt: unparsable basedpyright JSON: {exc}") from exc


def _subtree(rel_path: str) -> str:
    rel = rel_path.replace("\\", "/").lstrip("./")
    head = rel.split("/", 1)[0]
    return head if head in _TRACKED else "other"


def measure() -> dict:
    report = _run_basedpyright()
    diagnostics = report.get("generalDiagnostics") or []
    by_subtree: dict[str, int] = {name: 0 for name in TRACKED}
    by_subtree["other"] = 0
    by_rule: dict[str, int] = {}
    files: set[str] = set()
    total = 0
    for item in diagnostics:
        severity = item.get("severity")
        if severity not in ("error", "warning"):
            continue
        path = str(item.get("file") or "")
        files.add(path)
        subtree = _subtree(path)
        by_subtree[subtree] = by_subtree.get(subtree, 0) + 1
        rule = str(item.get("rule") or "unknown")
        by_rule[rule] = by_rule.get(rule, 0) + 1
        total += 1
    summary = report.get("summary") or {}
    return {
        "date": str(date.today()),
        "total": total,
        "by_subtree": by_subtree,
        "files_affected": len(files),
        "reported_errors": int(summary.get("errorCount") or 0),
        "reported_warnings": int(summary.get("warningCount") or 0),
        "by_rule": dict(sorted(by_rule.items(), key=lambda item: -item[1])),
    }


def main(argv: list[str]) -> int:
    payload = measure()
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if "--write" in argv:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(text, encoding="utf-8")
        print(f"type debt baseline written: {BASELINE} (total {payload['total']})")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
