"""Advisory Mermaid syntax gate — parse diagrams without a browser.

Scans Markdown files for ````mermaid / ```mermaid fences and validates each
block with mermaid.parse() through the companion Node script. This is a syntax
check, not a render check: it catches malformed diagrams without Chromium or
puppeteer. By default it is advisory; --strict exits 1 on any parse error.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLIENT_ROOT = REPO_ROOT / "client"
NODE_HELPER = CLIENT_ROOT / "scripts" / "check-mermaid.mjs"
DEFAULT_SCAN = ("wiki", "skills", "AGENTS.md")
SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        "dist",
        "graphify-out",
        "results",
        "templates",
    }
)

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})mermaid\b")


def extract_blocks(paths: list[Path]) -> list[dict]:
    """Extract mermaid blocks as {file, line, text} from Markdown files."""
    blocks: list[dict] = []
    for path in paths:
        resolved = path.resolve()
        try:
            rel = str(resolved.relative_to(REPO_ROOT))
        except ValueError:
            rel = str(path)
        try:
            lines = resolved.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        index = 0
        while index < len(lines):
            match = _FENCE.match(lines[index])
            if not match:
                index += 1
                continue
            fence = match.group(1)[0]
            start = index + 2  # 1-based line number of the first body line
            body: list[str] = []
            index += 1
            while index < len(lines):
                if lines[index].strip().startswith(fence):
                    break
                body.append(lines[index])
                index += 1
            blocks.append({"file": rel, "line": start, "text": "\n".join(body)})
            index += 1
    return blocks


def discover_paths(targets: list[str]) -> list[Path]:
    """Resolve scan targets into Markdown files, skipping vendor/runtime dirs."""
    found: set[Path] = set()
    for target in targets:
        base = (REPO_ROOT / target).resolve()
        if base.is_file() and base.suffix == ".md":
            found.add(base)
        elif base.is_dir():
            for path in base.rglob("*.md"):
                if SKIP_DIRS.intersection(path.relative_to(base).parts):
                    continue
                found.add(path)
    return sorted(found)


def parse_blocks(blocks: list[dict]) -> dict:
    """Call the Node helper with the blocks and return its JSON payload."""
    if not blocks:
        return {"results": []}
    try:
        completed = subprocess.run(
            ["node", str(NODE_HELPER)],
            cwd=str(CLIENT_ROOT),
            input=json.dumps({"blocks": blocks}),
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": f"mermaid parser unavailable: {exc}"}
    if completed.returncode != 0:
        return {"error": f"mermaid parser exit {completed.returncode}: {completed.stderr[:200]}"}
    try:
        return json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        return {"error": f"mermaid parser bad output: {exc}"}


def format_report(payload: dict, style: str, scanned: int) -> str:
    """Render a text or markdown report from the parser payload."""
    if "error" in payload:
        return (
            f"## Mermaid syntax\n- parser-error: {payload['error']}"
            if style == "markdown"
            else f"Mermaid syntax: parser error: {payload['error']}"
        )
    results = payload.get("results") or []
    errors = [item for item in results if not item.get("ok")]
    if style == "markdown":
        lines = [f"## Mermaid syntax — {scanned} block(s), {len(errors)} error(s)"]
        for item in errors:
            lines.append(f"- {item['file']}:{item['line']} — {item.get('error', 'parse error')}")
        if not errors:
            lines.append("- none")
        return "\n".join(lines)
    lines = [f"Mermaid syntax: {scanned} block(s), {len(errors)} error(s)"]
    lines.extend(
        f"  {item['file']}:{item['line']} {item.get('error', 'parse error')}" for item in errors
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Advisory Mermaid syntax gate")
    parser.add_argument("--strict", action="store_true", help="exit 1 on parse errors")
    parser.add_argument("--format", choices=("text", "markdown"), default="markdown")
    parser.add_argument(
        "targets",
        nargs="*",
        default=list(DEFAULT_SCAN),
        help="files or directories to scan (default: wiki, skills, AGENTS.md)",
    )
    args = parser.parse_args(argv)

    paths = discover_paths(args.targets)
    blocks = extract_blocks(paths)
    payload = parse_blocks(blocks)
    print(format_report(payload, args.format, len(blocks)))
    if args.strict and "error" not in payload:
        if any(not item.get("ok") for item in payload.get("results") or []):
            print("mermaid syntax: parse error(s) found", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
