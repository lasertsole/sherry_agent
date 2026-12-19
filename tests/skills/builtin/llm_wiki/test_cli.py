"""Tests for the llm_wiki package CLI."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

pytestmark = [pytest.mark.unit]


@pytest.fixture(scope="module")
def cli():
    return importlib.import_module("skills.builtin.llm_wiki.__main__")


def test_cli_init(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(cli, "init_wiki", lambda **kwargs: {"created_dirs": ["entities"]})
    assert cli.main(["init"]) == 0
    assert "entities" in capsys.readouterr().out


def test_cli_ingest_text(cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    source = tmp_path / "note.md"
    source.write_text("hello", encoding="utf-8")
    captured: dict = {}

    def fake_save(content, category, filename, tenant):
        captured.update(content=content, category=category, filename=filename, tenant=tenant)
        return {"success": True}

    monkeypatch.setattr(cli, "save_source", fake_save)
    assert cli.main(["ingest", "--file", str(source), "--category", "papers"]) == 0
    assert captured["content"] == "hello"
    assert captured["category"] == "papers"
    assert "success" in capsys.readouterr().out


def test_cli_lint_format_markdown(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(cli, "lint_wiki", lambda **kwargs: {"errors": []})
    assert cli.main(["lint", "--format", "markdown"]) == 0
    assert "## High" in capsys.readouterr().out


def test_cli_graph_build(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    captured: dict = {}

    def fake_build(**kwargs):
        captured.update(kwargs)
        return {"indexed_files": 3}

    monkeypatch.setattr(cli, "build_wiki_graph", fake_build)
    assert cli.main(["graph", "build", "--force", "--mentions-link-only"]) == 0
    assert captured["force"] is True
    assert captured["mentions_link_only"] is True
    assert "indexed_files" in capsys.readouterr().out


def test_cli_search_filters(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    captured: dict = {}

    def fake_search(keyword, **kwargs):
        captured.update(keyword=keyword, **kwargs)
        return [{"file": "a.md"}]

    monkeypatch.setattr(cli, "search_wiki", fake_search)
    assert cli.main(["search", "needle", "--type", "entity", "--tag", "alpha", "--limit", "5"]) == 0
    assert captured["keyword"] == "needle"
    assert captured["type"] == "entity"
    assert captured["tag"] == "alpha"
    assert captured["limit"] == 5
    assert "a.md" in capsys.readouterr().out


def test_cli_strict_lint_exits_one(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "lint_wiki",
        lambda **kwargs: {"broken_links": [{"source": "a", "target": "b"}]},
    )
    assert cli.main(["lint", "--strict"]) == 1
    assert "High-severity" in capsys.readouterr().err
