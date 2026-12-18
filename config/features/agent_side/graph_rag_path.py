"""GraphRAG multi-hop path-query configuration.

The vendored LightRAG retrieves entities and relations by vector similarity
only; it has no path algorithm, so a relationship question whose bridge entity
never joins the top-k recall cannot be joined by traversal. ``path_search`` adds
explicit BFS (a 2-3 hop guarantee) and an embedding-guided beam fallback for
longer chains.

``relationship_patterns`` decides when ``mix``/``hybrid`` queries auto-merge a
path section; an explicit ``mode="path"`` query always runs the search.
"""

from typing import TypedDict


class GraphRagPathConfig(TypedDict):
    """Tuneables for the GraphRAG explicit-path query layer."""

    enabled: bool
    """Master switch; off = ``path`` mode behaves like ``mix``."""
    auto_merge: bool
    """Merge path evidence into ``mix``/``hybrid`` relationship queries."""
    relationship_patterns: tuple[str, ...]
    """Case-insensitive regexes that mark a query as relationship-shaped."""
    max_depth: int
    """BFS hop ceiling (the plan's 2-3 hop guarantee)."""
    top_k_paths: int
    """Paths kept after scoring across all endpoint pairs."""
    endpoint_top_k: int
    """Vector candidates resolved per extracted keyword."""
    max_endpoints: int
    """Distinct endpoint candidates considered per query."""
    max_keywords: int
    """Extracted keywords considered for endpoint resolution."""
    max_visit_nodes: int
    """BFS expansion budget (paths visited) before the search truncates."""
    max_frontier: int
    """BFS frontier cap after each layer."""
    beam_enabled: bool
    """Run the embedding-guided beam fallback when BFS finds nothing."""
    beam_width: int
    """Candidates kept per beam per hop."""
    beam_max_hops: int
    """Total path-length ceiling for the beam fallback."""
    beam_edge_weight: float
    """Weight of the average edge weight in a beam candidate's score."""
    max_evidence_chunks: int
    """Source chunks quoted under the path section."""
    fts_hybrid_enabled: bool
    """Master switch for FTS5+vector hybrid entity retrieval. Off = pure vector."""
    fts_hybrid_weight: float
    """FTS5 reciprocal-rank weight in the merged entity score."""
    fts_hybrid_vec_weight: float
    """Vector cosine weight in the merged entity score."""
    path_score_threshold: float
    """G1: drop paths scoring below this absolute value. 0 = keep all (default)."""
    flow_weight_alpha: float
    """G1: weight of the average edge weight in the final path score."""
    flow_weight_beta: float
    """G1: weight of the 1/degree flow score. 0 = original hop-based scoring."""
    candidate_multiplier: float
    """F1: over-fetch factor applied to top_k before rerank. 1.0 = no change."""
    retrieval_granularity: str
    """G3: 'auto' tries entity summaries then falls back to chunks (default)."""
    entity_type_normalization: bool
    """G5: rewrite entity_type to canonical schema names. Off = keep LLM raw (default)."""
    relation_temporal_filter: bool
    """Phase 3: drop invalidated edges at query time. Off = keep all (default)."""
    episode_provenance: bool
    """Episode Phase 1: record episode nodes + MENTIONED_IN edges. Off (default)."""
    entity_resolution: bool
    """Phase 2: three-tier entity dedupe on merge. Off = original merge (default)."""
    rag_retrieval_provenance: bool
    """F4: emit rag_retrieval trajectory events on query. Off (default)."""


GRAPH_RAG_PATH: GraphRagPathConfig = {
    "enabled": True,
    "auto_merge": True,
    "relationship_patterns": (
        r"\brelationship\b",
        r"\brelated\b",
        r"\bconnect(?:ed|ion)?\b",
        r"\blinked?\b",
        r"\bbetween\b.*\band\b",
        r"关系",
        r"联系",
        r"关联",
        r"之间",
        r"関係",
        r"つながり",
        r"関連",
        r"관계",
        r"연결",
        r"관련",
    ),
    "max_depth": 3,
    "top_k_paths": 10,
    "endpoint_top_k": 3,
    "max_endpoints": 4,
    "max_keywords": 6,
    "max_visit_nodes": 2_000,
    "max_frontier": 400,
    "beam_enabled": True,
    "beam_width": 5,
    "beam_max_hops": 5,
    "beam_edge_weight": 0.2,
    "max_evidence_chunks": 12,
    "fts_hybrid_enabled": False,
    "fts_hybrid_weight": 0.4,
    "fts_hybrid_vec_weight": 0.6,
    # G1 path scoring: defaults preserve the original shortest-path behaviour.
    "path_score_threshold": 0.0,
    "flow_weight_alpha": 0.8,
    "flow_weight_beta": 0.0,  # 0 = no flow normalisation (original score stays)
    # F1 over-fetch / G3 granularity: 1.0 and chunk keep original recall.
    "candidate_multiplier": 1.0,
    "retrieval_granularity": "chunk",
    # G5 / Phase 3: opt-in so existing indexes and queries are unchanged.
    "entity_type_normalization": False,
    "relation_temporal_filter": False,
    "episode_provenance": False,
    "entity_resolution": False,
    "rag_retrieval_provenance": False,
}
