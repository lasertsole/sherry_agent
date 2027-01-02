#!/usr/bin/env python3
"""CI mirror of the local frontend/skill boundary hooks.

The pre-commit hooks reject stray frontend files outside ``client/`` and
``SKILL.md`` outside ``skills/``. This script applies the same rules to every
tracked file so a ``--no-verify`` commit cannot bypass them.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

FRONTEND_SUFFIXES = (".css", ".rs", ".js", ".ts", ".mjs", ".vue")
# docs/ is the GitHub Pages landing page deployed by pages.yml; index.html
# references app.js and styles.css as its static assets.
FRONTEND_ALLOWLIST = frozenset({"scripts/version.mjs", "docs/app.js", "docs/styles.css"})
SKILL_ALLOWLIST = frozenset({"vendor/ldw/skills/dynamic-workflow/SKILL.md"})


def find_violations(paths: list[str]) -> list[str]:
    """Return tracked paths that violate the frontend/skill boundary rules."""
    violations: list[str] = []
    for path in paths:
        normalized = path.replace("\\", "/")
        if (
            normalized.endswith(FRONTEND_SUFFIXES)
            and not normalized.startswith("client/")
            and normalized not in FRONTEND_ALLOWLIST
        ):
            violations.append(
                f"{normalized}: frontend/Rust file must stay under client/ "
                "(or be explicitly allowlisted)"
            )
        if (
            normalized.rsplit("/", 1)[-1] == "SKILL.md"
            and not normalized.startswith("skills/")
            and normalized not in SKILL_ALLOWLIST
        ):
            violations.append(
                f"{normalized}: SKILL.md must stay under skills/ (or be explicitly allowlisted)"
            )
    return violations


def tracked_files(root: Path = REPO_ROOT) -> list[str]:
    """List git-tracked paths relative to the repository root."""
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [path for path in result.stdout.split("\0") if path]


def main(root: Path = REPO_ROOT) -> int:
    """Scan the tracked tree and print every boundary violation."""
    violations = find_violations(tracked_files(root))
    if violations:
        print("Repository boundary check FAILED:", file=sys.stderr)
        for line in violations:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("Repository boundary check: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
