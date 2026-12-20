"""Warn-only audit: direct writes to persistent-looking paths.

The 2026-12-07 engineering plan (stage 10) requires every PERSISTENT write
(config / state / index / memory JSON or SQLite) to go through an atomic
writer, while logs, caches and temp files may keep direct writes. A blanket
ban cannot tell the two apart statically, so this check is ADVISORY: it names
candidate sites in the changed files and always exits 0.

Usage::

    python scripts/checks/check_atomic_writes.py <file.py> ...   # pre-push
    python scripts/checks/check_atomic_writes.py --all [roots...] # manual audit

Signals a site when BOTH hold:

* the call is a direct write (``open(path, "w"|"x")``, ``Path.write_text``);
* the target expression looks persistent (``.json``/``.db``/``.state``/
  ``registry``/``state``/``config``/``index``/``memory``/``settings``).

Sites whose path names a temp/dir/log/cache location are skipped. The module
does not need to import an atomic helper for the warning to fire — a helper in
scope but unused on THIS call is exactly the miss to surface.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

_PERSISTENT_HINT = re.compile(
    r"(\.json|\.db|\.state|\.jsonl|registry|state|config|index|memory|settings|metadata)",
    re.IGNORECASE,
)
_TEMPORARY_HINT = re.compile(
    r"(temp|tmp|mkstemp|namedtemporary|temporarydirectory|/tmp|log|cache/)", re.IGNORECASE
)
_WRITE_MODES = ("w", "x")


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _segment(source_lines: list[str], node: ast.AST) -> str:
    start = max(0, (getattr(node, "lineno", 1) or 1) - 1)
    end = getattr(node, "end_lineno", start + 1) or (start + 1)
    return " ".join(line.strip() for line in source_lines[start:end])


def _findings(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []
    lines = text.splitlines()
    findings: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call = _call_name(node)
        target: ast.AST | None = None
        if call == "open" and node.args:
            mode_node = node.args[1] if len(node.args) > 1 else None
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode_node = keyword.value
            if not isinstance(mode_node, ast.Constant) or not isinstance(mode_node.value, str):
                continue
            if not mode_node.value.startswith(_WRITE_MODES):
                continue
            target = node.args[0]
        elif call == "write_text" and isinstance(node.func, ast.Attribute):
            target = node.func.value
        if target is None:
            continue
        rendered = _segment(lines, target)
        if not _PERSISTENT_HINT.search(rendered) or _TEMPORARY_HINT.search(rendered):
            continue
        findings.append(f"{path}:{getattr(node, 'lineno', '?')}: {rendered[:120]}")
    return findings


def _changed_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [Path(name) for name in out.split("\0") if name.endswith(".py")]


def main(argv: list[str]) -> int:
    if "--all" in argv:
        roots = [Path(arg) for arg in argv if arg != "--all"] or [Path("agent"), Path("server")]
        files = [path for root in roots for path in root.rglob("*.py")]
    else:
        files = [Path(arg) for arg in argv] if argv else _changed_files()

    findings: list[str] = []
    for path in files:
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        findings.extend(_findings(path))

    for line in findings:
        print(f"WARN atomic-write audit: {line}", file=sys.stderr)
    print(
        f"atomic-write audit: {len(findings)} candidate(s) in {len(files)} file(s); "
        "persistent targets must use atomic_replace/atomic_write, "
        "logs/caches/temp files may stay direct.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
