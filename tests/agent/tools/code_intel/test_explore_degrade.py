"""Explore's fail-open ripgrep fallback when the symbol index has no match."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agent.tools.code_intel import CodeQuery
from agent.tools.code_intel.query import degrade

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_TOKEN = "zzz_unique_probe_token_9271"


@pytest.fixture
def unindexed_root(tmp_path: Path) -> Path:
    """A root whose only file is plain text: zero symbols, one known rg hit."""
    root = tmp_path / "unindexed"
    root.mkdir()
    (root / "notes.txt").write_text(f"first line\n{_TOKEN} appears here\n", encoding="utf-8")
    return root


def test_explore_degrades_to_rg_hits_when_index_is_empty(
    query: CodeQuery, unindexed_root: Path
) -> None:
    result = query.explore(_TOKEN, unindexed_root)

    assert result.found is False
    assert result.degraded is True
    assert result.suggestion is not None
    assert "content search (ripgrep) found" in result.suggestion
    assert f"notes.txt:2:{_TOKEN}" in result.suggestion


def test_explore_keeps_old_suggestion_when_rg_is_missing(
    query: CodeQuery, unindexed_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(degrade, "resolve_rg", lambda: None)

    result = query.explore(_TOKEN, unindexed_root)

    assert result.found is False
    assert result.degraded is False
    assert result.suggestion is not None
    assert "terminal" in result.suggestion
    assert "ripgrep" not in result.suggestion


@pytest.mark.parametrize("failure", ["timeout", "bad_returncode"])
def test_explore_keeps_old_suggestion_when_rg_fails(
    query: CodeQuery,
    unindexed_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    def boom(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd="rg", timeout=10)
        return subprocess.CompletedProcess(args=["rg"], returncode=2, stdout="", stderr="oops")

    monkeypatch.setattr(degrade.subprocess, "run", boom)

    result = query.explore(_TOKEN, unindexed_root)

    assert result.found is False
    assert result.degraded is False
    assert result.suggestion is not None
    assert "terminal" in result.suggestion
