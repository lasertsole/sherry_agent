"""Unit tests for the assertion-coverage ratchet gate."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from scripts.checks import check_assertion_coverage as ac

pytestmark = [pytest.mark.unit]

HELPERS = ["scaled", "matrix_recorder.assert_covered", "assert_raises", "_assert"]


def _write_test(directory: Path, name: str, source: str) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source).lstrip(), encoding="utf-8")
    return path


def _measurement(modules: dict, no_assert: list[str], all_tests: list[str]) -> dict:
    return {"modules": modules, "no_assert": no_assert, "all_tests": all_tests}


def test_helpers_config_is_readable() -> None:
    names = ac._load_helpers(ac.DEFAULT_HELPERS)
    assert set(names) == set(HELPERS)


def test_measure_detects_every_assertion_form(tmp_path: Path) -> None:
    root = tmp_path / "tests"
    _write_test(
        root,
        "test_forms.py",
        """
        import pytest
        import matrix_recorder

        def test_assert():
            assert True

        def test_raises():
            with pytest.raises(ValueError):
                pass

        def test_warns():
            with pytest.warns(UserWarning):
                pass

        def test_deprecated():
            with pytest.deprecated_call():
                pass

        def test_assert_helper():
            assert_equal(1, 1)

        def test_fail():
            pytest.fail("boom")

        def test_scaled_helper():
            scaled(2)

        def test_matrix_helper():
            matrix_recorder.assert_covered("x")

        def test_assert_raises_helper():
            assert_raises(ValueError, lambda: None)

        def test_bare():
            value = 1
            return value

        def test_call_only():
            do_thing()
        """,
    )

    result = ac.measure(root, HELPERS)
    module = result["modules"]["tests/test_forms.py"]
    assert module["tests"] == 11
    assert module["asserting"] == 9
    assert set(result["no_assert"]) == {
        "tests/test_forms.py::test_bare",
        "tests/test_forms.py::test_call_only",
    }


def test_compare_reports_count_decrease() -> None:
    current = _measurement({"tests/test_a.py": {"tests": 2, "asserting": 1}}, [], [])
    baseline = {
        "modules": {"tests/test_a.py": {"tests": 3, "asserting": 2}},
        "allowlist": {},
    }
    failures = ac.compare(current, baseline)
    assert any("tests: 3 -> 2" in line for line in failures)
    assert any("asserting: 2 -> 1" in line for line in failures)


def test_compare_reports_disappeared_module() -> None:
    current = _measurement({}, [], [])
    baseline = {"modules": {"tests/test_a.py": {"tests": 1, "asserting": 1}}, "allowlist": {}}
    failures = ac.compare(current, baseline)
    assert any("tests/test_a.py: module disappeared" in line for line in failures)


def test_compare_rejects_new_no_assert_test() -> None:
    current = _measurement(
        {"tests/test_a.py": {"tests": 2, "asserting": 1}},
        ["tests/test_a.py::test_new"],
        ["tests/test_a.py::test_ok", "tests/test_a.py::test_new"],
    )
    baseline = {
        "modules": {"tests/test_a.py": {"tests": 2, "asserting": 1}},
        "allowlist": {},
    }
    failures = ac.compare(current, baseline)
    assert any("not in the allowlist" in line for line in failures)


def test_compare_reports_stale_allowlist() -> None:
    current = _measurement(
        {"tests/test_a.py": {"tests": 1, "asserting": 1}},
        [],
        ["tests/test_a.py::test_now_asserts"],
    )
    baseline = {
        "modules": {"tests/test_a.py": {"tests": 1, "asserting": 1}},
        "allowlist": {
            "tests/test_a.py::test_deleted": "gone",
            "tests/test_a.py::test_now_asserts": "now asserts",
        },
    }
    failures = ac.compare(current, baseline)
    assert any("test_deleted no longer exists" in line for line in failures)
    assert any("test_now_asserts now has an assertion" in line for line in failures)


def test_compare_passes_when_no_assert_test_is_allowlisted() -> None:
    current = _measurement(
        {"tests/test_a.py": {"tests": 2, "asserting": 1}},
        ["tests/test_a.py::test_bare"],
        ["tests/test_a.py::test_ok", "tests/test_a.py::test_bare"],
    )
    baseline = {
        "modules": {"tests/test_a.py": {"tests": 2, "asserting": 1}},
        "allowlist": {"tests/test_a.py::test_bare": "legacy"},
    }
    assert ac.compare(current, baseline) == []


def test_main_bootstraps_then_ratchets(tmp_path: Path, capsys) -> None:
    root = tmp_path / "tests"
    baseline = tmp_path / "baseline.json"
    _write_test(
        root,
        "test_a.py",
        """
        def test_ok():
            assert True

        def test_bare():
            value = 1
        """,
    )

    # T23: a missing baseline fails; an explicit --update initialises it.
    assert ac.main([], baseline_path=baseline, tests_root=root) == 1
    assert ac.main(["--update"], baseline_path=baseline, tests_root=root) == 0
    saved = json.loads(baseline.read_text(encoding="utf-8"))
    assert saved["schema"] == 1
    assert saved["modules"]["tests/test_a.py"] == {"tests": 2, "asserting": 1}
    assert "tests/test_a.py::test_bare" in saved["allowlist"]

    assert ac.main([], baseline_path=baseline, tests_root=root) == 0

    _write_test(
        root,
        "test_b.py",
        """
        def test_new_bare():
            value = 2
        """,
    )
    assert ac.main([], baseline_path=baseline, tests_root=root) == 1
    assert "not in the allowlist" in capsys.readouterr().err

    assert ac.main(["--update"], baseline_path=baseline, tests_root=root) == 0
    assert ac.main([], baseline_path=baseline, tests_root=root) == 0


def test_main_flags_a_count_decrease(tmp_path: Path, capsys) -> None:
    root = tmp_path / "tests"
    baseline = tmp_path / "baseline.json"
    path = _write_test(
        root,
        "test_a.py",
        """
        def test_one():
            assert True

        def test_two():
            assert True
        """,
    )
    ac.main(["--update"], baseline_path=baseline, tests_root=root)

    path.write_text("def test_one():\n    assert True\n", encoding="utf-8")
    assert ac.main([], baseline_path=baseline, tests_root=root) == 1
    assert "tests: 2 -> 1" in capsys.readouterr().err


def test_main_fails_on_malformed_baseline(tmp_path: Path, capsys) -> None:
    root = tmp_path / "tests"
    baseline = tmp_path / "baseline.json"
    baseline.write_text("{not json", encoding="utf-8")
    _write_test(
        root,
        "test_a.py",
        """
        def test_ok():
            assert True
        """,
    )
    assert ac.main([], baseline_path=baseline, tests_root=root) == 1
    assert "malformed baseline" in capsys.readouterr().err


def test_main_honours_baseline_env_override(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "tests"
    baseline = tmp_path / "env-baseline.json"
    monkeypatch.setenv("ASSERTION_COVERAGE_BASELINE", str(baseline))
    _write_test(
        root,
        "test_a.py",
        """
        def test_ok():
            assert True
        """,
    )
    assert ac.main(["--update"], tests_root=root) == 0
    assert baseline.is_file()
