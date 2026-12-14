"""Tests for the CI-tracked file-boundary scanner."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "checks" / "check_repo_boundaries.py"
)


@pytest.fixture(scope="module")
def boundaries() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_repo_boundaries", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_allows_client_files_and_explicit_exceptions(boundaries: ModuleType) -> None:
    paths = [
        "client/app/main.ts",
        "client/src-tauri/src/main.rs",
        "scripts/version.mjs",
        "docs/wasm-plugins/rust-template/src/main.rs",
        "skills/builtin/core/demo/SKILL.md",
        "vendor/ldw/skills/dynamic-workflow/SKILL.md",
    ]
    assert boundaries.find_violations(paths) == []


def test_flags_stray_frontend_and_skill_files(boundaries: ModuleType) -> None:
    violations = boundaries.find_violations(["stray.ts", "vendor/other/SKILL.md"])
    assert len(violations) == 2
    assert any("stray.ts" in line for line in violations)
    assert any("vendor/other/SKILL.md" in line for line in violations)


def test_repository_tracked_tree_passes(boundaries: ModuleType) -> None:
    assert boundaries.main() == 0
