# GraphRAG Path Query

The `multimodal_rag` skill's LightRAG engine retrieves entities and relations by
vector similarity, then leaves the multi-hop join to the LLM. This page records
the explicit path layer added on top of that recall, the retrieval-threshold
tuning that shipped with it, and the sparse-recall conclusion that closed the
question (with the measured before/after numbers).

## Tenant-scoped storage

`LightRAG` and `RAGAnything` resolve their working directory through
`runtime/session/tenant.py`: `default` keeps `SRC_DIR/rag/store`, while other
tenants get `SRC_DIR/rag/<tenant>/store` plus a tenant-scoped `output/`
directory. The tenant comes from `SHERRY_TENANT` in a fleet cell, is bound to
the session as `StateKey.TENANT_ID`, and is validated before any path is built;
`query`, `folder_index` and `file_index` also accept an explicit `tenant`
argument for shared-process callers. There is no CLI `--tenant` flag — the
skill examples call `asyncio.run(...)` directly.

## The gap

`graph_rag` had no path algorithm: `query_nodes_by_vector` and the
relation recall each run one vector search (`top_k=40` by default) and return.
A bridge entity outside the top-k makes a relationship question unanswerable by
traversal even when the graph contains the chain, so "multi-hop" was a
probabilistic outcome of the LLM reasoning over a candidate set.

The entity vectors are dense-only (`BGE-M3`, 1024 dimensions). There is no
sparse channel and no BM25 fallback in the in-package engine.

## The path layer

`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py` is
skill-owned (the LightRAG side only gains a dispatch hook in `operate.py`):

- **Endpoint resolution** — three passes in cost order: exact graph node name →
  graph-label containment (`Kepler-7 launch pad` → `Kepler-7 Launch Pad`) →
  entity-vector recall keyed by `compute_mdhash_id(..., prefix="ent-")`.
- **BFS** — all simple paths between the resolved endpoints up to
  `max_depth=3` hops, ordered by `(hops, -average edge weight)` and capped at
  `top_k_paths=10`. A path never repeats a node; a global `max_visit_nodes`
  budget and a per-layer `max_frontier` cap bound the work on dense graphs.
- **Beam fallback** — only when BFS finds nothing: a bidirectional,
  embedding-guided beam (`beam_width=5`, `beam_max_hops=5`) scores each
  neighbour by cosine similarity to the opposite endpoint plus
  `0.2 × edge weight`, and stops at the first meeting node. Its vectors come
  from `SNKVVectorStorage.get_vectors_by_ids`.
- **Formatting** — the LLM prompt receives the explicit chain plus each node's
  and edge's description and the source chunks of the traversed edges; the
  structured payload (`entities` / `relationships` / `chunks` / `references`)
  merges into the normal recall data with a `path_info` metadata block.

Two entry points use it:

- `mode="path"` runs the search exclusively and falls back to `hybrid` recall
  when no path exists, so the mode never answers with an empty context.
- `mix` / `hybrid` questions that read as relationship-shaped (English,
  Chinese, Japanese and Korean patterns; `is_relationship_query`) automatically
  merge a path section into their context.

Every number lives in `config/features/agent_side/graph_rag_path.py::GRAPH_RAG_PATH`.

## Retrieval thresholds

The LightRAG defaults admitted near-unrelated candidates: `TOP_K=40`,
`CHUNK_TOP_K=20`, `COSINE_THRESHOLD=0.2`, and `MIN_RERANK_SCORE` off. The tuned
defaults are `TOP_K=20`, `CHUNK_TOP_K=12`, `COSINE_THRESHOLD=0.4` and
`MIN_RERANK_SCORE=0.5`, plus the graph size caps
`MAX_SOURCE_IDS_PER_ENTITY=50`, `MAX_SOURCE_IDS_PER_RELATION=50`,
`SOURCE_IDS_LIMIT_METHOD=FIFO` and `RELATED_CHUNK_NUMBER=5`.

They are installed in `graph_rag/__init__.py`, **before** the vendored modules
is imported: `QueryParam` and the LightRAG dataclass read environment variables
into class-level defaults at import time, so the old placement in `base.py`
(after its own LightRAG import) silently never took effect.

