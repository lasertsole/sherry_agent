"""Ratchet gate: the number of assertions in the test suite may only go up.

Unlike the FSM/recovery gates, this gate needs no self-reported shards: it
walks ``tests/**/test_*.py`` with the AST and decides for every ``def test_*``
whether the function actually asserts anything. A test counts as asserting
when it contains any of:

* an ``assert`` statement;
* a ``with pytest.raises/warns/deprecated_call(...)`` context manager;
* a call whose name starts with ``assert`` (e.g. ``assert_equal``);
* a ``pytest.fail(...)`` call;
* a call to a helper declared in ``assertion_helpers.json``.

The checked-in baseline stores, per module, how many tests and how many
asserting tests were seen. It may only improve: per-module counts cannot drop,
the allowlist of known assertion-free tests cannot grow, and every allowlist
entry must still point at an existing, still assertion-free test. A new test
without an assertion is rejected unless it is deliberately added to the
allowlist through ``--update``.
"""

from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "checks" / "assertion_coverage_baseline.json"
DEFAULT_TESTS_ROOT = REPO_ROOT / "tests"
DEFAULT_HELPERS = REPO_ROOT / "scripts" / "checks" / "assertion_helpers.json"
SCHEMA = 1

# Context managers that turn a test into an assertion-based test even without
# an explicit ``assert`` statement.
RAISES_CONTEXTS = frozenset({"raises", "warns", "deprecated_call"})
# Bare failure call (``pytest.fail`` or an imported ``fail``).
FAIL_CALLS = frozenset({"fail"})
DEFAULT_ALLOWLIST_REASON = "pre-existing test without a detectable assertion"


def _dotted_name(node: ast.AST) -> str:
    """Return the dotted source name of an expression, or an empty string.

    Handles plain names (``scaled``) and attribute chains
    (``matrix_recorder.assert_covered``). Anything more exotic yields "".
    """
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _call_name(node: ast.Call) -> str:
    """Return the dotted name of a call's callee."""
    return _dotted_name(node.func)


def _last_segment(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _load_helpers(path: Path) -> list[str]:
    """Read helper names from the JSON config; a missing file means no helpers."""
    path = Path(path)
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    helpers = payload.get("helpers") if isinstance(payload, dict) else payload
    if not isinstance(helpers, list):
        raise ValueError("assertion helpers config must be a list of names")
    return [str(name) for name in helpers]


def _is_helper_call(name: str, helpers: list[str]) -> bool:
    """Match a call name against the configured helper names.

    A bare helper name matches the call's last segment; a dotted helper name
    matches a dotted call name exactly or as a trailing segment.
    """
    for helper in helpers:
        if "." in helper:
            if name == helper or name.endswith("." + helper):
                return True
        elif _last_segment(name) == helper:
            return True
    return False


def function_has_assertion(
    func: ast.FunctionDef | ast.AsyncFunctionDef, helpers: list[str]
) -> bool:
    """Return True when a test function contains a detectable assertion.

    @param func The ``test_*`` function node to inspect.
    @param helper_names Extra call names that count as assertions.
    @returns Whether the function asserts anything.
    """
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.With) or isinstance(node, ast.AsyncWith):
            for item in node.items:
                context = item.context_expr
                if (
                    isinstance(context, ast.Call)
                    and _last_segment(_call_name(context)) in RAISES_CONTEXTS
                ):
                    return True
        if isinstance(node, ast.Call):
            name = _call_name(node)
            last = _last_segment(name)
            if last.startswith("assert") or last in FAIL_CALLS:
                return True
            if _is_helper_call(name, helpers):
                return True
    return False


def _node_id(relpath: str, name: str) -> str:
    """Build the pytest-style node id for a test function."""
    return f"{relpath}::{name}"


def measure(tests_root: Path, helpers: list[str] | None = None) -> dict:
    """Inspect every test module and return a structured measurement.

    @param tests_root Root directory that is searched recursively for ``test_*.py``.
    @param helper_names Call names that count as assertions; loaded from config when None.
    @returns ``{"modules": {path: {"tests": n, "asserting": n}},
        "no_assert": [nodeid, ...], "all_tests": [nodeid, ...]}``.
    """
    tests_root = Path(tests_root)
    helpers = list(helpers) if helpers is not None else _load_helpers(DEFAULT_HELPERS)
    modules: dict[str, dict[str, int]] = {}
    no_assert: list[str] = []
    all_tests: list[str] = []
    for path in sorted(tests_root.rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        relpath = path.relative_to(tests_root.parent).as_posix()
        tests = 0
        asserting = 0
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            tests += 1
            nodeid = _node_id(relpath, node.name)
            all_tests.append(nodeid)
            if function_has_assertion(node, helpers):
                asserting += 1
            else:
                no_assert.append(nodeid)
        if tests:
            modules[relpath] = {"tests": tests, "asserting": asserting}
    return {
        "modules": dict(sorted(modules.items())),
        "no_assert": sorted(no_assert),
        "all_tests": sorted(all_tests),
    }


def build_baseline(measurement: dict, previous: dict | None = None) -> dict:
    """Turn a measurement into a checked-in baseline envelope.

    Reasons from a previous baseline are preserved for node ids that remain,
    so a deliberate ``--update`` does not silently rewrite authored reasons.
    @param measurement Output of :func:`measure`.
    @param previous Existing baseline, used only to carry reasons forward.
    @returns A schema-1 baseline dict.
    """
    previous_allowlist = (previous or {}).get("allowlist") or {}
    allowlist = {
        nodeid: str(previous_allowlist.get(nodeid) or DEFAULT_ALLOWLIST_REASON)
        for nodeid in measurement["no_assert"]
    }
    return {
        "schema": SCHEMA,
        "modules": measurement["modules"],
        "allowlist": dict(sorted(allowlist.items())),
    }


def write_baseline(path: Path, baseline: dict) -> None:
    """Persist a baseline dict as pretty, deterministic JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(baseline, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def read_baseline(path: Path) -> dict:
    """Read and validate a schema-1 assertion baseline."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema") != SCHEMA:
        raise ValueError("unsupported assertion baseline schema")
    modules = payload.get("modules") or {}
    allowlist = payload.get("allowlist") or {}
    if not isinstance(modules, dict) or not isinstance(allowlist, dict):
        raise ValueError("assertion baseline modules/allowlist must be objects")
    return payload


