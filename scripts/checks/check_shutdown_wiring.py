#!/usr/bin/env python3
"""CI gate: shutdown-owned subsystems must stay wired into the exit path.

1.1 of the code-quality audit found two exported teardown functions
(``stop_sweeper`` / ``stop_bridge``) that were referenced by re-exports and
tests but never called from the production shutdown path. `knip` only checks
whether a symbol is imported, so those "unwired exports" passed every gate.

This script closes that blind spot by AST-inspecting
``server/__main__.py::_do_graceful_cleanup`` and asserting that every required
teardown seam is actually called on the shutdown path (not merely imported or
re-exported). Adding a new shutdown seam without wiring it into the cleanup
function fails the gate.

Usage::

    python scripts/checks/check_shutdown_wiring.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLEANUP_MODULE = REPO_ROOT / "server" / "__main__.py"
CLEANUP_FUNCTION = "_do_graceful_cleanup"

# Mapping: called symbol -> module that exports it (for actionable diagnostics).
# Keep this in sync when a new shutdown-owned subsystem is added.
REQUIRED_SEAMS: dict[str, str] = {
    "_cancel_inflight_turns": "server.__main__",
    "kill_all": "agent.tools.terminal.bg_registry",
    "stop_bridge": "agent.tools.subagent.events",
    "shutdown_sweeper_blocking": "agent.tools.subagent.registry",
}


def _called_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Collect simple and attribute call names inside ``func`` (excluding nested defs)."""
    names: set[str] = set()

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                continue
            if isinstance(child, ast.Call):
                target = child.func
                if isinstance(target, ast.Name):
                    names.add(target.id)
                elif isinstance(target, ast.Attribute):
                    names.add(target.attr)
            visit(child)

    visit(func)
    return names


def find_unwired_seams(
    source: str,
    required: dict[str, str] = REQUIRED_SEAMS,
) -> list[str]:
    """Return required seam names not called inside ``CLEANUP_FUNCTION``."""
    tree = ast.parse(source)
    cleanup = next(
        (
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == CLEANUP_FUNCTION
        ),
        None,
    )
    if cleanup is None:
        return [f"{CLEANUP_FUNCTION}() missing from shutdown module"]

    called = _called_names(cleanup)
    return [
        f"{name} (expected from {module})"
        for name, module in required.items()
        if name not in called
    ]


def main() -> int:
    source = CLEANUP_MODULE.read_text(encoding="utf-8")
    unwired = find_unwired_seams(source)
    if unwired:
        print(
            "Shutdown wiring check FAILED — required teardown seam(s) are not "
            f"called in {CLEANUP_MODULE.relative_to(REPO_ROOT)}::{CLEANUP_FUNCTION}:",
            file=sys.stderr,
        )
        for item in unwired:
            print(f"  - {item}", file=sys.stderr)
        print(
            "Wire the seam into _do_graceful_cleanup (fail-open) and add it to "
            "REQUIRED_SEAMS in this script.",
            file=sys.stderr,
        )
        return 1
    print(f"Shutdown wiring check: OK ({len(REQUIRED_SEAMS)} seam(s) wired)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
