#!/usr/bin/env python3
"""Block non-English letters in comments and docstrings (all file types).

Detects any Unicode LETTER outside ASCII (Chinese, Japanese, Korean, Cyrillic,
Arabic, accented Latin letters, ...). Typographic symbols (→, —, ✓, ★, …) are
not letters and pass through.

Formats covered

- Python: ``#`` comments and docstring-like strings (a bare triple-quoted
  string expression statement). Triple-quoted strings ASSIGNED to a name are
  data (prompts, keyword lists, fixtures) and stay out of scope — the same rule
  as string literals in general.
- Frontend (.ts/.tsx/.js/.jsx/.mjs/.cjs/.vue/.css/.scss/.rs): ``//`` and
  ``/* ... */`` comments, plus ``<!-- ... -->`` for Vue/HTML templates. A
  small quote-aware scanner keeps URLs and other literals from being read as
  comments.
- Config (.yml/.yaml/.toml/.sh/.bash/.zsh/.cfg/.ini/.env): a ``#`` that starts
  a line or follows whitespace, outside quotes.

A comment may carry non-English text deliberately (e.g. it quotes a CJK keyword
or a Japanese character set); append ``noqa: non-en-comment`` to that comment
(or anywhere inside that docstring) to exempt it.

Usage

    python scripts/checks/check_no_chinese_comments.py          # staged files
    python scripts/checks/check_no_chinese_comments.py --all    # tracked tree
"""

from __future__ import annotations

import argparse
import ast
import io
import subprocess
import sys
import tokenize
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

EXEMPTION_MARKER = "noqa: non-en-comment"

PYTHON_EXTS = {".py"}
WEB_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".css", ".scss", ".rs"}
HASH_EXTS = {".yml", ".yaml", ".toml", ".sh", ".bash", ".zsh", ".cfg", ".ini"}

#: Directories that never contain first-party comments worth policing.
SKIP_DIRS = {
    "vendor",
    "vendored_third_party",
    "__pycache__",
    "node_modules",
    ".nuxt",
    "dist",
    ".venv",
    ".git",
    "target",
}


class Violation(NamedTuple):
    """One offending comment/docstring."""

    path: Path
    line: int
    text: str


def has_non_english_letters(text: str) -> bool:
    """Return True when *text* contains a Unicode letter outside ASCII."""
    for char in text:
        if ord(char) < 128:
            continue
        if unicodedata.category(char).startswith("L"):
            return True
    return False


def _is_exempt(text: str) -> bool:
    return EXEMPTION_MARKER in text


def _iter_python_comments(source: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line, text)`` for Python comments and docstring-like strings."""
    docstring_lines: set[int] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            # A bare string expression is documentation (module/class/function
            # docstrings and stray notes); an assignment is data, not a comment.
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                if isinstance(node.value.value, str):
                    start = getattr(node, "lineno", 0)
                    end = getattr(node, "end_lineno", start) or start
                    docstring_lines.update(range(start, end + 1))

    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for token in tokens:
            if token.type == tokenize.COMMENT:
                yield token.start[0], token.string
            elif token.type == tokenize.STRING and token.start[0] in docstring_lines:
                yield token.start[0], token.string
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return


def _iter_web_comments(source: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line, text)`` for JS/TS/Vue/CSS comments via a quote-aware scan."""
    index = 0
    length = len(source)
    line = 1
    while index < length:
        char = source[index]
        if char == "\n":
            line += 1
            index += 1
            continue
        if char in "'\"`":
            quote = char
            index += 1
            while index < length:
                current = source[index]
                if current == "\\":
                    index += 2
                    continue
                if current == "\n":
                    line += 1
                if current == quote:
                    index += 1
                    break
                index += 1
            continue
        if source.startswith("//", index):
            end = source.find("\n", index)
            end = length if end == -1 else end
            yield line, source[index:end]
            index = end
            continue
        if source.startswith("/*", index):
            close = source.find("*/", index + 2)
            end = length if close == -1 else close + 2
            chunk = source[index:end]
            yield line, chunk
            line += chunk.count("\n")
            index = end
            continue
        if source.startswith("<!--", index):
            close = source.find("-->", index + 4)
            end = length if close == -1 else close + 3
            chunk = source[index:end]
            yield line, chunk
            line += chunk.count("\n")
            index = end
            continue
        index += 1


def _hash_comment(line: str) -> str | None:
    """Return the ``#`` comment part of a YAML/TOML/shell line, if any.

    A ``#`` only starts a comment at the line start or after whitespace and
    outside quotes; ``${#var}`` / ``foo#bar`` / ``"a # b"`` stay non-comments.
    """
    quote: str | None = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            return line[index:]
        index += 1
    return None


def _is_config_file(path: Path) -> bool:
    return path.suffix in HASH_EXTS or path.name == ".env" or path.name.startswith(".env.")


def _offences(text: str, start_line: int) -> Iterator[tuple[int, str]]:
    """Yield ``(line, snippet)`` for every offending line in a comment block."""
    for offset, line in enumerate(text.splitlines()):
        if has_non_english_letters(line):
            yield start_line + offset, line.strip()


def scan_file(path: Path) -> list[Violation]:
    """Return the non-English comments/docstrings in *path*."""
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    if path.suffix in PYTHON_EXTS:
        parts = _iter_python_comments(source)
    elif path.suffix in WEB_EXTS:
        parts = _iter_web_comments(source)
    elif _is_config_file(path):
        lines = source.splitlines()
        parts = (
            (line_no, comment)
            for line_no, line in enumerate(lines, 1)
            if (comment := _hash_comment(line)) is not None
        )
    else:
        return []
    violations: list[Violation] = []
    for line, text in parts:
        if _is_exempt(text):
            continue
        for offence_line, snippet in _offences(text, line):
            violations.append(Violation(path, offence_line, snippet))
    return violations


def _candidate_files(staged: bool) -> list[Path]:
    if staged:
        command = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM", "-z"]
    else:
        command = ["git", "ls-files", "-z"]
    try:
        result = subprocess.run(command, capture_output=True, check=False)
    except OSError:
        return []
    paths = [Path(raw) for raw in result.stdout.decode("utf-8", "replace").split("\0") if raw]
    candidates: list[Path] = []
    for path in paths:
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix in PYTHON_EXTS | WEB_EXTS or _is_config_file(path):
            candidates.append(path)
    return candidates


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--all",
        action="store_true",
        help="scan every tracked file instead of the staged set",
    )
    args = parser.parse_args(argv)

    violations: list[Violation] = []
    for path in _candidate_files(staged=not args.all):
        violations.extend(scan_file(path))

    if not violations:
        return 0
    print("ERROR: non-English letters found in comments/docstrings:", file=sys.stderr)
    for violation in violations:
        print(f"  {violation.path}:{violation.line}: {violation.text[:100]}", file=sys.stderr)
    print(file=sys.stderr)
    print("Comments must be in English.", file=sys.stderr)
    print(
        "If a non-English excerpt is genuinely required, append "
        f"`{EXEMPTION_MARKER}` to that comment (or inside that docstring).",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
