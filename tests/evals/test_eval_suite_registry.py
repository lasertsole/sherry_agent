"""Registry contract for every eval suite exposed by evals/evals.py."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals import evals as runner  # noqa: E402

pytestmark = [pytest.mark.unit]

NEW_SUITES = {
    "graphrag_bench": "evals.graph_rag.external_bench",
    "memory_agent_bench": "evals.memory_agent_bench.suite",
    "llm_wiki": "evals.llm_wiki.suite",
    "code_wiki": "evals.code_wiki.suite",
    "role": "evals.role.suite",
    "redteam": "evals.redteam.suite",
    "saas_bench": "evals.saas_workspace.suite:saas_bench_suite",
    "workspace_bench": "evals.saas_workspace.suite:workspace_bench_suite",
    "miulife_bench": "evals.saas_workspace.suite:miulife_bench_suite",
    "desktop_cua": "evals.desktop_cua.suite",
    "office_cua_security": "evals.office_cua_security.suite",
}


def _resolve(target: str):
    """Resolve a registry target exactly like the runner does."""
    module_name, _, entry_name = target.partition(":")
    module = importlib.import_module(module_name)
    return getattr(module, entry_name) if entry_name else module.main


def test_new_suites_are_registered() -> None:
    for name, target in NEW_SUITES.items():
        assert runner.SUITES[name] == target


def test_new_registry_targets_resolve_to_callables() -> None:
    # graph_rag.suite needs the optional evals dependency group at import time,
    # so the registry test covers only the new dataset-optional suites here.
    for name, target in NEW_SUITES.items():
        assert callable(_resolve(target)), name


def test_saas_entries_are_distinct_callables() -> None:
    saas_names = ("saas_bench", "workspace_bench", "miulife_bench")
    entries = {_resolve(NEW_SUITES[name]) for name in saas_names}
    assert len(entries) == 3
