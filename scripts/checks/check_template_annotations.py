#!/usr/bin/env python3
"""CI gate: embedded Python templates must carry complete type annotations.

1.2 of the code-quality audit found that basedpyright cannot see Python source
embedded in string constants (``_LAUNCHER_TEMPLATE`` in ``sandbox_win.py`` and
``_STUB_TEMPLATE`` in ``stub_generator.py``): string templates are not Python
AST, so their ``def`` statements silently escaped type checking (B6 / B8).

This script closes that blind spot. It extracts module-level ``*_TEMPLATE``
string constants from the designated source files, substitutes placeholder
tokens with valid Python literals, parses the resulting source with ``ast``,
and asserts every function has annotations on all parameters (except self/cls)
and on its return type.

Usage::

    python scripts/checks/check_template_annotations.py
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

TEMPLATE_FILES: tuple[str, ...] = (
    "agent/tools/pub_base/sandbox_win.py",
    "agent/tools/ptc/stub_generator.py",
)

# Placeholder tokens that appear inside the templates. Replace with syntactically
# valid Python fragments so ast.parse can validate the surrounding definitions.
_PLACEHOLDERS: tuple[tuple[str, str], ...] = (
    ("__PAYLOAD_JSON__", "{}"),
    ("__RPC_HOST__", "127.0.0.1"),
    ("__RPC_PORT__", "1"),
    ("__RPC_TOKEN_ENV__", "SHERRY_PTC_RPC_TOKEN"),
    ("__WRAPPERS__", "# tool wrappers"),
)


def _render_template(body: str) -> str:
    rendered = body
    for token, replacement in _PLACEHOLDERS:
        rendered = rendered.replace(token, replacement)
    # Any remaining __UPPERCASE__ placeholder becomes a harmless identifier.
    return re.sub(r"__[A-Z][A-Z0-9_]*__", "0", rendered)


def _iter_templates(source_path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    templates: list[tuple[str, str]] = []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id.endswith("_TEMPLATE"):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    templates.append((target.id, node.value.value))
    return templates


def unannotated_defs(body: str) -> tuple[list[str], str | None]:
    """Return (function names missing annotations, parse error message)."""
    try:
        template_tree = ast.parse(_render_template(body))
    except SyntaxError as exc:
        return [], f"template does not parse: {exc}"

    missing: list[str] = []
    for node in ast.walk(template_tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        bad_params = [
            arg.arg for arg in args if arg.annotation is None and arg.arg not in ("self", "cls")
        ]
        if node.args.vararg and node.args.vararg.annotation is None:
            bad_params.append(f"*{node.args.vararg.arg}")
        if node.args.kwarg and node.args.kwarg.annotation is None:
            bad_params.append(f"**{node.args.kwarg.arg}")
        if bad_params or node.returns is None:
            detail = ", ".join(
                ([f"param(s): {', '.join(bad_params)}"] if bad_params else [])
                + (["missing return annotation"] if node.returns is None else [])
            )
            missing.append(f"{node.name} ({detail})")
    return missing, None


def find_violations(root: Path = REPO_ROOT) -> list[str]:
    violations: list[str] = []
    for rel in TEMPLATE_FILES:
        path = root / rel
        for name, body in _iter_templates(path):
            missing, parse_error = unannotated_defs(body)
            if parse_error:
                violations.append(f"{rel}::{name}: {parse_error}")
            for item in missing:
                violations.append(f"{rel}::{name}: def {item}")
    return violations


def main() -> int:
    violations = find_violations()
    if violations:
        print(
            "Template annotation check FAILED — embedded Python defs must be "
            "fully annotated (basedpyright cannot see string templates):",
            file=sys.stderr,
        )
        for line in violations:
            print(f"  - {line}", file=sys.stderr)
        return 1
    print(f"Template annotation check: OK ({len(TEMPLATE_FILES)} source file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
