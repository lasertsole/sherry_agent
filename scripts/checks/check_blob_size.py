#!/usr/bin/env python3
"""Reject newly changed blobs larger than the repository budget.

The gate compares the changed files between the event base and head commits
and checks each blob's size at the head. Large lockfiles and a few reviewed
assets are allowlisted in ``.github/blob-size-allowlist.txt``.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ALLOWLIST = REPO_ROOT / ".github" / "blob-size-allowlist.txt"
DEFAULT_MAX_BYTES = 512000


def parse_allowlist(path: Path) -> set[str]:
    """Read exact allowlisted repository-relative paths."""
    if not path.is_file():
        return set()
    allowed: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        entry = raw.strip()
        if not entry or entry.startswith("#"):
            continue
        allowed.add(entry)
    return allowed


def resolve_range(
    event_name: str,
    *,
    base_sha: str = "",
    before_sha: str = "",
    head_sha: str = "",
) -> tuple[str, str]:
    """Resolve the commit range for a PR, push, or manual dispatch."""
    if event_name == "pull_request":
        base = base_sha or before_sha
    else:
        base = before_sha or base_sha
    head = head_sha or "HEAD"
    if not base or set(base) == {"0"}:
        base = "HEAD~1"
    return base, head


def evaluate(
    blobs: list[tuple[str, int]],
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    allowlist: set[str] | None = None,
) -> list[str]:
    """Return violations for changed ``(path, size)`` pairs."""
    allowed = allowlist or set()
    failures: list[str] = []
    for path, size in blobs:
        if path in allowed:
            continue
        if size > max_bytes:
            failures.append(
                f"{path}: {size} bytes exceeds the {max_bytes}-byte limit "
                "(add a reviewed row to .github/blob-size-allowlist.txt only if justified)"
            )
    return failures


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _has_commit(root: Path, ref: str) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def changed_files(root: Path, base: str, head: str) -> list[str]:
    """Return added/copied/modified/renamed paths between two commits."""
    # -z disables core.quotePath: non-ASCII paths stay literal instead of
    # octal-escaped, so "HEAD:<path>" works for TODO/Chinese-name files too.
    output = _git(root, "diff", "-z", "--name-only", "--diff-filter=ACMR", base, head, "--")
    return [path for path in output.split("\0") if path]


def collect_blobs(root: Path, base: str, head: str) -> list[tuple[str, int]]:
    """Return ``(path, size_at_head)`` for every changed file."""
    blobs: list[tuple[str, int]] = []
    for path in changed_files(root, base, head):
        size = int(_git(root, "cat-file", "-s", f"{head}:{path}").strip())
        blobs.append((path, size))
    return blobs


def main(
    argv: list[str] | None = None,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Check changed blob sizes")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--allowlist", type=Path, default=DEFAULT_ALLOWLIST)
    parser.add_argument("--repo", type=Path, default=repo_root or REPO_ROOT)
    args = parser.parse_args(argv)
    env = env if env is not None else os.environ
    root = args.repo

    base = args.base
    head = args.head
    if not base:
        base, resolved_head = resolve_range(
            env.get("GITHUB_EVENT_NAME", ""),
            base_sha=env.get("GITHUB_BASE_SHA", ""),
            before_sha=env.get("GITHUB_BEFORE_SHA", ""),
            head_sha=head or env.get("GITHUB_HEAD_SHA", ""),
        )
        head = resolved_head
    head = head or "HEAD"
    if not _has_commit(root, base):
        print(f"blob-size: base commit '{base}' is unavailable; skipping")
        return 0
    try:
        blobs = collect_blobs(root, base, head)
    except subprocess.CalledProcessError as exc:
        print(f"blob-size: git check failed: {exc}", file=sys.stderr)
        return 1
    failures = evaluate(
        blobs,
        max_bytes=args.max_bytes,
        allowlist=parse_allowlist(args.allowlist),
    )
    if failures:
        print("blob-size check FAILED:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"blob-size check: OK ({len(blobs)} changed blob(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
