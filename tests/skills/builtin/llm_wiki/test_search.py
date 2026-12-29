"""Graph-aware wiki search with frontmatter filters and graceful fallback."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from skills.builtin.llm_wiki.scripts import search  # noqa: E402

pytestmark = [pytest.mark.unit]


def _page(
    root: Path,
    rel: str,
    body: str,
    *,
    page_type: str = "entity",
    tags: str = "[hub]",
    confidence: str = "high",
) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"title: {path.stem}\n"
        "created: 2026-01-01\n"
        "updated: 2026-12-19\n"
        f"type: {page_type}\n"
        f"tags: {tags}\n"
        f"confidence: {confidence}\n"
        "---\n\n"
        f"{body}\n",
        encoding="utf-8",
    )


@pytest.fixture()
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "wiki"
    _page(root, "entities/hub.md", "needle hub [[one]] [[two]] [[three]]")
    _page(root, "entities/other.md", "needle other", page_type="concept", tags="[leaf]")
    _page(root, "entities/one.md", "[[hub]]")
    _page(root, "entities/two.md", "[[hub]]")
    _page(root, "entities/three.md", "[[hub]]")
    search._graph.build_wiki_graph(wiki_root=root, force=True)
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: root)
    return root


def test_search_ranks_by_hub_degree(wiki: Path) -> None:
    results = search.search_wiki("needle")
    assert results[0]["file"] == "entities/hub.md"
    assert results[0]["degree"] > results[1]["degree"]
    assert "neighbours" in results[0]


def test_search_filters_by_type(wiki: Path) -> None:
    results = search.search_wiki("needle", type="concept")
    assert [item["file"] for item in results] == ["entities/other.md"]


def test_search_filters_by_tag(wiki: Path) -> None:
    results = search.search_wiki("needle", tag="leaf")
    assert [item["file"] for item in results] == ["entities/other.md"]


def test_search_filters_by_confidence(wiki: Path) -> None:
    results = search.search_wiki("needle", confidence="low")
    assert results == []


def test_search_respects_limit(wiki: Path) -> None:
    assert len(search.search_wiki("needle", limit=1)) == 1


def test_search_falls_back_without_graph(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "wiki"
    _page(root, "entities/plain.md", "needle plain")
    monkeypatch.setattr(search, "get_wiki_path", lambda _tenant=None: root)

    def boom(*args, **kwargs):
        raise RuntimeError("no graph")

    monkeypatch.setattr(search._graph_query, "god_nodes", boom)
    monkeypatch.setattr(search._graph_query, "explain", boom)

    results = search.search_wiki("needle")
    assert results[0]["file"] == "entities/plain.md"
    assert results[0]["degree"] == 0
    assert results[0]["neighbours"] == []
