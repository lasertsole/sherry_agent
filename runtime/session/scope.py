"""Shared session-scoped state holder for middleware/tool module registries.

Design audit D9: ~80 module-level ``{session_id: state}`` mappings were spread
across middlewares and tools, each inventing its own pruning path (or none, as
in B30/B31), so session teardown had to enumerate every module by hand and a
missed module leaked one entry per session for the lifetime of the server.

:class:`SessionScope` is a dict-compatible holder that:

* keeps existing ``dict[str, T]`` call sites working unchanged (so tests that
  replace a module's mapping with ``{}`` stay valid);
* carries a uniform reentrant ``lock`` (``scope.lock`` / ``scope.guarded()``) for
  modules that need a shared per-holder lock instead of inventing their own
  ``_LOCKS_GUARD``;
* registers itself under a stable name so :func:`clear_session_scopes` (called
  by :func:`runtime.session.core.clear_all_register_sessions`) can tear down
  every holder for one session in one place.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from loguru import logger

__all__ = [
    "SessionScope",
    "clear_session_scopes",
    "get_session_scope",
    "registered_session_scopes",
    "set_session_scope",
]

_SCOPES_GUARD = threading.RLock()
_SCOPES: dict[str, SessionScope[Any]] = {}


class SessionScope[T](dict[str, T]):
    """A registered ``{session_id: state}`` mapping with a uniform lock seam.

    Inherits ``dict`` so every existing ``.get`` / ``.setdefault`` / ``.pop`` /
    ``[]`` call site (and index-based tests) keeps working; registration is the
    only additional behaviour.
    """

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self.lock = threading.RLock()
        with _SCOPES_GUARD:
            _SCOPES[name] = self

    def clear_session(self, session_id: str) -> bool:
        """Drop one session's entry; return whether it existed."""
        with self.lock:
            return self.pop(session_id, None) is not None

    @contextmanager
    def guarded(self) -> Iterator[None]:
        """Enter the holder's reentrant lock (uniform locking seam)."""
        with self.lock:
            yield

    def __repr__(self) -> str:
        return f"SessionScope({self.name!r}, {len(self)} session(s))"


def registered_session_scopes() -> dict[str, SessionScope[Any]]:
    """Snapshot of registered holders (a copy — callers must not mutate it)."""
    with _SCOPES_GUARD:
        return dict(_SCOPES)


def get_session_scope(name: str) -> SessionScope[Any] | None:
    """Look up one registered holder by name, or ``None``."""
    with _SCOPES_GUARD:
        return _SCOPES.get(name)


def set_session_scope(name: str, scope: SessionScope[Any] | None) -> None:
    """Replace or unregister a holder (DI seam for isolated tests)."""
    with _SCOPES_GUARD:
        if scope is None:
            _SCOPES.pop(name, None)
        else:
            _SCOPES[name] = scope


def clear_session_scopes(session_id: str) -> dict[str, bool]:
    """Tear down one session across every registered holder, fail-open per holder.

    Returns ``{scope_name: removed}`` so callers/tests can inspect the sweep.
    """
    result: dict[str, bool] = {}
    for name, scope in registered_session_scopes().items():
        try:
            result[name] = scope.clear_session(session_id)
        except Exception:  # noqa: BLE001 - one broken holder must not block teardown
            logger.warning(f"Failed to clear SessionScope {name!r} for {session_id}")
            result[name] = False
    return result
