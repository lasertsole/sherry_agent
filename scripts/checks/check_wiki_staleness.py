#!/usr/bin/env python3
"""Advisory staleness gate for deterministic code_wiki exports.

For each exported page, read frontmatter ``sources`` and compare them with
``git diff --name-only <state.source_sha> HEAD`` in the indexed repository.
When git cannot answer (no repository, unknown SHA), fall back to source file
mtimes newer than ``state.generated_at``. The gate never blocks unless
``--strict`` is passed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, UTC
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
STATE_FILE = ".codewiki-state.json"
_SOURCES_RE = re.compile(r"^sources:\s*\[(.*)\]\s*$", re.MULTILINE)


def _resolve_path(value: object) -> Path:
    path = Path(str(value or ""))
    if path.is_absolute():
        return path
    candidate = REPO_ROOT / path
    return candidate if candidate.exists() else path


def extract_sources(content: str) -> list[str]:
    """Read the JSON-ish ``sources`` list from Markdown frontmatter."""
    match = _SOURCES_RE.search(content)
    if not match or not match.group(1).strip():
        return []
    raw = match.group(1).strip()
    try:
        values = json.loads(f"[{raw}]")
    except (TypeError, ValueError):
        values = [part.strip().strip("\"'") for part in raw.split(",")]
    return [str(value).lstrip("./") for value in values if str(value).strip()]


def git_changed_files(source_path: Path, sha: str) -> list[str] | None:
    """Return changed paths since *sha*, or None when git cannot answer."""
    if not source_path.is_dir() or not sha or sha == "uncommitted":
        return None
    try:
        completed = subprocess.run(  # noqa: S603 - fixed git binary, list argv
            ["git", "-C", str(source_path), "diff", "--name-only", sha, "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return [line.strip().lstrip("./") for line in completed.stdout.splitlines() if line.strip()]


def mtime_changed_files(source_path: Path, generated_at: str, sources: list[str]) -> set[str]:
    """Return sources modified after the export timestamp."""
    try:
        generated = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return set()
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=UTC)
    changed: set[str] = set()
    for source in sources:
        path = source_path / source
        if not path.is_file():
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        if modified > generated:
            changed.add(source)
    return changed


def scan_state(state_path: Path) -> dict:
    """Find stale pages for one code_wiki export."""
    findings: list[dict] = []
    notes: list[str] = []
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"findings": [{"kind": "state_unreadable", "detail": str(exc)}], "notes": notes}
    wiki_dir = state_path.parent
    source_path = _resolve_path(state.get("source_path"))
    sha = str(state.get("source_sha") or "")
    generated_at = str(state.get("generated_at") or "")
    changed = git_changed_files(source_path, sha)
    git_available = changed is not None
    if not git_available:
        notes.append("git diff unavailable; using source mtimes")
        changed = []
    changed_set = set(changed)

    for page in sorted(wiki_dir.rglob("*.md")):
        rel_path = page.relative_to(wiki_dir).as_posix()
        try:
            content = page.read_text(encoding="utf-8")
        except OSError as exc:
            findings.append(
                {"file": rel_path, "line": 1, "kind": "page_unreadable", "detail": str(exc)}
            )
            continue
        sources = extract_sources(content)
        if not sources:
            continue
        stale = sorted(set(sources) & changed_set)
        if not stale and not git_available:
            stale = sorted(mtime_changed_files(source_path, generated_at, sources))
        for source in stale:
            findings.append({"file": rel_path, "source": source})

    notes.append(f"source_sha={sha or 'uncommitted'}; {len(changed_set)} changed file(s)")
    return {"findings": findings, "notes": notes}


def scan_wiki(target: Path) -> dict:
    """Scan every state file under *target*; return combined findings."""
    target = target.expanduser().resolve()
    state_files = (
        [target / STATE_FILE]
        if (target / STATE_FILE).is_file()
        else sorted(target.rglob(STATE_FILE))
        if target.is_dir()
        else []
    )
    findings: list[dict] = []
    notes: list[str] = []
    for state_path in state_files:
        report = scan_state(state_path)
        findings.extend(report["findings"])
        notes.extend(report["notes"])
    if not state_files:
        notes.append(f"no {STATE_FILE} found under {target}")
    return {"findings": findings, "notes": notes}


def format_report(report: dict, style: str) -> str:
    """Render stale pages and notes in plain text or Markdown."""
    findings = report.get("findings") or []
    notes = report.get("notes") or []
    lines = ["## Code wiki staleness" if style == "markdown" else "[Code wiki staleness]"]
    lines.append(f"stale pages: {len(findings)}")
    for item in findings:
        if isinstance(item, dict):
            lines.append(f"- {item.get('file', '?')} <- {item.get('source', '')}")
        else:
            lines.append(f"- {item}")
    if notes:
        lines.append("")
        lines.extend(f"- note: {note}" for note in notes)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check code_wiki staleness as an advisory gate")
    parser.add_argument("target", nargs="?", type=Path, default=Path("."))
    parser.add_argument("--strict", action="store_true", help="exit 1 when stale pages exist")
    parser.add_argument(
        "--format", choices=("text", "markdown"), default="markdown", help="report style"
    )
    args = parser.parse_args(argv)

    report = scan_wiki(args.target)
    print(format_report(report, args.format))
    if args.strict and report["findings"]:
        print(
            f"code_wiki staleness: {len(report['findings'])} stale page(s)",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
