"""Tests for the verify_feature/CI command parity gate."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "check_verify_parity.py"


@pytest.fixture(scope="module")
def parity() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_verify_parity", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_repo_parity_is_green(parity: ModuleType) -> None:
    assert parity.main([]) == 0


def test_compare_reports_missing_and_extra(parity: ModuleType) -> None:
    full = [{"cwd": ".", "cmd": "cmd-a"}]
    ci = [(".", "cmd-b")]
    failures = parity.compare(full, ci, ())
    assert any("missing from ci.yml" in line and "cmd-a" in line for line in failures)
    assert any("not in verify_steps.json" in line and "cmd-b" in line for line in failures)


def test_compare_accepts_explicit_exemption(parity: ModuleType) -> None:
    full = [{"cwd": ".", "cmd": "cmd-a"}]
    ci = [(".", "cmd-a"), (".", "setup command")]
    exemptions = ({"cwd": ".", "contains": "setup", "reason": "test"},)
    assert parity.compare(full, ci, exemptions) == []


def test_extract_ci_commands_uses_default_working_directory(
    parity: ModuleType, tmp_path: Path
) -> None:
    ci = tmp_path / "ci.yml"
    ci.write_text(
        "on: [push]\n"
        "jobs:\n"
        "  client:\n"
        "    runs-on: ubuntu-latest\n"
        "    defaults:\n"
        "      run:\n"
        "        working-directory: client\n"
        "    steps:\n"
        "      - run: pnpm   run   test:unit\n"
        "      - run: cargo fmt\n"
        "        working-directory: .\n",
        encoding="utf-8",
    )
    assert parity.extract_ci_commands(ci) == [
        ("client", "pnpm run test:unit"),
        (".", "cargo fmt"),
    ]


def test_load_full_steps_rejects_bad_schema(parity: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "steps.json"
    path.write_text(json.dumps({"full": ["bare-string"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="object with cmd"):
        parity.load_full_steps(path)
