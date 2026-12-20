"""Consumers degrade cleanly when embedding is unconfigured."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from models import EmbeddingUnavailableError

_SCRIPTS_DIR = (
    Path(__file__).resolve().parents[2]
    / "skills"
    / "builtin"
    / "core"
    / "multimodal_rag"
    / "scripts"
)
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

pytestmark = [pytest.mark.unit]


class _FakeCursor:
    def fetchall(self) -> list[dict[str, object]]:
        return [{"id": 1, "session_id": "s", "content": "hello", "role": "human"}]


class _FakeDB:
    def execute(self, sql: str, params: tuple = ()) -> _FakeCursor:
        return _FakeCursor()


def _raise_unavailable() -> object:
    raise EmbeddingUnavailableError("[EmbedModel] no embed")


def test_rag_adapter_fails_fast_without_embed(monkeypatch):
    import graph_rag.sherry_adapter as adapter  # pyright: ignore[reportMissingImports]

    monkeypatch.setattr(adapter, "_embed_model", None)
    monkeypatch.setattr(adapter, "try_build_embed_model", lambda: None)
    monkeypatch.setattr(adapter, "last_embed_error", lambda: "EMBEDDING_API_BASE is empty")

    with pytest.raises(EmbeddingUnavailableError, match="EMBEDDING_API_BASE is empty"):
        adapter._get_embed_model()


def test_rag_adapter_caches_the_resolved_embedder(monkeypatch):
    import graph_rag.sherry_adapter as adapter  # pyright: ignore[reportMissingImports]

    model = object()
    calls: list[int] = []

    def _build():
        calls.append(1)
        return model

    monkeypatch.setattr(adapter, "_embed_model", None)
    monkeypatch.setattr(adapter, "try_build_embed_model", _build)

    assert adapter._get_embed_model() is model
    assert adapter._get_embed_model() is model
    assert calls == [1]


def test_context_indexer_rejects_unavailable_embedder(monkeypatch):
    import models
    from context_engine.embeddings import indexer

    monkeypatch.setattr(indexer, "_embed_fn", None)
    monkeypatch.setattr(models, "try_build_embed_model", lambda: None)
    monkeypatch.setattr(models, "last_embed_error", lambda: "remote embed not configured")

    with pytest.raises(EmbeddingUnavailableError, match="remote embed not configured"):
        indexer._get_embed_fn()


def test_context_indexer_skips_when_embedder_unavailable(monkeypatch):
    from context_engine.embeddings import indexer

    monkeypatch.setattr(indexer, "get_db", lambda: _FakeDB())
    monkeypatch.setattr(indexer, "_get_embed_fn", _raise_unavailable)

    assert indexer.index_pending_messages("s") == 0


def test_semantic_search_returns_empty_when_embedder_unavailable(monkeypatch):
    from context_engine.embeddings import search

    monkeypatch.setattr(search, "index_pending_messages", lambda *args, **kwargs: 0)
    monkeypatch.setattr(
        search,
        "load_all_embeddings",
        lambda *args, **kwargs: [{"embedding": [1.0], "content": "cached"}],
    )
    monkeypatch.setattr(search, "_get_embed_fn", _raise_unavailable)

    assert asyncio.run(search.semantic_search("query")) == []


def test_eval_metric_policy_skips_embedding_dependent_metrics():
    from evals.graph_rag.metric_policy import embedding_metric_policy

    full, skipped = embedding_metric_policy(True)
    assert full == ["faithfulness", "answer_relevancy", "context_recall", "context_precision"]
    assert skipped == []

    degraded, skipped = embedding_metric_policy(False)
    assert degraded == ["faithfulness", "context_recall"]
    assert skipped == ["answer_relevancy", "context_precision"]


def test_semantic_search_returns_empty_when_query_embed_fails(monkeypatch):
    from context_engine.embeddings import search

    def _boom(_texts):
        raise OSError("Network is unreachable")

    monkeypatch.setattr(search, "index_pending_messages", lambda *args, **kwargs: 0)
    monkeypatch.setattr(
        search,
        "load_all_embeddings",
        lambda *args, **kwargs: [{"embedding": [1.0], "content": "cached"}],
    )
    monkeypatch.setattr(search, "_get_embed_fn", lambda: _boom)

    assert asyncio.run(search.semantic_search("query")) == []


def test_indexer_degrades_when_embed_call_fails(monkeypatch):
    from context_engine.embeddings import indexer

    def _boom(_texts):
        raise OSError("Network is unreachable")

    monkeypatch.setattr(indexer, "get_db", lambda: _FakeDB())
    monkeypatch.setattr(indexer, "_get_embed_fn", lambda: _boom)

    assert indexer.index_pending_messages("s") == 0


def test_try_build_returns_none_on_network_download_error(monkeypatch):
    from models.embed_model.text import core

    def _raise_network():
        raise OSError("Network is unreachable")

    monkeypatch.setattr(core, "build_embed_model", _raise_network)

    assert core.try_build_embed_model() is None
    assert "Network is unreachable" in (core.last_embed_error() or "")
