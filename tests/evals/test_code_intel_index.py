"""Eval code-intel index prebuild helper and local-driver wiring."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.shared.code_intel_index import prebuild_code_intel_index

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def test_prebuild_builds_a_symbol_index(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sample.py").write_text(
        "def helper(value):\n    return value + 1\n\n\nclass Client:\n"
        "    def run(self):\n        return helper(2)\n",
        encoding="utf-8",
    )
    db = tmp_path / "codeintel" / "index.db"

    summary = prebuild_code_intel_index(repo, db_path=db)

    assert summary is not None
    assert summary["indexed_files"] == 1
    assert summary["total_symbols"] >= 2
    assert db.is_file() and db.stat().st_size > 0


def test_prebuild_failure_is_fail_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import evals.shared.code_intel_index as mod

    class _Boom:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("indexer unavailable")

    monkeypatch.setattr("agent.tools.code_intel.indexer.CodeIndexer", _Boom)

    assert mod.prebuild_code_intel_index(tmp_path) is None
