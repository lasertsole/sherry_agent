"""Advisory llm_wiki lint gate.

Runs the wiki health check and prints a severity-grouped report. By default
it never blocks CI; --strict exits 1 when any High-severity finding exists.
``--skip-if-no-wiki`` makes a fresh checkout (where the generated wiki does
not exist yet) a clean no-op even under --strict.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts.core import get_wiki_path  # noqa: E402
from skills.builtin.llm_wiki.scripts.search import (  # noqa: E402
    _format_lint_report,
    lint_wiki,
)

HIGH_KEYS = ("errors", "broken_links", "frontmatter_issues")


def high_finding_count(report: dict) -> int:
    """Count the High-severity findings shared by lint and this gate."""
    return sum(len(report.get(key) or []) for key in HIGH_KEYS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run llm_wiki lint as an advisory gate")
    parser.add_argument("--strict", action="store_true", help="exit 1 on High findings")
    parser.add_argument(
        "--skip-if-no-wiki",
        action="store_true",
        help="exit 0 without linting when the generated wiki directory is absent",
    )
    parser.add_argument(
        "--format",
        choices=("text", "markdown"),
        default="markdown",
        help="report rendering (default: markdown)",
    )
    args = parser.parse_args(argv)

    if args.skip_if_no_wiki:
        if not get_wiki_path().exists():
            print("llm_wiki lint: wiki directory not generated; skipped")
            return 0

    report = lint_wiki(format="dict")
    assert isinstance(report, dict)
    print(_format_lint_report(report, args.format))
    if args.strict and high_finding_count(report):
        print(
            f"llm_wiki lint: {high_finding_count(report)} High-severity finding(s)",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
