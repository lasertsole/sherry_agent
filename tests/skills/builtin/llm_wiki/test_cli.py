"""Tests for the llm_wiki package CLI."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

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


def test_cli_enrich(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    captured: dict = {}

    def fake_enrich(**kwargs):
        captured.update(kwargs)
        return {"enriched": ["entities/Apple.md"]}

    monkeypatch.setattr(cli, "enrich_entity_pages", fake_enrich)
    assert cli.main(["enrich", "--max-pages", "3"]) == 0
    assert captured == {"tenant": None, "max_pages": 3}
    assert "entities/Apple.md" in capsys.readouterr().out


def test_cli_degrades_invalid_namespace_to_json(cli, capsys) -> None:
    assert cli.main(["init", "--name", "../escape"]) == 2
    assert '"success": false' in capsys.readouterr().out


def test_cli_degrades_subcommand_failure_to_json(
    cli, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def broken(**kwargs):
        raise RuntimeError("service unavailable")

    monkeypatch.setattr(cli, "init_wiki", broken)
    assert cli.main(["init"]) == 1
    assert "service unavailable" in capsys.readouterr().out


def test_cli_degrades_missing_ingest_file(cli, tmp_path: Path, capsys) -> None:
    assert cli.main(["ingest", "--file", str(tmp_path / "absent.md")]) == 1
    assert '"success": false' in capsys.readouterr().out


def test_cli_strict_lint_exits_one(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "lint_wiki",
        lambda **kwargs: {"broken_links": [{"source": "a", "target": "b"}]},
    )
    assert cli.main(["lint", "--strict"]) == 1
    assert "High-severity" in capsys.readouterr().err


def test_cli_name_sets_namespace_for_command(cli, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from skills.builtin.llm_wiki.scripts import get_wiki_namespace as _get_wiki_namespace

    get_wiki_namespace = cast(Callable[[], str | None], _get_wiki_namespace)
    seen: dict = {}

    def fake_init(**kwargs):
        seen["namespace"] = get_wiki_namespace()
        return {"created_dirs": []}

    monkeypatch.setattr(cli, "init_wiki", fake_init)
    assert cli.main(["init", "--name", "alpha"]) == 0
    assert seen["namespace"] == "alpha"
    assert get_wiki_namespace() is None
    capsys.readouterr()


def test_cli_contradictions_and_export_dispatch(
    cli, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    captured: dict = {}

    def fake_detect(**kwargs):
        captured.update(detect=kwargs)
        return {"findings": []}

    def fake_export(**kwargs):
        captured.update(export=kwargs)
        return {"success": True}

    monkeypatch.setattr(cli, "detect_contradictions", fake_detect)
    monkeypatch.setattr(cli, "export_wiki", fake_export)
    assert cli.main(["contradictions", "detect", "--dry-run"]) == 0
    assert captured["detect"]["dry_run"] is True
    assert cli.main(["export", "--mode", "repo", "--clean"]) == 0
    assert captured["export"]["mode"] == "repo"
    assert captured["export"]["clean"] is True
    capsys.readouterr()
