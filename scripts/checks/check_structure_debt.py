#!/usr/bin/env python3
"""Structure-debt ratchet for giant functions and bare session-state globals.

Two structural failure modes slipped past CI while the code-quality and
design-pattern audits were being fixed:

* giant functions (>= 120 lines) grew unchecked because only file-level line
  counts had a gate;
* bare module-level ``{session_id: state}`` dictionaries bypassed the
  ``runtime.session.scope.SessionScope`` abstraction (D9) with no gate to stop
  new ones from appearing.

Both are detected in one whole-tree AST pass and pinned against one baseline
(``structure_debt_baseline.json``). The baseline is a one-way allow list:
entries may disappear as debt is paid down, but no entry may grow or appear.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

try:
    from .ratchet_common import diff_summary, load_any_baseline  # package import (tests)
except ImportError:  # direct script execution: python scripts/checks/check_structure_debt.py
    from ratchet_common import diff_summary, load_any_baseline

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "structure_debt_baseline.json"

# Same product trees covered by basedpyright / import-linter; tests, skills,
# vendored code, eval fixtures and the frontend are outside this gate.
PRODUCT_TREES = (
    "agent",
    "server",
    "runtime",
    "config",
    "pub",
    "context_engine",
    "models",
    "workspace",
    "fleet",
    "channels",
    "bus",
    "superagent",
    "plugins",
)
FUNCTION_LINE_THRESHOLD = 120

MUTABLE_CONSTRUCTORS = frozenset(
    {
        "dict",
        "list",
        "set",
        "defaultdict",
        "OrderedDict",
        "WeakKeyDictionary",
        "WeakValueDictionary",
    }
)
MUTATOR_METHODS = frozenset(
    {
        "setdefault",
        "pop",
        "popitem",
        "update",
        "clear",
        "add",
        "discard",
        "remove",
        "append",
        "extend",
        "insert",
        "sort",
        "reverse",
    }
)


def is_empty_mutable_container(node: ast.expr) -> bool:
    """Return True when ``node`` is a fresh empty mutable container."""
    if isinstance(node, ast.Dict):
        return not node.keys
    if isinstance(node, (ast.List, ast.Set)):
        return not node.elts
    if isinstance(node, ast.Call) and not node.args and not node.keywords:
        if isinstance(node.func, ast.Name):
            return node.func.id in MUTABLE_CONSTRUCTORS
        if isinstance(node.func, ast.Attribute):
            return node.func.attr in MUTABLE_CONSTRUCTORS
    return False


def function_keys(tree: ast.Module) -> dict[str, int]:
    """Map stable ``qualname`` keys to line counts for every function in ``tree``.

    Duplicate qualnames (conditional definitions) get a deterministic ``#n``
    suffix so the key never depends on line numbers.
    """
    found: list[tuple[str, int]] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = f"{prefix}{child.name}"
                found.append((qualname, (child.end_lineno or child.lineno) - child.lineno + 1))
                walk(child, f"{qualname}.")

    walk(tree, "")
    counts: dict[str, int] = {}
    result: dict[str, int] = {}
    for qualname, lines in found:
        counts[qualname] = counts.get(qualname, 0) + 1
        key = qualname if counts[qualname] == 1 else f"{qualname}#{counts[qualname]}"
        result[key] = lines
    return result


def bare_session_holders(tree: ast.Module) -> set[str]:
    """Return module-level mutable dicts/lists/sets mutated by subscript/method.

    ``SessionScope`` instances are never matched because their value is a
    ``SessionScope(...)`` call, not a bare container literal or constructor.
    """
    candidates: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and is_empty_mutable_container(stmt.value):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    candidates.add(target.id)
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.value is not None
            and is_empty_mutable_container(stmt.value)
        ):
            candidates.add(stmt.target.id)
    if not candidates:
        return set()

    mutated: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if isinstance(node.value, ast.Name) and node.value.id in candidates:
                mutated.add(node.value.id)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            receiver = node.func.value
            if (
                isinstance(receiver, ast.Name)
                and receiver.id in candidates
                and node.func.attr in MUTATOR_METHODS
            ):
                mutated.add(receiver.id)
    return mutated


def scan_product_trees() -> dict:
    """Scan all product Python files and return the current structure snapshot."""
    functions: dict[str, int] = {}
    holders: list[str] = []
    for tree_name in PRODUCT_TREES:
        root = REPO_ROOT / tree_name
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts or path.name.endswith(".test.py"):
                continue
            relpath = path.relative_to(REPO_ROOT).as_posix()
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=relpath)
            except (OSError, SyntaxError):
                continue
            for qualname, lines in function_keys(tree).items():
                if lines >= FUNCTION_LINE_THRESHOLD:
                    functions[f"{relpath}::{qualname}"] = lines
            for name in bare_session_holders(tree):
                holders.append(f"{relpath}::{name}")
    return {
        "schema": 1,
        "function_threshold": FUNCTION_LINE_THRESHOLD,
        "functions": dict(sorted(functions.items())),
        "session_state_holders": sorted(holders),
    }


def check(current: dict, baseline: dict) -> list[str]:
    """Return violations of the one-way structure-debt baseline."""
    failures: list[str] = []
    base_functions: dict[str, int] = baseline.get("functions") or {}
    threshold = int(baseline.get("function_threshold", FUNCTION_LINE_THRESHOLD))
    for key, lines in current["functions"].items():
        if key in base_functions:
            if lines > base_functions[key]:
                failures.append(f"function grew: {key} {base_functions[key]} -> {lines} lines")
        elif lines >= threshold:
            failures.append(f"new giant function: {key} {lines} lines (threshold {threshold})")
    base_holders = set(baseline.get("session_state_holders") or [])
    for key in sorted(set(current["session_state_holders"]) - base_holders):
        failures.append(f"new bare module-level session-state holder: {key} (use SessionScope)")
    return failures


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; ``--update`` deliberately rewrites the reviewed baseline."""
    parser = argparse.ArgumentParser(description="Check structure-debt ratchet")
    parser.add_argument("--update", action="store_true", help="rewrite the checked-in baseline")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    args = parser.parse_args(argv)
    current = scan_product_trees()
    if args.update:
        previous = load_any_baseline(args.baseline)
        args.baseline.write_text(
            json.dumps(current, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(
            "structure debt ratchet: baseline updated "
            f"({len(current['functions'])} giant functions, "
            f"{len(current['session_state_holders'])} session-state holders): "
            f"{diff_summary(previous, current)}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional change; --update is not a CI bypass."
        )
        return 0
    if not args.baseline.is_file():
        print(
            f"structure debt ratchet FAILED — baseline missing at {args.baseline}; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1
    try:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"structure debt ratchet FAILED — malformed baseline: {exc}", file=sys.stderr)
        return 1
    failures = check(current, baseline)
    if failures:
        print("structure debt ratchet FAILED — debt may only decrease:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        print(
            "Split the giant function or move the state into SessionScope; "
            "do not update the baseline unless the increase is intentional: "
            "python scripts/checks/check_structure_debt.py --update",
            file=sys.stderr,
        )
        return 1
    print(
        f"structure debt ratchet: OK ({len(current['functions'])} giant functions, "
        f"{len(current['session_state_holders'])} session-state holders)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
