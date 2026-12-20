"""Three-tier entity resolution helpers (Phase 2).

Tier 1 exact-name merge, Tier 2 MinHash/LSH-style fuzzy match (character
3-gram Jaccard), Tier 3 LLM dedupe. The pure helpers are storage-agnostic; the
async cascade accepts injected callbacks so it can be unit-tested without a
live graph. All behaviour is opt-in via ``GRAPH_RAG_PATH["entity_resolution"]``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable


def merge_non_empty_attributes(existing: dict, new: dict) -> dict:
    """Overlay: non-empty values in ``new`` win; never erase with None/empty."""
    merged = dict(existing)
    for key, value in new.items():
        if value is not None and value != "" and value != []:
            merged[key] = value
    return merged


def merge_source_ids(existing: str, new: str) -> str:
    """Merge GRAPH_FIELD_SEP-delimited source ids without duplicates."""
    from graph_rag.constants import GRAPH_FIELD_SEP

    parts: list[str] = []
    for raw in (existing, new):
        for part in str(raw or "").split(GRAPH_FIELD_SEP):
            if part and part not in parts:
                parts.append(part)
    return GRAPH_FIELD_SEP.join(parts)


def shingles(text: str, k: int = 3) -> set[str]:
    """Character k-gram shingles used for fuzzy entity matching."""
    normalised = text.strip().lower()
    if len(normalised) < k:
        return {normalised} if normalised else set()
    return {normalised[i : i + k] for i in range(len(normalised) - k + 1)}


def jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


async def resolve_entities(
    nodes_data: list[dict],
    *,
    get_node: Callable[[str], Awaitable[dict | None]],
    upsert_node: Callable[[str, dict], Awaitable[None]],
    fuzzy_candidates: Callable[[str], Awaitable[list[str]]] | None = None,
    llm_dedupe: Callable[[str, list[str], dict], Awaitable[str | None]] | None = None,
    fuzzy_threshold: float = 0.9,
    episode_id: str | None = None,
    upsert_edge: Callable[[str, str, dict], Awaitable[None]] | None = None,
) -> dict[str, str]:
    """Resolve each node through exact → fuzzy → LLM tiers, returning a map
    from original name to the canonical name actually written.

    New entities are written verbatim (no description folding). When an
    ``episode_id`` and ``upsert_edge`` are provided, a MENTIONED_IN edge is
    recorded for every resolved entity (episode provenance).
    """
    uuid_map: dict[str, str] = {}
    for node_data in nodes_data:
        name = str(node_data.get("entity_name", "") or "")
        if not name:
            continue

        existing = await get_node(name)
        if existing is not None:
            merged = merge_non_empty_attributes(existing, node_data)
            merged["source_id"] = merge_source_ids(
                str(existing.get("source_id", "")), str(node_data.get("source_id", ""))
            )
            await upsert_node(name, merged)
            uuid_map[name] = name
            continue

        canonical: str | None = None
        candidates = await fuzzy_candidates(name) if fuzzy_candidates else None
        name_shingles = shingles(name)
        for candidate in candidates or []:
            if jaccard_similarity(name_shingles, shingles(candidate)) >= fuzzy_threshold:
                canonical = candidate
                break

        if canonical is None and candidates and llm_dedupe:
            decision = await llm_dedupe(name, candidates, node_data)
            if decision and decision != "-1":
                canonical = decision

        if canonical is not None:
            existing = await get_node(canonical)
            merged = merge_non_empty_attributes(existing or {}, node_data)
            await upsert_node(canonical, merged)
            uuid_map[name] = canonical
        else:
            await upsert_node(name, node_data)
            uuid_map[name] = name

        if episode_id and upsert_edge:
            from graph_rag.episode import mentioned_in_edge

            await upsert_edge(
                episode_id, uuid_map[name], mentioned_in_edge(episode_id, uuid_map[name])
            )

    return uuid_map
