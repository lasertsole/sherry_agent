"""Per-query result cache, invalidated when the symbol index version moves."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from ..indexer import IndexResult

if TYPE_CHECKING:
    from .core import CodeQuery

_CACHE_MISS = object()
_CACHE_MAX = 256


def _cached_query(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Cache one public query until the index version moves.

    The wrapper refreshes the index FIRST (the shadow fast path is cheap), so a
    user editing in an external IDE still invalidates the cache through the
    indexer's generation counter — even though the shadow HEAD is unchanged.
    """
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(self: CodeQuery, *args: Any, **kwargs: Any) -> Any:
        try:
            bound = signature.bind(self, *args, **kwargs)
            bound.apply_defaults()
            root = bound.arguments.get("root")
            if root is None:
                return fn(self, *args, **kwargs)
            key = (
                fn.__name__,
                str(root),
                tuple(
                    (name, repr(value))
                    for name, value in sorted(bound.arguments.items())
                    if name not in {"self", "root"}
                ),
            )
        except Exception:  # noqa: BLE001 - any introspection doubt = no cache
            return fn(self, *args, **kwargs)

        index_result: IndexResult | None = None
        try:
            index_result = self._ensure_index(root)
        except Exception as exc:  # noqa: BLE001, S110 - the query itself surfaces the failure
            logger.warning(
                "code-intel index build failed for {}; query running UNINDEXED: {}", root, exc
            )
        version = (
            (index_result.shadow_head, self._indexer.generation)
            if index_result is not None and index_result.shadow_head
            else None
        )
        cached = self._cache_get(key, version)
        if cached is not _CACHE_MISS:
            return cached
        value = fn(self, *args, **kwargs)
        self._cache_put(key, value, version)
        return value

    return wrapper
