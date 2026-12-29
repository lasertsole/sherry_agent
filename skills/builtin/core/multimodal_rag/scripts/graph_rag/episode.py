"""Episode provenance helpers (Phase 1).

An *episode* is one unit of ingestion (one document or one indexed turn). It
gives entity/relation assertions a stable provenance anchor. The whole layer is
opt-in via ``GRAPH_RAG_PATH["episode_provenance"]``; with the switch off (the
default) indexing is byte-for-byte unchanged. The helpers here are pure so they
are cheap to test without a live graph store.

Edge relationships use a ``MENTIONED_IN`` marker on the ``edge_type`` field,
matching the storage contract (edges are keyed canonically by endpoints).
"""

from __future__ import annotations

from datetime import UTC, datetime

EPISODE_PREFIX = "episode:"
MENTIONED_IN = "mentioned_in"


def episode_id_for(doc_id: str) -> str:
    """Stable episode node id for a document ingestion unit."""
    return f"{EPISODE_PREFIX}{doc_id}"


def now_iso() -> str:
    """UTC timestamp in seconds precision, consistent across the graph layer."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def build_episode_node(
    doc_id: str,
    *,
    file_path: str = "",
    created_at: str | None = None,
) -> dict[str, str]:
    """Build the node payload stored for an episode."""
    return {
        "entity_name": episode_id_for(doc_id),
        "entity_type": "episode",
        "description": f"Ingestion episode for {file_path or doc_id}",
        "source_id": doc_id,
        "file_path": file_path,
        "created_at": created_at or now_iso(),
    }


def mentioned_in_edge(episode_id: str, entity_name: str) -> dict[str, str]:
    """Build the episode→entity provenance edge payload."""
    return {
        "edge_type": MENTIONED_IN,
        "description": f"{episode_id} mentioned {entity_name}",
        "keywords": MENTIONED_IN,
        "weight": "1.0",
    }


def is_episode_node(node_id: str) -> bool:
    return node_id.startswith(EPISODE_PREFIX)


def strip_episode_prefix(node_id: str) -> str:
    return node_id[len(EPISODE_PREFIX) :] if is_episode_node(node_id) else node_id
