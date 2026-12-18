"""Bitemporal edge helpers for contradiction detection (Phase 3).

Pure, storage-agnostic helpers used when an ingestion asserts a fact that may
contradict an existing edge. ``apply_invalidation`` marks the superseded edge
with ``invalid_at``/``expired_at``; query-time filtering (opt-in) hides such
edges. Nothing here mutates storage directly.
"""

from __future__ import annotations

import re
from typing import Any


def normalize_fact(text: str) -> str:
    """Canonical form of an edge description for exact-duplicate detection."""
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def parse_instant(value: str | None) -> str | None:
    """Return a normalised ISO instant or None (open interval)."""
    return value or None


def intervals_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two validity intervals overlap (open ends extend to +/- inf)."""
    a_from, a_to = parse_instant(a.get("valid_at")), parse_instant(a.get("invalid_at"))
    b_from, b_to = parse_instant(b.get("valid_at")), parse_instant(b.get("invalid_at"))
    # Overlap iff a_from < b_to and b_from < a_to, treating None as unbounded.
    if a_to is not None and b_from is not None and a_to <= b_from:
        return False
    if b_to is not None and a_from is not None and b_to <= a_from:
        return False
    return True


def apply_invalidation(
    old_edge: dict[str, Any],
    invalid_at: str,
    expired_at: str | None = None,
) -> dict[str, Any]:
    """Return a copy of ``old_edge`` marked as superseded at ``invalid_at``."""
    updated = dict(old_edge)
    updated["invalid_at"] = invalid_at
    updated["expired_at"] = expired_at or invalid_at
    return updated


def is_valid(edge: dict[str, Any]) -> bool:
    """An edge is current when it has no invalid_at (missing = current)."""
    return edge.get("invalid_at") is None
