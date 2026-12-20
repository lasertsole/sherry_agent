"""Pure helpers for validating embedding vectors before they enter storage."""

from __future__ import annotations

import numpy as np


def validate_embedding_vector(
    vector: object,
    dims: int | None = None,
) -> np.ndarray | None:
    """Return a float32 vector, or ``None`` when it is unsafe to index.

    Rejects non-finite values, zero vectors and (when ``dims`` is given) a
    dimension mismatch. A rejected vector would otherwise poison the HNSW
    index and every future similarity search over that namespace.
    """
    try:
        arr = np.asarray(vector, dtype=np.float32)
    except (TypeError, ValueError):
        return None
    if arr.ndim != 1 or arr.size == 0:
        return None
    if not np.all(np.isfinite(arr)):
        return None
    if not np.any(arr != 0):
        return None
    if dims is not None and arr.size != dims:
        return None
    return arr
