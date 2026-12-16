#!/usr/bin/env python3
"""Fail-closed aggregator for the jobs in ``ci.yml``.

GitHub reports a workflow as green when a path-filtered job is skipped. This
aggregator compares every dependency's result with the jobs that were expected
to run for the current event/path filters, so an accidental filter regression
turns ``CI required`` red instead of disappearing into a skipped job.
"""

from __future__ import annotations

import json
import os
import sys

ALWAYS_JOBS = ("changes", "version", "lint", "hygiene")
CODE_JOBS = (
    "test",
    "typecheck",
    "diff-coverage",
    "security-scan",
    "frontend-test",
    "client-windows",
)
CONDITIONAL_JOBS = ("docs-gate",)
RUST_JOBS = ("rust-checks",)
ALL_JOBS = ALWAYS_JOBS + CODE_JOBS + CONDITIONAL_JOBS + RUST_JOBS


def _truthy(value: str | bool | None) -> bool:
    """Interpret the string/bool output values emitted by paths-filter."""
    return str(value if value is not None else "").strip().lower() == "true"


def expected_jobs(
    event_name: str,
    code_changed: str | bool | None,
    docs_changed: str | bool | None,
    rust_changed: str | bool | None,
) -> dict[str, bool]:
    """Return whether each known CI job should have run for this event."""
    if event_name == "workflow_dispatch":
        return {job: True for job in ALL_JOBS}
    code = _truthy(code_changed)
    docs = _truthy(docs_changed)
    rust = _truthy(rust_changed)
    expected = {job: True for job in ALWAYS_JOBS}
    for job in CODE_JOBS:
        expected[job] = code
    expected["docs-gate"] = code or docs
    for job in RUST_JOBS:
        expected[job] = rust
    return expected


def evaluate(
    needs: dict[str, object],
    event_name: str,
    *,
    code_changed: str | bool | None,
    docs_changed: str | bool | None,
    rust_changed: str | bool | None,
) -> list[str]:
    """Return human-readable failures for a ``needs`` map."""
    expected = expected_jobs(event_name, code_changed, docs_changed, rust_changed)
    failures: list[str] = []
    for job in ALL_JOBS:
        entry = needs.get(job)
        if not isinstance(entry, dict):
            failures.append(f"{job}: missing from needs (expected={expected[job]})")
            continue
        result = str(entry.get("result") or "").strip().lower()
        if result == "success":
            continue
        if result == "skipped":
            if expected[job]:
                failures.append(f"{job}: expected to run but was skipped")
            continue
        failures.append(f"{job}: result={result or 'missing'} (expected success)")
    return failures


def main(env: dict[str, str] | None = None) -> int:
    """CLI entry point reading the GitHub Actions environment."""
    env = env if env is not None else os.environ
    raw_needs = env.get("NEEDS", "{}")
    try:
        needs = json.loads(raw_needs)
    except json.JSONDecodeError as exc:
        print(f"CI required FAILED - invalid NEEDS JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(needs, dict):
        print("CI required FAILED - NEEDS must be a JSON object", file=sys.stderr)
        return 1

    failures = evaluate(
        needs,
        env.get("EVENT_NAME", ""),
        code_changed=env.get("CODE_CHANGED"),
        docs_changed=env.get("DOCS_CHANGED"),
        rust_changed=env.get("RUST_CHANGED"),
    )
    if failures:
        print("CI required FAILED - dependency check failures:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("CI required: OK - all expected jobs succeeded or were intentionally skipped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
