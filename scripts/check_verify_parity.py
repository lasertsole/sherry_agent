#!/usr/bin/env python3
"""Keep verify_feature.sh --full and ci.yml verification commands aligned.

The canonical list lives in scripts/verify_steps.json. This gate extracts every
``run:`` command from ci.yml and fails when a verification command is missing
from the list, or when ci.yml gained an unlisted command without an explicit
exemption (with a reason).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STEPS = REPO_ROOT / "scripts" / "verify_steps.json"
DEFAULT_CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"

EXEMPTIONS: tuple[dict[str, str], ...] = (
    {
        "cwd": ".",
        "contains": "uv sync --frozen",
        "reason": "dependency installation is a setup step",
    },
    {
        "cwd": "client",
        "contains": "pnpm install --frozen-lockfile",
        "reason": "dependency installation is a setup step",
    },
    {
        "cwd": ".",
        "contains": 'BASE="${{ github.event',
        "reason": "CI computes the changed-file range from event metadata",
    },
    {
        "cwd": ".",
        "contains": "mapfile -t files",
        "reason": "CI applies naming checks to event-relative changed files",
    },
    {
        "cwd": ".",
        "contains": "bash scripts/hooks/check-file-size.sh",
        "reason": "CI applies file-size checks to event-relative changed files",
    },
    {
        "cwd": ".",
        "contains": "python3 scripts/checks/check_blob_size.py",
        "reason": "CI computes the changed-blob range from event metadata",
    },
    {
        "cwd": ".",
        "contains": "uv export --frozen",
        "reason": "pip-audit needs a runner-temp requirements export",
    },
    {
        "cwd": ".",
        "contains": "sudo apt-get update",
        "reason": "runner OS dependency installation",
    },
    {
        "cwd": ".",
        "contains": "python3 .github/scripts/check_ci_results.py",
        "reason": "GitHub Actions needs-map aggregation",
    },
    {
        "cwd": ".",
        "contains": "mkdir -p client/src-tauri/sherry-backend",
        "reason": "placeholder resource directory for check-only Tauri builds",
    },
)


def normalize_cwd(cwd: str | None) -> str:
    """Normalize an empty/current working directory to a dot."""
    return (cwd or ".").strip() or "."


def normalize_cmd(cmd: Any) -> str:
    """Collapse shell whitespace so folded YAML scalars compare consistently."""
    return " ".join(str(cmd).split())


def load_full_steps(path: Path = DEFAULT_STEPS) -> list[dict[str, str]]:
    """Load the full verification list from verify_steps.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    steps = data.get("full")
    if not isinstance(steps, list):
        raise ValueError(f"{path}: missing 'full' list")
    normalized: list[dict[str, str]] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not step.get("cmd"):
            raise ValueError(f"{path}: full[{index}] must be an object with cmd")
        normalized.append(
            {
                "cwd": normalize_cwd(str(step.get("cwd") or ".")),
                "cmd": normalize_cmd(step["cmd"]),
            }
        )
    return normalized


def extract_ci_commands(ci_path: Path = DEFAULT_CI) -> list[tuple[str, str]]:
    """Extract ``(cwd, normalized_run)`` for every run step in ci.yml."""
    data = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        raise ValueError(f"{ci_path}: no jobs mapping")
    commands: list[tuple[str, str]] = []
    for job in data["jobs"].values():
        if not isinstance(job, dict):
            continue
        default_cwd = (
            ((job.get("defaults") or {}).get("run") or {}).get("working-directory")
            if isinstance(job.get("defaults"), dict)
            else None
        )
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict) or "run" not in step:
                continue
            cwd = normalize_cwd(str(step.get("working-directory") or default_cwd or "."))
            commands.append((cwd, normalize_cmd(step["run"])))
    return commands


def _is_exempt(cwd: str, cmd: str, exemptions: tuple[dict[str, str], ...]) -> bool:
    return any(item["cwd"] == cwd and item["contains"] in cmd for item in exemptions)


def compare(
    full_steps: list[dict[str, str]],
    ci_commands: list[tuple[str, str]],
    exemptions: tuple[dict[str, str], ...] = EXEMPTIONS,
) -> list[str]:
    """Return parity violations between the canonical full list and ci.yml."""
    full_set = {(step["cwd"], step["cmd"]) for step in full_steps}
    ci_set = set(ci_commands)
    failures: list[str] = []
    for cwd, cmd in sorted(full_set - ci_set):
        failures.append(f"missing from ci.yml: [{cwd}] {cmd}")
    for cwd, cmd in sorted(ci_set - full_set):
        if _is_exempt(cwd, cmd, exemptions):
            continue
        failures.append(
            f"ci.yml command not in verify_steps.json full list (or exempt): [{cwd}] {cmd}"
        )
    return failures


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Check verify_feature/CI command parity")
    parser.add_argument("--steps", type=Path, default=DEFAULT_STEPS)
    parser.add_argument("--ci", type=Path, default=DEFAULT_CI)
    args = parser.parse_args(argv)
    try:
        full_steps = load_full_steps(args.steps)
        ci_commands = extract_ci_commands(args.ci)
    except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(f"verify/CI parity check FAILED - {exc}", file=sys.stderr)
        return 1
    failures = compare(full_steps, ci_commands)
    if failures:
        print("verify/CI parity check FAILED:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(
        f"verify/CI parity check: OK ({len(full_steps)} full commands, "
        f"{len(ci_commands)} CI run steps)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
