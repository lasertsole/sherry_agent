"""Schema-driven transitive relation expansion (G4/G5).

A deterministic relation (``subsidiary_of``, ``part_of`` …) can be expanded
through a chain of same-typed entities to materialise an inferred edge. This
module deliberately does NOT mutate the existing BFS path enumeration: callers
opt in by calling :func:`expand_transitive_edges` on edge data they already
hold. With the schema absent or ``relation_type="other"`` nothing expands, so
the default graph query output is unchanged.
"""

from __future__ import annotations

from typing import Any

from graph_rag.schema import (
    is_transitive_relation,
    types_compatible_for_transitive,
)


def is_transitive_edge(edge_data: dict[str, Any]) -> bool:
    """Look up RELATION_SCHEMA via the new relation_type field (never keywords)."""
    return is_transitive_relation(str(edge_data.get("relation_type", "other")))


def should_expand_transitive(
    edge_data: dict[str, Any],
    src_node: dict[str, Any] | None,
    tgt_node: dict[str, Any] | None,
) -> bool:
    """Transitive relation AND compatible canonical entity types."""
    if not is_transitive_edge(edge_data):
        return False
    src_type = str((src_node or {}).get("entity_type", "other"))
    tgt_type = str((tgt_node or {}).get("entity_type", "other"))
    return types_compatible_for_transitive([src_type, tgt_type])


def expand_transitive_edges(
    edges: list[tuple[str, str, dict[str, Any]]],
    node_types: dict[str, str],
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return original edges plus inferred ``inferred=True`` shortcuts.

    Only chains ``A-(t)->B-(t)->C`` where both hops are transitive and the
    endpoint types are compatible yield an ``A->C`` inferred edge. Existing
    edges are never removed or altered, so callers that ignore inferred edges
    see exactly the original result set.
    """
    adjacency: dict[str, list[str]] = {}
    edge_meta: dict[tuple[str, str], dict[str, Any]] = {}
    for src, tgt, data in edges:
        if should_expand_transitive(
            data,
            {"entity_type": node_types.get(src, "other")},
            {"entity_type": node_types.get(tgt, "other")},
        ):
            adjacency.setdefault(src, []).append(tgt)
            edge_meta[(src, tgt)] = data

    inferred: list[tuple[str, str, dict[str, Any]]] = []
    original_pairs = {(s, t) for s, t, _ in edges}
    for mid, targets in adjacency.items():
        for target in targets:
            for src, mids in adjacency.items():
                if mid not in mids or src == target:
                    continue
                if (src, target) in original_pairs:
                    continue
                src_type = node_types.get(src, "other")
                tgt_type = node_types.get(target, "other")
                if not types_compatible_for_transitive([src_type, tgt_type]):
                    continue
                inferred.append(
                    (
                        src,
                        target,
                        {
                            "description": f"inferred transitive relation via {mid}",
                            "keywords": str(edge_meta.get((src, mid), {}).get("keywords", "")),
                            "relation_type": str(
                                edge_meta.get((src, mid), {}).get("relation_type", "")
                            ),
                            "inferred": True,
                            "weight": 1.0,
                        },
                    )
                )
    return edges + inferred
