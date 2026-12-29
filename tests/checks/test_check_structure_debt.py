"""Unit tests for the shared structure-debt ratchet gate."""

from __future__ import annotations

import ast
import json

import pytest

from scripts.checks import check_structure_debt as csd

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def _parse(code: str) -> ast.Module:
    return ast.parse(code)


def test_empty_mutable_container_detection() -> None:
    """Only bare empty containers count; SessionScope instances are exempt."""
    expressions = {
        "dict_lit": "{}",
        "list_lit": "[]",
        "set_call": "set()",
        "dict_call": "dict()",
        "session_scope": "SessionScope('a')",
        "nonempty": "{'a': 1}",
    }
    parsed = {name: ast.parse(expr, mode="eval").body for name, expr in expressions.items()}
    assert csd.is_empty_mutable_container(parsed["dict_lit"])
    assert csd.is_empty_mutable_container(parsed["list_lit"])
    assert csd.is_empty_mutable_container(parsed["set_call"])
    assert csd.is_empty_mutable_container(parsed["dict_call"])
    assert not csd.is_empty_mutable_container(parsed["session_scope"])
    assert not csd.is_empty_mutable_container(parsed["nonempty"])


def test_function_keys_qualname_and_line_count() -> None:
    """Function keys use class qualnames and count lines without line-number dependence."""
    code = (
        "class A:\n"
        "    def run(self):\n"
        "        def inner():\n"
        "            return 1\n"
        "        return inner()\n"
        "\n"
        "class B:\n"
        "    async def run(self):\n"
        "        return 2\n"
    )
    keys = csd.function_keys(_parse(code))
    assert keys == {"A.run": 4, "A.run.inner": 2, "B.run": 2}


def test_bare_session_holders_detects_subscript_and_method_mutation() -> None:
    """Module-level containers mutated by session key or dict method are flagged."""
    code = (
        "from runtime.session.scope import SessionScope\n"
        "_BY_SESSION = {}\n"
        "_BY_LOCK = {}\n"
        "_SCOPED = SessionScope('x')\n"
        "_READ_ONLY = {}\n"
        "\n"
        "def touch(sid):\n"
        "    _BY_SESSION[sid] = 1\n"
        "    _BY_LOCK.setdefault(sid, 2)\n"
        "    _SCOPED[sid] = 3\n"
        "    return _READ_ONLY.get(sid)\n"
    )
    assert csd.bare_session_holders(_parse(code)) == {"_BY_SESSION", "_BY_LOCK"}


def test_check_is_one_way_ratchet() -> None:
    """Existing debt may shrink or disappear, but never grow or appear anew."""
    baseline = {
        "schema": 1,
        "function_threshold": 120,
        "functions": {"a.py::big": 150, "a.py::shrunk": 130},
        "session_state_holders": ["a.py::_OLD", "a.py::_MIGRATED"],
    }
    # Shrinking or removing baseline debt passes.
    current = {
        "functions": {"a.py::big": 150, "a.py::shrunk": 121},
        "session_state_holders": ["a.py::_OLD"],
    }
    assert csd.check(current, baseline) == []

    # Growth, a new giant function, and a new bare holder all fail.
    current = {
        "functions": {"a.py::big": 151, "a.py::new_giant": 120},
        "session_state_holders": ["a.py::_OLD", "a.py::_NEW"],
    }
    failures = csd.check(current, baseline)
    assert any("function grew: a.py::big" in line for line in failures)
    assert any("new giant function: a.py::new_giant" in line for line in failures)
    assert any("a.py::_NEW" in line for line in failures)


def test_checked_in_baseline_matches_current_tree() -> None:
    """The checked-in baseline must match the current product tree exactly."""
    baseline = json.loads(csd.DEFAULT_BASELINE.read_text(encoding="utf-8"))
    current = csd.scan_product_trees()
    assert csd.check(current, baseline) == []
    assert baseline["functions"] == current["functions"]
    assert baseline["session_state_holders"] == current["session_state_holders"]
