"""Opt-in vector recall for llm_wiki with fail-open degradation."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import models  # noqa: E402
from skills.builtin.llm_wiki.scripts import graph_query  # noqa: E402
from skills.builtin.llm_wiki.scripts.graph import (  # noqa: E402
    build_wiki_graph,
    get_graph_db_path,
)

pytestmark = [pytest.mark.unit]


class FakeEmbed:
    """Two-dimensional deterministic vectors; no model download."""

    @staticmethod
    def _vector(text: str) -> list[float]:
        lowered = text.lower()
        return [1.0, 0.0] if "apple" in lowered or "fruit" in lowered else [0.0, 1.0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


@pytest.fixture()
def wiki(tmp_path: Path) -> Path:
    root = tmp_path / "wiki"
    (root / "entities").mkdir(parents=True)
    (root / "entities" / "apple.md").write_text("Apple is a fruit.\n", encoding="utf-8")
    (root / "entities" / "samsung.md").write_text("Samsung makes phones.\n", encoding="utf-8")
    return root


def _vector_count(wiki: Path) -> int:
    with sqlite3.connect(str(get_graph_db_path(wiki))) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM wiki_node_vectors").fetchone()[0])


def test_embedding_stored_on_build(wiki: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "try_build_embed_model", lambda: FakeEmbed())
    result = build_wiki_graph(wiki_root=wiki, force=True)
    assert result["embedding_enabled"] is True
    assert result["embedding_vectors"] >= 2
    assert _vector_count(wiki) >= 2


def test_query_uses_semantic_recall(wiki: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "try_build_embed_model", lambda: FakeEmbed())
    build_wiki_graph(wiki_root=wiki, force=True)
    result = graph_query.query("fruit", wiki_root=wiki, semantic=True)
    assert {node.name.lower() for node in result.nodes} >= {"apple"}


def test_semantic_and_token_recall_merge(wiki: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "try_build_embed_model", lambda: FakeEmbed())
    build_wiki_graph(wiki_root=wiki, force=True)
    result = graph_query.query("fruit Samsung", wiki_root=wiki, semantic=True)
    assert {"apple", "samsung"} <= {node.name.lower() for node in result.nodes}


def test_query_fails_open_when_embed_unconfigured(
    wiki: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "try_build_embed_model", lambda: None)
    build = build_wiki_graph(wiki_root=wiki, force=True)
    assert build["embedding_enabled"] is False
    result = graph_query.query("Apple", wiki_root=wiki, semantic=True)
    assert "apple" in {node.name.lower() for node in result.nodes}


def test_fake_embedder_vector_shape_is_valid() -> None:
    assert FakeEmbed().embed_query("fruit") == [1.0, 0.0]
    assert FakeEmbed().embed_documents(["Samsung"]) == [[0.0, 1.0]]
