"""Tests for the advisory llm_wiki lint gate."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = [pytest.mark.unit]

_MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "checks" / "check_llm_wiki.py"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_llm_wiki", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_high_finding_count_counts_all_high_keys(gate: ModuleType) -> None:
    report = {
        "errors": ["one"],
        "broken_links": [{"source": "a", "target": "b"}],
        "frontmatter_issues": [],
    }
    assert gate.high_finding_count(report) == 2


def test_check_advisory_exits_zero(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(gate, "lint_wiki", lambda **_: {"errors": ["missing page"]})
    assert gate.main([]) == 0
    assert "## High" in capsys.readouterr().out


def test_check_strict_exits_one_on_broken_link(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(
        gate,
        "lint_wiki",
        lambda **_: {"broken_links": [{"source": "a", "target": "b"}]},
    )
    assert gate.main(["--strict"]) == 1
    captured = capsys.readouterr()
    assert "## High" in captured.out
    assert "High-severity" in captured.err


def test_check_markdown_output(gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(gate, "lint_wiki", lambda **_: {})
    assert gate.main(["--format", "markdown"]) == 0
    assert "## Medium" in capsys.readouterr().out


def test_skip_if_no_wiki_bypasses_strict_high_findings(
    gate: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        gate, "get_wiki_path", lambda: SimpleNamespace(exists=lambda: False), raising=False
    )
    monkeypatch.setattr(gate, "lint_wiki", lambda **_: pytest.fail("lint must not run"))
    assert gate.main(["--strict", "--skip-if-no-wiki"]) == 0
    assert "skipped" in capsys.readouterr().out
