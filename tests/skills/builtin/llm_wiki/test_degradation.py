"""Optional layers must degrade without taking the whole llm_wiki skill down."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki import scripts  # noqa: E402

pytestmark = [pytest.mark.unit]


def test_missing_module_keeps_public_api_callable() -> None:
    missing = cast(Any, scripts._load_module("wiki_probe_missing", "does-not-exist.py"))

    assert missing.init_wiki()["degraded"] is True
    assert missing.search_wiki("needle") == []
    assert missing.ensure_entity_stubs([], wiki_root=".") == []
    assert missing.WIKI_STRUCTURE == {}
    assert "wiki_probe_missing" in scripts._LOAD_ERRORS


def test_vector_backfill_degrades_without_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = sys.modules["wiki_graph"]
    monkeypatch.setattr(graph, "np", None)

    result = graph._build_node_vectors(object(), Path("."))

    assert result["enabled"] is False
    assert result["error"] == "numpy_unavailable"


def test_semantic_recall_degrades_without_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    graph_query = sys.modules["wiki_graph_query"]
    monkeypatch.setattr(graph_query, "np", None)

    assert graph_query._semantic_recall(object(), "question") == []


def test_export_continues_when_one_page_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "Alpha.md").write_text("---\ntype: entity\n---\n# Alpha\n", encoding="utf-8")
    (wiki / "Beta.md").write_text("---\ntype: entity\n---\n# Beta\n", encoding="utf-8")
    export_mod = sys.modules["wiki_export"]
    original = export_mod.atomic_write_text

    def flaky(path, text):
        if Path(path).name == "Beta.md":
            raise OSError("disk full")
        return original(path, text)

    monkeypatch.setattr(export_mod, "atomic_write_text", flaky)

    report = export_mod.export_wiki(wiki_root=wiki, target=tmp_path / "out", mode="github")

    assert report["success"] is True
    assert report["pages"]
    assert report["degraded"] is True
    assert any("Beta" in error for error in report["errors"])


def test_maintenance_returns_degraded_result_instead_of_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    maintenance = sys.modules["wiki_maintenance"]

    def broken(*_args: object, **_kwargs: object):
        raise OSError("unreadable index")

    monkeypatch.setattr(maintenance, "_rebuild_index_impl", broken)

    result = maintenance.rebuild_index(wiki_root=tmp_path)

    assert result["indexed"] == 0
    assert result["errors"]


def test_entity_stubs_skip_one_bad_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entities_mod = sys.modules["wiki_entities"]
    original = entities_mod.atomic_write_text

    def flaky(path, text):
        if Path(path).name == "Bad.md":
            raise OSError("read-only")
        return original(path, text)

    monkeypatch.setattr(entities_mod, "atomic_write_text", flaky)

    created = entities_mod.ensure_entity_stubs(
        [{"name": "Good", "type": "org"}, {"name": "Bad", "type": "org"}],
        wiki_root=tmp_path,
    )

    assert created == ["entities/Good.md"]
