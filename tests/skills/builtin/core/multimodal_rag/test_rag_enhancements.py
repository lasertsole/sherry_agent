"""Hermetic tests for the RAG enhancement capabilities (F1-F7, G1, G4-G5,
Episode/bitemporal). Every new behaviour is opt-in; these tests pin both the
enabled semantics and the default no-op guarantee that keeps graphrag intact.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
SCRIPTS_DIR = REPO_ROOT / "skills" / "builtin" / "core" / "multimodal_rag" / "scripts"
for _path in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from config.features import GRAPH_RAG_PATH  # noqa: E402
from graph_rag.schema import (  # noqa: E402
    ENTITY_SCHEMA,
    RELATION_SCHEMA,
    classify_entity_type,
    classify_relation_type,
    is_canonical_relation,
    is_transitive_relation,
    types_compatible_for_transitive,
)
from graph_rag.path_search import _score_paths  # noqa: E402  # pyright: ignore[reportMissingImports]
from graph_rag.chunk_schema import normalize_chunk_sidecar  # noqa: E402  # pyright: ignore[reportMissingImports]
from graph_rag.episode import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    build_episode_node,
    episode_id_for,
    is_episode_node,
    mentioned_in_edge,
    strip_episode_prefix,
)
from graph_rag.entity_resolution import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    jaccard_similarity,
    merge_non_empty_attributes,
    merge_source_ids,
    resolve_entities,
    shingles,
)
from graph_rag.temporal import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    apply_invalidation,
    intervals_overlap,
    is_valid,
    normalize_fact,
)
from graph_rag.transitive import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    expand_transitive_edges,
    is_transitive_edge,
    should_expand_transitive,
)
from models import validate_embedding_vector  # noqa: E402

pytestmark = [pytest.mark.unit]


# ---- G1 path scoring: default no-op + opt-in flow ------------------------


def test_score_paths_default_keeps_shortest_first():
    paths = [("a", "b", "c", "d"), ("a", "x", "d")]
    weights = {("a", "b"): 1.0, ("b", "c"): 1.0, ("c", "d"): 1.0, ("a", "x"): 1.0, ("x", "d"): 1.0}
    scored = _score_paths(paths, weights, "bfs")
    assert [len(p.nodes) for p in scored] == [3, 4]
    assert all(p.score == len(p.edges) for p in scored)


def test_score_paths_flow_ranking_and_threshold():
    paths = [("a", "b", "c"), ("a", "x", "c")]
    weights = {("a", "b"): 0.9, ("b", "c"): 0.9, ("a", "x"): 0.1, ("x", "c"): 0.1}
    # Equal degrees keep flow == avg_weight; alpha=1/beta=0 means score=avg_weight.
    degree_map = {"a": 1, "b": 1, "c": 1, "x": 1}
    # threshold=0.5 drops the low-weight path (0.11), keeping only 0.99.
    pruned = _score_paths(
        paths, weights, "bfs", degree_map=degree_map, flow_alpha=1.0, flow_beta=0.1, threshold=0.5
    )
    assert len(pruned) == 1 and pruned[0].nodes == ("a", "b", "c")
    # Without a threshold both survive, ranked score-descending.
    ranked = _score_paths(
        paths, weights, "bfs", degree_map=degree_map, flow_alpha=1.0, flow_beta=0.1, threshold=0.0
    )
    assert ranked[0].nodes == ("a", "b", "c")
    assert ranked[0].score > ranked[1].score


# ---- G4/G5 schemas -------------------------------------------------------


def test_relation_schema_classification_multilingual():
    assert classify_relation_type("子公司") == "subsidiary_of"
    assert classify_relation_type("子企業") == "subsidiary_of"
    assert classify_relation_type("자회사") == "subsidiary_of"
    assert classify_relation_type("is_subsidiary_of") == "subsidiary_of"
    assert classify_relation_type("founded_by") == "other"
    assert classify_relation_type("") == "other"


def test_relation_schema_transitive_and_canonical():
    assert is_transitive_relation("subsidiary_of")
    assert is_transitive_relation("part_of")
    assert not is_transitive_relation("other")
    assert is_canonical_relation("depends_on")
    assert not is_canonical_relation("random")
    assert all("aliases" in v for v in RELATION_SCHEMA.values())


def test_entity_schema_classification():
    assert classify_entity_type("organization") == "company"
    assert classify_entity_type("公司") == "company"
    assert classify_entity_type("株式会社") == "company"
    assert classify_entity_type("software_framework") == "other"
    assert all("aliases" in v and "properties" in v for v in ENTITY_SCHEMA.values())


def test_types_compatible_for_transitive():
    assert types_compatible_for_transitive(["other", "other"])
    assert types_compatible_for_transitive(["company", "company"])
    assert not types_compatible_for_transitive(["company", "person"])
    assert types_compatible_for_transitive(["company", "other"])


# ---- G4-e / G5-c transitive expansion -----------------------------------


def test_transitive_edge_and_should_expand():
    assert is_transitive_edge({"relation_type": "subsidiary_of"})
    assert not is_transitive_edge({"relation_type": "other"})
    assert should_expand_transitive(
        {"relation_type": "subsidiary_of"},
        {"entity_type": "company"},
        {"entity_type": "company"},
    )
    assert not should_expand_transitive(
        {"relation_type": "subsidiary_of"},
        {"entity_type": "company"},
        {"entity_type": "person"},
    )


def test_expand_transitive_edges_infers_shortcut():
    sub = {"relation_type": "subsidiary_of", "keywords": "subsidiary_of", "weight": 1.0}
    edges = [("A", "B", sub), ("B", "C", sub)]
    node_types = {"A": "company", "B": "company", "C": "company"}
    expanded = expand_transitive_edges(edges, node_types)
    assert len(expanded) == 3
    inferred = [e for e in expanded if e[2].get("inferred")]
    assert len(inferred) == 1
    assert (inferred[0][0], inferred[0][1]) == ("A", "C")


def test_expand_transitive_edges_other_relation_no_inference():
    other = {"relation_type": "other", "keywords": "founded_by", "weight": 1.0}
    edges = [("A", "B", other), ("B", "C", other)]
    assert len(expand_transitive_edges(edges, {"A": "person", "B": "company", "C": "company"})) == 2


# ---- Episode provenance -------------------------------------------------


def test_episode_helpers():
    eid = episode_id_for("doc-1")
    assert eid == "episode:doc-1"
    assert is_episode_node(eid)
    assert strip_episode_prefix(eid) == "doc-1"
    node = build_episode_node("doc-1", file_path="a.pdf")
    assert node["entity_name"] == eid and node["entity_type"] == "episode"
    edge = mentioned_in_edge(eid, "Acme")
    assert edge["edge_type"] == "mentioned_in" and "Acme" in edge["description"]


# ---- Entity resolution --------------------------------------------------


def test_merge_non_empty_never_erases():
    existing = {"description": "kept", "source_id": "a", "entity_type": "company"}
    new = {"description": "", "source_id": "b", "entity_type": None}
    merged = merge_non_empty_attributes(existing, new)
    assert merged["description"] == "kept"
    assert merged["source_id"] == "b"
    assert merged["entity_type"] == "company"


def test_merge_source_ids_dedupes():
    from graph_rag.constants import GRAPH_FIELD_SEP

    assert merge_source_ids(f"a{GRAPH_FIELD_SEP}b", f"b{GRAPH_FIELD_SEP}c") == (
        f"a{GRAPH_FIELD_SEP}b{GRAPH_FIELD_SEP}c"
    )


def test_shingles_and_jaccard():
    assert shingles("abc") == {"abc"}
    assert shingles("abcd") == {"abc", "bcd"}
    assert jaccard_similarity({"a", "b"}, {"a", "b"}) == 1.0
    assert jaccard_similarity(set(), set()) == 0.0
    assert jaccard_similarity({"a"}, {"b"}) == 0.0


def test_resolve_entities_exact_tier():
    written: dict[str, dict] = {}

    async def get_node(name):
        return {"entity_name": name, "description": "old"} if name == "Acme" else None

    async def upsert_node(name, data):
        written[name] = data

    result = asyncio.run(
        resolve_entities(
            [{"entity_name": "Acme", "description": "new", "source_id": "c1"}],
            get_node=get_node,
            upsert_node=upsert_node,
        )
    )
    assert result == {"Acme": "Acme"}
    assert written["Acme"]["description"] == "new"


def test_resolve_entities_fuzzy_tier_with_episode_edge():
    written: dict[str, dict] = {}
    edges: list[tuple] = []

    async def get_node(name):
        # Exact "AcmeCorp" misses; the canonical "Acme Corp" already exists.
        if name == "Acme Corp":
            return {"entity_name": "Acme Corp", "description": "old"}
        return None

    async def upsert_node(name, data):
        written[name] = data

    async def upsert_edge(src, tgt, data):
        edges.append((src, tgt, data))

    async def fuzzy(name):
        return ["Acme Corp"]

    result = asyncio.run(
        resolve_entities(
            [{"entity_name": "AcmeCorp", "description": "new"}],
            get_node=get_node,
            upsert_node=upsert_node,
            fuzzy_candidates=fuzzy,
            fuzzy_threshold=0.4,  # "AcmeCorp" vs "Acme Corp" jaccard ~0.44
            episode_id="episode:d1",
            upsert_edge=upsert_edge,
        )
    )
    assert "Acme Corp" in written
    assert result == {"AcmeCorp": "Acme Corp"}
    assert any(e[0] == "episode:d1" and e[1] == "Acme Corp" for e in edges)


# ---- Temporal (bitemporal edges) ----------------------------------------


def test_normalize_fact():
    assert normalize_fact("  Acme   acquired  Beta ") == "acme acquired beta"


def test_intervals_overlap():
    a = {"valid_at": "2024-01-01", "invalid_at": "2024-06-01"}
    b = {"valid_at": "2024-03-01", "invalid_at": None}
    assert intervals_overlap(a, b)
    c = {"valid_at": "2024-07-01", "invalid_at": None}
    assert not intervals_overlap(a, c)


def test_apply_invalidation_and_is_valid():
    edge = {"description": "x", "valid_at": "2024-01-01"}
    updated = apply_invalidation(edge, "2024-06-01")
    assert not is_valid(updated)
    assert updated["invalid_at"] == "2024-06-01"
    assert is_valid(edge)  # original untouched


# ---- F2 sidecar ----------------------------------------------------------


def test_sidecar_carries_page_numbers_and_captions():
    dp = {
        "page_idx": 3,
        "sidecar": {
            "type": "table",
            "id": "t1",
            "captions": ["Sales by region"],
            "summary_keyphrases": ["sales"],
        },
    }
    out = normalize_chunk_sidecar(dp)
    assert out["page_numbers"] == [3]
    assert out["captions"] == ["Sales by region"]
    assert out["summary_keyphrases"] == ["sales"]


def test_sidecar_legacy_shape_unchanged():
    dp = {"sidecar": {"type": "block", "id": "b1", "refs": [{"type": "table", "id": "t1"}]}}
    assert normalize_chunk_sidecar(dp) == {
        "type": "block",
        "id": "b1",
        "refs": [{"type": "table", "id": "t1"}],
    }


# ---- F6 embedding validation --------------------------------------------


def test_validate_embedding_vector_rejects_bad():
    assert validate_embedding_vector([1.0, 0.0, 0.0]) is not None
    assert validate_embedding_vector([0.0, 0.0, 0.0]) is None
    assert validate_embedding_vector([float("nan"), 1.0]) is None
    assert validate_embedding_vector([1.0, 0.0], dims=3) is None
    assert validate_embedding_vector([1.0, 0.0, 0.0], dims=3) is not None


# ---- F7 structured VLM schema parsing ------------------------------------


def test_image_schema_parse_and_failopen():
    from graph_rag.raganything.modalprocessors import ImageModalProcessor  # noqa: PLC0415

    parse = ImageModalProcessor.parse_schema_response
    valid = (
        '```json\n{"scene": "a cat", "objects": ["cat", "mat"], '
        '"text_in_image": ["HELLO"], "caption": "a cat on a mat"}\n```'
    )
    caption, entities = parse(None, valid)  # type: ignore[arg-type]
    assert caption == "a cat on a mat"
    assert {e["entity_type"] for e in entities} >= {"object", "text", "scene"}
    # Malformed / non-schema responses fail open to None (caller falls back).
    assert parse(None, "a free text description") is None  # type: ignore[arg-type]
    assert parse(None, '{"detailed_description": "x"}') is None  # type: ignore[arg-type]


# ---- F3 / F5 doc-status digest + TTL -------------------------------------


def test_doc_status_digest_and_expiry(tmp_path):
    from graph_rag import LightRAG  # noqa: PLC0415
    from graph_rag.lightrag_base import DocStatus  # noqa: PLC0415
    from graph_rag.utils import EmbeddingFunc  # noqa: PLC0415

    async def _embed(texts):
        return [[1.0, 0.0, 0.0] for _ in texts]

    async def _llm(*a, **k):
        return ""

    async def scenario():
        rag = LightRAG(
            working_dir=(tmp_path / "store").as_posix(),
            llm_model_func=_llm,
            embedding_func=EmbeddingFunc(embedding_dim=3, max_token_size=128, func=_embed),
            kv_storage="SNKVKVStorage",
            vector_storage="SNKVVectorStorage",
            graph_storage="SNKVGraphStorage",
            doc_status_storage="SNKVDocStatusStorage",
        )
        await rag.initialize_storages()
        store = rag.doc_status
        try:
            empty = await store.integrity_digest()
            assert isinstance(empty, str) and len(empty) == 16
            doc = {
                "content_summary": "x",
                "content_length": 1,
                "file_path": "a.txt",
                "status": DocStatus.PROCESSED.value,
                "created_at": "2024-01-01T00:00:00",
                "updated_at": "2024-01-01T00:00:00",
                "content_hash": "h1",
            }
            await store.upsert({"d1": doc})
            after = await store.integrity_digest()
            assert after != empty
            assert await store.get_expired_docs("2099-01-01") == []
            await store.set_expires_at("d1", "2020-01-01")
            assert await store.get_expired_docs("2099-01-01") == ["d1"]
            await store.set_expires_at("d1", None)
            assert await store.get_expired_docs("2099-01-01") == []
            assert await store.integrity_digest() == after
        finally:
            await rag.finalize_storages()

    asyncio.run(scenario())


# ---- Defaults are no-op --------------------------------------------------


def test_opt_in_defaults_off():
    assert GRAPH_RAG_PATH["path_score_threshold"] == 0.0
    assert GRAPH_RAG_PATH["flow_weight_beta"] == 0.0
    assert GRAPH_RAG_PATH["candidate_multiplier"] == 1.0
    assert GRAPH_RAG_PATH["retrieval_granularity"] == "chunk"
    assert GRAPH_RAG_PATH["entity_type_normalization"] is False
    assert GRAPH_RAG_PATH["relation_temporal_filter"] is False
    assert GRAPH_RAG_PATH["episode_provenance"] is False
    assert GRAPH_RAG_PATH["entity_resolution"] is False
    assert GRAPH_RAG_PATH["rag_retrieval_provenance"] is False