## FTS5 hybrid entity retrieval

`entities_vdb` now has an optional SQLite FTS5 shadow index
(`graph_rag/fts_shadow_index.py`). Short identifiers such as `_strip_bom`,
function names and file names are exact-match problems, so FTS5 keyword recall
is merged with the existing vector cosine score. `relationships_vdb` and
`chunks_vdb` deliberately stay pure vector: their prose benefits from semantic
similarity.

The index mirrors `entity_name`, `content` and `keywords` into two FTS5 tables
(`unicode61` for ASCII identifiers, `trigram` for CJK/substring queries) and is
kept in sync inside `SNKVVectorStorage.upsert()` / `delete()`. Retrieval is
opt-in via `GRAPH_RAG_PATH["fts_hybrid_enabled"]` (default `false`); weights are
`fts_hybrid_weight=0.4` and `fts_hybrid_vec_weight=0.6`. When FTS finds nothing
the result falls back to the unmodified vector ranking. Merged hits retain the
vector metadata (`entity_name`, `content`, `source_id`) that downstream
`_get_node_data` reads.

Two related cleanups shipped with it:

- `QueryParam.mode` no longer accepts `bypass` (and now rejects unknown modes
  at runtime); the dead dispatch branches in `lightrag.py` are gone.
- The old `vendored_lightrag/` and `vendored_raganything/` trees were merged
  into `graph_rag/`: LightRAG sits at the package root (base classes in
  `lightrag_base.py`, Sherry adapter in `sherry_adapter.py`) and RAG-Anything
  under `raganything/`. The bare `lightrag` / `raganything` `sys.modules`
  aliases still resolve to the in-package copies.

## Sparse recall: why it is not implemented

The sparse half of the plan is blocked by the embedding layer.
`models/embed_model/text/core.py::CustomEmbedding` produces one dense vector —
locally through llama.cpp `create_embedding`, remotely through an
OpenAI-compatible `/embeddings` endpoint. `SNKVVectorStorage` keeps a single
HNSW cosine index, and `EmbeddingFunc` returns one `ndarray`. BGE-M3's native
sparse output would require `FlagEmbedding` (PyTorch plus several hundred MiB)
or a sparse-capable endpoint; both are rejected for the desktop bundle. Rare
ID/version-string recall is covered by the FTS5 shadow index above; a native
dual sparse index remains out of scope.

The local/remote choice is a construction-time Strategy: `build_embed_model`
injects `_LocalEmbeddingBackend` or `_RemoteEmbeddingBackend`, and the facade
only delegates (2026-11-09 audit M2). The reranker uses the same shape
(`_LocalGgufBackend` / `_CloudBackend` in `models/reranker_model`, audit H5).

The local/remote choice is a construction-time Strategy: `build_embed_model`
injects `_LocalEmbeddingBackend` or `_RemoteEmbeddingBackend`, and the facade
only delegates (2026-11-09 audit M2). The reranker uses the same shape
(`_LocalGgufBackend` / `_CloudBackend` in `models/reranker_model`, audit H5).

## Optional embedding and degradation

`build_embed_model` stays strict. `try_build_embed_model()` wraps it, returns `None` when the remote config is missing or the backend is unavailable, and records the reason in `last_embed_error()`. Consumers choose how to degrade: the RAG adapter fails fast with `EmbeddingUnavailableError` before opening storages, context-engine message/memory indexing skips the semantic path while FTS recall stays available, and RAG eval drops `AnswerRelevancy` / `ContextPrecision` and reports `embedding_available` plus `skipped_metrics`. Callers with a known-good configuration still use the strict factory.

Coverage: `tests/models/test_embed_model.py`, `tests/models/test_embed_degradation.py`, and `evals/graph_rag/metric_policy.py`.

## Optional retrieval and provenance enhancements

All GraphRAG enhancements are **opt-in** via `GRAPH_RAG_PATH` in
`config/features/agent_side/graph_rag_path.py`; every switch defaults to its
original behaviour, so indexing and queries are unchanged unless you enable
one explicitly.

