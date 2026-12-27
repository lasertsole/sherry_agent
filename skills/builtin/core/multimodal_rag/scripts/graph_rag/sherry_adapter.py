import os
import sys
from pathlib import Path

import numpy as np

_project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

# The GraphRAG env defaults (graph size caps + retrieval thresholds) live in
# ``graph_rag/__init__.py``: they must be installed before the vendored package
# is imported, because QueryParam/LightRAG read them into class-level defaults
# at import time. Setting them here would be too late.

from graph_rag import LightRAG
from config.path import SRC_DIR
from runtime.session.tenant import scoped_root
from graph_rag.utils import EmbeddingFunc
from langchain_core.messages import SystemMessage, HumanMessage
from models import EmbeddingUnavailableError, last_embed_error, try_build_embed_model
from models.embed_model.text.core import CustomEmbedding

_embed_model: CustomEmbedding | None = None


def _get_embed_model() -> CustomEmbedding:
    """Resolve the shared embedder or fail fast with a clear reason."""
    global _embed_model
    if _embed_model is None:
        model = try_build_embed_model()
        if model is None:
            reason = last_embed_error() or "embedding backend unavailable"
            raise EmbeddingUnavailableError(f"[EmbedModel] {reason}")
        _embed_model = model
    return _embed_model


async def _llm_model_func(
    prompt: str,
    system_prompt: str = None,
    history_messages: list = None,
    **kwargs,
) -> str:
    """Adapt the local auxiliary_llm to the format LightRAG expects."""
    from models import build_auxiliary_llm

    messages = []
    if system_prompt:
        messages.append(SystemMessage(content=system_prompt))
    if history_messages:
        messages.extend(history_messages)
    messages.append(HumanMessage(content=prompt))

    auxiliary_llm = build_auxiliary_llm()
    response = await auxiliary_llm.ainvoke(messages)
    return response.content


async def _embedding_func(texts: list[str]) -> np.ndarray:
    """Adapt the safe embed_model to the format LightRAG expects."""
    embeddings = _get_embed_model().embed_documents(texts)
    return np.array(embeddings)


async def _rerank_model_func(
    query: str, documents: list[str], top_n: int | None = None
) -> list[dict]:
    """Adapt the local RerankerModel to LightRAG's rerank_model_func format

    LightRAG apply_rerank_if_enabled expects:
    New format: [{"index": int, "relevance_score": float}, ...]
    """
    from models.reranker_model import reranker_model

    results = reranker_model.rank(query=query, documents=documents, top_k=top_n)
    return [
        {
            "index": r["corpus_id"],
            "relevance_score": r["score"],
        }
        for r in results
    ]


async def get_lightrag(tenant: str | None = None) -> LightRAG:
    """Build a LightRAG instance rooted at the tenant's store directory."""
    root = scoped_root(Path(SRC_DIR) / "rag", tenant)
    working_dir: str = (root / "store").resolve().as_posix()

    # The embedder is resolved lazily by _embedding_func, so constructing the
    # instance (and checking FTS wiring) stays hermetic. An unconfigured
    # backend still fails fast on the first real embed call via _get_embed_model.

    # SNKV storage backends are native to the vendored LightRAG (registered
    # directly in ``kg/__init__.py``), so no runtime registration is needed.
    _lightRAG = LightRAG(
        working_dir=working_dir,
        llm_model_func=_llm_model_func,
        embedding_func=EmbeddingFunc(
            embedding_dim=1024,  # Dimension of the BGE-M3 model
            max_token_size=8192,
            func=_embedding_func,
        ),
        rerank_model_func=_rerank_model_func,
        kv_storage="SNKVKVStorage",
        vector_storage="SNKVVectorStorage",
        graph_storage="SNKVGraphStorage",
        doc_status_storage="SNKVDocStatusStorage",
    )

    await _lightRAG.initialize_storages()

    # FTS5 hybrid retrieval is opt-in and attaches to entities_vdb only:
    # relationships and chunks stay pure vector (their prose benefits from
    # semantic similarity, while short entity identifiers benefit from exact
    # keyword recall).
    from config.features import GRAPH_RAG_PATH

    if GRAPH_RAG_PATH.get("fts_hybrid_enabled", False):
        from graph_rag.fts_shadow_index import EntitiesFtsIndex

        fts_db = Path(working_dir) / "lightrag_fts.db"
        entities_fts = EntitiesFtsIndex(fts_db)
        _lightRAG.entities_vdb.attach_fts(
            entities_fts,
            fts_weight=float(GRAPH_RAG_PATH["fts_hybrid_weight"]),
            vec_weight=float(GRAPH_RAG_PATH["fts_hybrid_vec_weight"]),
        )

    return _lightRAG
