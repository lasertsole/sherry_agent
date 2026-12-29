#!/usr/bin/env python3
"""Advisory verification gate for deterministic code_wiki exports.

Reads ``.codewiki-state.json`` trees and checks that:

* every frontmatter ``sources`` entry exists in the indexed source tree;
* Mermaid ``classDiagram`` classes and flowchart labels resolve to real
  symbols, documented modules, or source top-level directories;
* code fences are balanced;
* ``markdown`` link style exports contain no leftover ``[[wikilinks]]``.

The gate is advisory by default; ``--strict`` exits 1 when findings exist.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import TypedDict

REPO_ROOT = Path(__file__).resolve().parents[2]
STATE_FILE = ".codewiki-state.json"
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_SOURCES_RE = re.compile(r"^sources:\s*\[(.*)\]\s*$", re.MULTILINE)
_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE)
_BRACKET_RE = re.compile(r"(?:\[|\()(.*?)(?:\]|\))")


class _FenceState(TypedDict):
    marker: str
    length: int
    lang: str
    start: int
    lines: list[str]


def _resolve_path(value: object) -> Path:
    path = Path(str(value or ""))
    if path.is_absolute():
        return path
    candidate = REPO_ROOT / path
    return candidate if candidate.exists() else path


def extract_sources(content: str) -> list[str]:
    """Read the JSON-ish ``sources`` list from Markdown frontmatter."""
    match = _SOURCES_RE.search(content)
    if not match:
        return []
    raw = match.group(1).strip()
    if not raw:
        return []
    try:
        values = json.loads(f"[{raw}]")
    except (TypeError, ValueError):
        values = [part.strip().strip("\"'") for part in raw.split(",")]
    return [str(value) for value in values if str(value).strip()]


def extract_mermaid_blocks(content: str) -> tuple[list[tuple[int, str]], bool]:
    """Return ``(start_line, block)`` pairs and whether a fence is unclosed."""
    blocks: list[tuple[int, str]] = []
    current: _FenceState | None = None
    for line_no, line in enumerate(content.splitlines(), 1):
        match = _FENCE_RE.match(line.lstrip())
        if current is None:
            if match:
                marker = str(match.group(1))
                current = {
                    "marker": marker[0],
                    "length": len(marker),
                    "lang": str(match.group(2)).strip().lower(),
                    "start": line_no,
                    "lines": [],
                }
            continue
        marker = str(match.group(1)) if match else ""
        if match and marker[0] == current["marker"] and len(marker) >= current["length"]:
            if current["lang"] == "mermaid":
                blocks.append((current["start"], "\n".join(current["lines"])))
            current = None
        else:
            current["lines"].append(line)
    return blocks, current is not None


def _without_fences(content: str) -> str:
    text = re.sub(r"```.*?```", "", content, flags=re.DOTALL)
    return re.sub(r"~~~.*?~~~", "", text, flags=re.DOTALL)


def _label_tokens(label: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", " ", label, flags=re.IGNORECASE)
    text = re.sub(r"[`\"']", "", text)
    parts = re.split(r"[\s/|:.()\[\]{}]+", text)
    tokens: list[str] = []
    for part in parts:
        if len(part) >= 2:
            tokens.append(part)
        for token in re.split(r"_+", part):
            if len(token) >= 2 and token not in tokens:
                tokens.append(token)
    return tokens


def _label_resolves(label: str, valid: set[str]) -> bool:
    tokens = _label_tokens(label)
    return bool(tokens) and any(token.lower() in valid for token in tokens)


def symbol_names(db_path: Path) -> set[str]:
    """Read indexed symbol names; missing tables yield an empty set."""
    if not db_path.is_file():
        return set()
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if "symbols" not in tables:
            return set()
        return {
            str(row[0]).lower()
            for row in conn.execute("SELECT name FROM symbols WHERE name IS NOT NULL")
        }
    finally:
        conn.close()


def check_page(
    *,
    rel_path: str,
    content: str,
    source_path: Path,
    valid_labels: set[str],
    link_style: str,
    start_line: int = 1,
) -> list[dict]:
    """Check one generated Markdown page; return finding dicts."""
    findings: list[dict] = []
    for source in extract_sources(content):
        candidate = (source_path / source).resolve()
        if source_path and not candidate.is_file():
            findings.append(
                {
                    "file": rel_path,
                    "line": start_line,
                    "kind": "missing_source",
                    "detail": source,
                }
            )

    blocks, unclosed = extract_mermaid_blocks(content)
    if unclosed:
        findings.append(
            {"file": rel_path, "line": start_line, "kind": "unbalanced_fence", "detail": ""}
        )
    for block_line, block in blocks:
        lines = block.splitlines()
        diagram_type = next((line.strip().lower() for line in lines if line.strip()), "")
        if diagram_type.startswith("classdiagram"):
            for match in _CLASS_RE.finditer(block):
                cls = match.group(1)
                if not _label_resolves(cls, valid_labels):
                    findings.append(
                        {
                            "file": rel_path,
                            "line": block_line + block[: match.start()].count("\n"),
                            "kind": "unknown_class",
                            "detail": cls,
                        }
                    )
        elif diagram_type.startswith(("flowchart", "graph")):
            for offset, line in enumerate(lines):
                for match in _BRACKET_RE.finditer(line):
                    label = match.group(1).strip().strip("\"'")
                    if label and not _label_resolves(label, valid_labels):
                        findings.append(
                            {
                                "file": rel_path,
                                "line": block_line + offset,
                                "kind": "unknown_node",
                                "detail": label,
                            }
                        )

    if link_style != "wikilink":
        for match in _WIKILINK_RE.finditer(_without_fences(content)):
            findings.append(
                {
                    "file": rel_path,
                    "line": start_line + content[: match.start()].count("\n"),
                    "kind": "wikilink_residue",
                    "detail": match.group(1),
                }
            )
    return findings


def scan_state(state_path: Path) -> dict:
    """Verify one code_wiki export; return findings and informational notes."""
    findings: list[dict] = []
    notes: list[str] = []
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"findings": [{"kind": "state_unreadable", "detail": str(exc)}], "notes": notes}
    wiki_dir = state_path.parent
    source_db = _resolve_path(state.get("source_db"))
    source_path = _resolve_path(state.get("source_path"))
    names = symbol_names(source_db)
    if not source_db.is_file():
        findings.append(
            {
                "file": wiki_dir.name,
                "line": 1,
                "kind": "source_db_missing",
                "detail": str(source_db),
            }
        )
    modules = [str(name) for name in state.get("modules_documented") or []]
    valid = {name.lower() for name in names}
    valid.update(name.lower() for name in modules)
    if source_path.is_dir():
        valid.update(folder.name.lower() for folder in source_path.iterdir() if folder.is_dir())
    link_style = str(state.get("link_style") or "markdown")

    for page in sorted(wiki_dir.rglob("*.md")):
        rel_path = page.relative_to(wiki_dir).as_posix()
        try:
            content = page.read_text(encoding="utf-8")
        except OSError as exc:
            findings.append(
                {"file": rel_path, "line": 1, "kind": "page_unreadable", "detail": str(exc)}
            )
            continue
        findings.extend(
            check_page(
                rel_path=rel_path,
                content=content,
                source_path=source_path,
                valid_labels=valid,
                link_style=link_style,
            )
        )
    notes.append(f"checked {wiki_dir} ({len(valid)} known labels)")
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
    """Render findings and notes in plain text or Markdown."""
    findings = report.get("findings") or []
    notes = report.get("notes") or []
    lines = ["## Code wiki verification" if style == "markdown" else "[Code wiki verification]"]
    lines.append(f"findings: {len(findings)}")
    for item in findings:
        if isinstance(item, dict):
            location = f"{item.get('file', '?')}:{item.get('line', '?')}"
            lines.append(f"- {item.get('kind', 'finding')} {location} {item.get('detail', '')}")
        else:
            lines.append(f"- {item}")
    if notes:
        lines.append("")
        lines.extend(f"- note: {note}" for note in notes)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify code_wiki exports as an advisory gate")
    parser.add_argument("target", nargs="?", type=Path, default=Path("."))
    parser.add_argument("--strict", action="store_true", help="exit 1 when findings exist")
    parser.add_argument(
        "--format", choices=("text", "markdown"), default="markdown", help="report style"
    )
    args = parser.parse_args(argv)

    report = scan_wiki(args.target)
    print(format_report(report, args.format))
    if args.strict and report["findings"]:
        print(
            f"code_wiki verify: {len(report['findings'])} finding(s)",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
