"""Tests for the fail-closed ci.yml required-job aggregator."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "check_ci_results.py"


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_ci_results", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _needs(checker: ModuleType, **overrides: str) -> dict[str, dict[str, str]]:
    needs = {job: {"result": "success"} for job in checker.ALL_JOBS}
    for job, result in overrides.items():
        needs[job] = {"result": result}
    return needs


def test_all_success_passes(checker: ModuleType) -> None:
    assert (
        checker.evaluate(
            _needs(checker),
            "pull_request",
            code_changed="true",
            docs_changed="false",
            rust_changed="false",
        )
        == []
    )


def test_failed_dependency_fails(checker: ModuleType) -> None:
    failures = checker.evaluate(
        _needs(checker, test="failure"),
        "pull_request",
        code_changed="true",
        docs_changed="false",
        rust_changed="false",
    )
    assert any("test" in line and "failure" in line for line in failures)


def test_expected_skip_fails(checker: ModuleType) -> None:
    failures = checker.evaluate(
        _needs(checker, test="skipped"),
        "push",
        code_changed="true",
        docs_changed="false",
        rust_changed="false",
    )
    assert any("test" in line and "skipped" in line for line in failures)


def test_unexpected_skip_passes(checker: ModuleType) -> None:
    failures = checker.evaluate(
        _needs(
            checker,
            test="skipped",
            **{
                "security-scan": "skipped",
                "frontend-test": "skipped",
                "client-windows": "skipped",
                "rust-checks": "skipped",
            },
        ),
        "pull_request",
        code_changed="false",
        docs_changed="true",
        rust_changed="false",
    )
    assert failures == []


def test_dispatch_expects_every_job(checker: ModuleType) -> None:
    failures = checker.evaluate(
        _needs(checker, **{"rust-checks": "skipped"}),
        "workflow_dispatch",
        code_changed="false",
        docs_changed="false",
        rust_changed="false",
    )
    assert any("rust-checks" in line and "expected to run" in line for line in failures)


def test_rust_job_expected_only_when_rust_changes(checker: ModuleType) -> None:
    failures = checker.evaluate(
        _needs(checker, **{"rust-checks": "skipped"}),
        "pull_request",
        code_changed="true",
        docs_changed="false",
        rust_changed="false",
    )
    assert failures == []
    failures = checker.evaluate(
        _needs(checker, **{"rust-checks": "skipped"}),
        "pull_request",
        code_changed="true",
        docs_changed="false",
        rust_changed="true",
    )
    assert any("rust-checks" in line for line in failures)


def test_missing_needs_entry_fails(checker: ModuleType) -> None:
    needs = _needs(checker)
    del needs["lint"]
    failures = checker.evaluate(
        needs,
        "pull_request",
        code_changed="true",
        docs_changed="false",
        rust_changed="false",
    )
    assert any("lint" in line and "missing" in line for line in failures)


def test_main_reads_environment(checker: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    import json

    env = {
        "NEEDS": json.dumps(_needs(checker)),
        "EVENT_NAME": "workflow_dispatch",
        "CODE_CHANGED": "false",
        "DOCS_CHANGED": "false",
        "RUST_CHANGED": "false",
    }
    assert checker.main(env) == 0
    assert "OK" in capsys.readouterr().out
    bad_env = {**env, "NEEDS": "not-json"}
    assert checker.main(bad_env) == 1
