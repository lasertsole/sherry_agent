"""Eval-side in-memory ledger of agent-side trajectory events.

`RECORD_TRAJECTORY_EVENT` is the agent-side producer hook used by gates,
compaction, guardrails, PTC/LDW experience events and the grep nudge. The server
assembly normally registers the SQLite recorder; an eval process may not have
that assembly, and events emitted OUTSIDE a turn scope (the forced extraction
pass) are dropped by the store recorder's empty-turn guard.

The eval wraps the existing recorder: the store still receives everything it
would have received, and this ledger receives EVERY event regardless of turn
scope, keyed by session id. The report's diagnostics analyzer reads it.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from loguru import logger

from runtime import hooks


class EventLedger:
    """Per-session list of ``{ts, kind, payload}`` events."""

    def __init__(self) -> None:
        self._events: dict[str, list[dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def record(self, session_id: str, kind: str, payload: dict[str, Any]) -> None:
        """Append one event (fail-open for callers; bounded payload copy)."""
        entry = {
            "ts": time.time(),
            "kind": str(kind or ""),
            "payload": dict(payload or {}),
        }
        with self._lock:
            self._events.setdefault(str(session_id or ""), []).append(entry)

    def snapshot(self, session_id: str) -> list[dict[str, Any]]:
        """A copy of one session's events."""
        with self._lock:
            return list(self._events.get(str(session_id or ""), ()))

    def clear(self, session_ids: list[str] | tuple[str, ...]) -> None:
        """Drop the events for the given sessions."""
        with self._lock:
            for session_id in session_ids:
                self._events.pop(str(session_id or ""), None)

    def sessions(self) -> list[str]:
        """Every session id with at least one event."""
        with self._lock:
            return list(self._events)


_ACTIVE: EventLedger | None = None
_previous_recorder: Any = None
_original_installed = False


def install(ledger: EventLedger) -> EventLedger:
    """Register *ledger* as a wrapper around the trajectory recorder."""
    global _ACTIVE, _previous_recorder, _original_installed
    # Capture what was registered BEFORE installing the server recorder, then
    # chain BOTH: the store (product behaviour) and any earlier observer (tests,
    # a previous suite).
    prior = hooks.resolve(hooks.RECORD_TRAJECTORY_EVENT)
    store = None
    try:
        from server.service.stream.trajectory import install_trajectory_hooks

        install_trajectory_hooks()
        store = hooks.resolve(hooks.RECORD_TRAJECTORY_EVENT)
        _original_installed = True
    except Exception:  # noqa: BLE001 - no server module: ledger-only is fine
        _original_installed = False
    if _ACTIVE is None:
        _previous_recorder = prior
    _ACTIVE = ledger
    chained = [recorder for recorder in dict.fromkeys((store, prior)) if recorder is not None]

    def _combined(session_id: str, kind: str, payload: dict[str, Any]) -> None:
        ledger.record(session_id, kind, payload)
        for recorder in chained:
            try:
                recorder(session_id, kind, payload)
            except Exception:  # noqa: BLE001 - store write is the server's concern
                logger.debug("event ledger: chained recorder failed", exc_info=True)

    hooks.register(hooks.RECORD_TRAJECTORY_EVENT, _combined)
    return ledger


def uninstall() -> None:
    """Restore the previous recorder (or remove ours)."""
    global _ACTIVE, _previous_recorder, _original_installed
    if _previous_recorder is not None:
        hooks.register(hooks.RECORD_TRAJECTORY_EVENT, _previous_recorder)
    else:
        hooks.unregister(hooks.RECORD_TRAJECTORY_EVENT)
    _previous_recorder = None
    _original_installed = False
    _ACTIVE = None


def current() -> EventLedger | None:
    """The ledger installed for this process, if any."""
    return _ACTIVE


__all__ = ["EventLedger", "current", "install", "uninstall"]
