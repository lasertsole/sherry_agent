"""Retention TTL sweeper + episode cascade purge (Phase 4 / F5).

Opt-in helpers for expiring documents and cascading their provenance. The
sweeper never runs unless a caller explicitly invokes it with a storage that
implements the documented methods. Nothing here changes the default index or
query behaviour.
"""

from __future__ import annotations

from typing import Any

from graph_rag.episode import episode_id_for
from graph_rag.temporal import apply_invalidation


async def purge_episode(
    graph_storage: Any,
    doc_id: str,
    *,
    invalid_at: str,
) -> int:
    """Drop an episode node and invalidate the edges that cite it.

    Returns the number of edges touched. Storage methods are probed with
    ``getattr`` so alternative graph backends that do not track provenance are
    simply skipped (fail-open).
    """
    episode_id = episode_id_for(doc_id)
    touched = 0

    get_node = getattr(graph_storage, "get_node", None)
    upsert_edge = getattr(graph_storage, "upsert_edge", None)
    delete_node = getattr(graph_storage, "delete_node", None)

    node = await get_node(episode_id) if get_node else None
    if node is None:
        return 0

    # Invalidate edges whose ``episodes`` list cites this episode.
    edges_iter = getattr(graph_storage, "get_edges", None)
    if edges_iter and upsert_edge:
        edges = await edges_iter()
        iterable = edges.values() if isinstance(edges, dict) else edges
        for edge in iterable:
            episodes = str(edge.get("episodes", "") or "")
            if episode_id not in episodes.split(","):
                continue
            remaining = [e for e in episodes.split(",") if e and e != episode_id]
            edge["episodes"] = ",".join(remaining)
            edge = apply_invalidation(edge, invalid_at)
            await upsert_edge(edge.get("src_id", ""), edge.get("tgt_id", ""), edge)
            touched += 1

    if delete_node:
        try:
            await delete_node(episode_id)
        except Exception:
            pass
    return touched


async def sweep_expired_docs(
    doc_status_storage: Any,
    graph_storage: Any,
    *,
    now: str,
) -> list[str]:
    """Purge every doc whose ``expires_at`` has passed; return purged ids."""
    get_expired = getattr(doc_status_storage, "get_expired_docs", None)
    if get_expired is None:
        return []
    expired = await get_expired(now)
    purged: list[str] = []
    for doc_id in expired:
        await purge_episode(graph_storage, doc_id, invalid_at=now)
        purged.append(doc_id)
    return purged