def compare(current: dict, baseline: dict) -> list[str]:
    """Return human-readable ratchet violations for a measurement.

    @param current Output of :func:`measure`.
    @param baseline A schema-1 baseline dict (see :func:`read_baseline`).
    @returns Violations; an empty list means the gate passes.
    """
    failures: list[str] = []
    base_modules = baseline.get("modules") or {}
    allowlist = baseline.get("allowlist") or {}

    for path, before in sorted(base_modules.items()):
        now = current["modules"].get(path)
        if now is None:
            failures.append(f"{path}: module disappeared (tests dropped to 0)")
            continue
        for field in ("tests", "asserting"):
            old_count = int(before.get(field) or 0)
            new_count = int(now.get(field) or 0)
            if new_count < old_count:
                failures.append(
                    f"{path}.{field}: {old_count} -> {new_count} (-{old_count - new_count})"
                )

    all_tests = set(current["all_tests"])
    no_assert = set(current["no_assert"])

    for nodeid in sorted(no_assert - set(allowlist)):
        failures.append(f"{nodeid}: new test without assertion is not in the allowlist")

    for nodeid in sorted(allowlist):
        if nodeid not in all_tests:
            failures.append(f"allowlist entry stale: {nodeid} no longer exists")
        elif nodeid not in no_assert:
            failures.append(f"allowlist entry stale: {nodeid} now has an assertion")

    return failures


def main(
    argv: list[str] | None = None,
    *,
    baseline_path: Path | None = None,
    tests_root: Path | None = None,
    helpers_path: Path | None = None,
) -> int:
    """Run the assertion-coverage gate.

    @param argv CLI args (defaults to ``sys.argv[1:]``); ``--update`` rebuilds the baseline.
    @param baseline_path Override the baseline JSON path.
    @param tests_root Override the directory that is scanned for tests.
    @param helpers_path Override the assertion-helper config path.
    @returns Process exit code (0 pass, 1 fail).
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    baseline_path = Path(
        baseline_path or os.environ.get("ASSERTION_COVERAGE_BASELINE") or DEFAULT_BASELINE
    )
    tests_root = Path(tests_root or DEFAULT_TESTS_ROOT)
    helpers_path = Path(helpers_path or DEFAULT_HELPERS)

    try:
        helpers = _load_helpers(helpers_path)
        current = measure(tests_root, helpers)
    except (OSError, ValueError, json.JSONDecodeError, SyntaxError) as exc:
        print(f"Assertion coverage ratchet FAILED — cannot scan tests: {exc}", file=sys.stderr)
        return 1

    if "--update" in argv:
        try:
            from scripts.checks.ratchet_common import diff_summary, load_any_baseline
        except ModuleNotFoundError:  # direct `python scripts/checks/...` invocation
            from ratchet_common import diff_summary, load_any_baseline

        previous: dict | None = None
        if baseline_path.is_file():
            try:
                previous = read_baseline(baseline_path)
            except (OSError, ValueError, json.JSONDecodeError):
                previous = None
        previous_payload = load_any_baseline(baseline_path)
        new_payload = build_baseline(current, previous)
        write_baseline(baseline_path, new_payload)
        print(
            f"Assertion coverage ratchet: baseline updated "
            f"({len(current['modules'])} modules): {diff_summary(previous_payload, new_payload)}"
        )
        print(
            "NOTE: a baseline update must land in a reviewed commit whose PR "
            "explains the intentional coverage change; --update is not a CI bypass."
        )
        return 0

    if not baseline_path.is_file():
        print(
            f"Assertion coverage ratchet FAILED — baseline missing at {baseline_path}; "
            "initialise it deliberately with --update in a reviewed commit",
            file=sys.stderr,
        )
        return 1

    try:
        baseline = read_baseline(baseline_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Assertion coverage ratchet FAILED — malformed baseline: {exc}", file=sys.stderr)
        return 1

    failures = compare(current, baseline)
    if failures:
        print("Assertion coverage ratchet FAILED — assertions may only increase:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        print(
            "Add assertions or update the allowlist deliberately; regenerate the baseline with "
            "python scripts/checks/check_assertion_coverage.py --update",
            file=sys.stderr,
        )
        return 1
    print(f"Assertion coverage ratchet: OK ({len(current['modules'])} modules)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