| Config key | Default | Effect when enabled |
| :--------- | :------ | :------------------ |
| `path_score_threshold` / `flow_weight_alpha` / `flow_weight_beta` | `0.0` / `0.8` / `0.0` | G1: absolute path pruning and 1/degree flow-weight scoring (default keeps shortest-path ranking). |
| `candidate_multiplier` | `1.0` | F1: over-fetch `top_k × multiplier` chunks before rerank, then trim back to `chunk_top_k`. |
| `retrieval_granularity` | `"chunk"` | G3: `"auto"` prefers entity-summary context and falls back to chunks. |
| `entity_type_normalization` | `False` | G5: rewrite entity types to canonical schema names (`company`/`person`/`product`/`location`); FTS and vectors never read this field. |
| `relation_temporal_filter` | `False` | Phase 3: hide edges marked `invalid_at` from non-history queries. |
| `episode_provenance` / `entity_resolution` | `False` | Episode nodes + `MENTIONED_IN` edges and three-tier (exact/fuzzy/LLM) entity dedupe. |
| `rag_retrieval_provenance` | `False` | F4: emit a `rag_retrieval` trajectory event with recalled source ids. |

Always-on but inert additions: `relation_type` is classified into
`RELATION_SCHEMA` on extraction while `keywords` stays verbatim (FTS/vector
search unaffected), chunk sidecars may carry `page_numbers`/`captions`/`
summary_keyphrases`, and `validate_embedding_vector()` rejects non-finite,
zero or wrong-dimension vectors before HNSW upsert. `integrity_digest()` and
retention `expires_at`/`get_expired_docs()` are available on the doc-status
store; `transitive.py` and `temporal.py` expose schema-driven transitive
expansion and bitemporal helpers for callers that opt in. Coverage:
`tests/skills/builtin/core/multimodal_rag/test_rag_enhancements.py`.

## Measured effect

`evals/graph_rag/multihop_bench.py` indexes a 20-document corpus with
look-alike distractors (102 nodes / 106 edges) and scores six questions:
four relationship questions whose shortest chain is 2-5 hops, plus two
single-hop controls. Both runs query the SAME index.

| Metric (multi-hop questions) | Before, `mix` | After, `mix` | After, `mode="path"` |
| :--------------------------- | :------------ | :----------- | :------------------- |
| Context bridge recall        | 1.000         | 1.000        | 1.000                |
| Answer bridge recall         | 0.875         | 1.000        | 1.000                |
| Answers with all bridges     | 0.750         | 1.000        | 1.000                |
| Total context characters     | 155,720       | 87,351       | 23,834               |
| Single-hop control accuracy  | 1.000         | 1.000        | 1.000                |

Context size falls by `44%` for `mix` and `85%` for `mode="path"` while the
answer bridge recall rises from `0.875` to `1.000`. Path latency on the same
graph is `2-13 ms` per query (BFS `2-5 ms`, beam `11-13 ms`), far inside the
`500 ms` BFS and `2 s` beam targets. The beam found the 4- and 5-hop chains the
3-hop BFS could not, which is why it ships enabled as a fallback.

The single-hop RAGAS suite (`evals/results/graph_rag/20261019_233415`) kept
faithfulness, context recall and context precision at `1.000`; its answer
relevancy read `0.916`, against `0.963` and `0.934` in two pre-change runs —
inside the run-to-run spread, with the correctness metrics unchanged.

Verdict: better than the pre-change pipeline, so both GraphRAG plan documents
were retired.

## Tests

```bash
uv run --no-sync pytest tests/skills/builtin/core/multimodal_rag/test_path_search.py \
  tests/skills/builtin/core/multimodal_rag/test_path_query_integration.py \
  tests/skills/builtin/core/multimodal_rag/test_fts_hybrid.py -q
uv run --no-sync python evals/graph_rag/multihop_bench.py --modes mix,path
uv run --group evals python evals/evals.py graph_rag
```

The unit file pins the hop guarantee, cycle safety, the path cap, label and
vector endpoint resolution and the beam fallback; the integration file runs
`mode="path"` and the `mix` auto-merge against real SNKV storages without an
LLM call. The RAGAS suite remains the single-hop answer-quality regression gate.
