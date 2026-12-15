"""Per-turn identity scope: the loguru scope and the ledger contextvar in lockstep.

Canonical home of ``current_turn_id`` and ``turn_scope``. They live in ``runtime``
so every layer (agent / server / skills) may import them without breaking the
import contracts in ``pyproject.toml`` — notably ``agent`` and ``skills`` must
not import ``server``. ``server.service.stream.trajectory`` re-exports both for
backwards compatibility, so existing imports keep resolving to these same
objects.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
from collections.abc import Iterator

from loguru import logger

__all__ = [
    "clear_stale_turn",
    "current_turn_id",
    "drop_turn_seq",
    "next_turn_seq",
    "turn_scope",
]

#: The turn currently executing in THIS task (contextvar, so a resumed or
#: spawned turn gets its own value without threading a parameter through the
#: generator signatures every caller and test fake would have to accept).
current_turn_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "trajectory_turn_id", default=""
)


@contextlib.contextmanager
def turn_scope(turn_id: str, session_id: str) -> Iterator[None]:
    """Bind one turn's identity for BOTH the log scope and the ledger.

    ``logger.contextualize`` puts turn_id/session_id on every record produced
    inside the scope; the contextvar is what the frame projector reads at the
    stream's yield sites. One scope keeps the two in lockstep — a log line and a
    ledger row for the same event always carry the same turn.
    """
    token = current_turn_id.set(turn_id)
    try:
        with logger.contextualize(turn_id=turn_id, session_id=session_id):
            yield
    finally:
        current_turn_id.reset(token)


# Per-turn event sequence counter. Lives next to the turn identity so that
# non-server producers (e.g. a subagent in ``agent/**``) can drop their counter
# in a ``finally`` without importing ``server`` (forbidden by the import
# contract). ``server.service.stream.trajectory`` and ``dispatch`` re-export
# these, so every existing caller keeps resolving to the same functions.
_TURN_SEQ: dict[str, int] = {}
_TURN_SEQ_LOCK = threading.Lock()


def next_turn_seq(turn_id: str) -> int:
    """The next sequence number for *turn_id* (1-based, process-local)."""
    with _TURN_SEQ_LOCK:
        value = _TURN_SEQ.get(turn_id, 0) + 1
        _TURN_SEQ[turn_id] = value
        return value


def drop_turn_seq(turn_id: str) -> None:
    """Forget a finished turn's counter (the ledger keeps the numbers)."""
    with _TURN_SEQ_LOCK:
        _TURN_SEQ.pop(turn_id, None)


@contextlib.contextmanager
def clear_stale_turn() -> Iterator[str]:
    """Run a deferred callback with the inherited (long-finished) turn cleared.

    ``asyncio.create_task`` / ``call_soon_threadsafe`` capture the registering
    turn's context, so a background watcher or timer that fires hours later
    still logs under the old ``turn_id``. This scope blanks ``turn_id`` (both
    the loguru extra and the ledger contextvar) but keeps ``session_id`` and
    records the original turn as ``origin_turn_id`` for the join. Returns the
    captured originating turn id.
    """
    origin_turn_id = current_turn_id.get()
    token = current_turn_id.set("")
    try:
        with logger.contextualize(turn_id="", origin_turn_id=origin_turn_id):
            yield origin_turn_id
    finally:
        current_turn_id.reset(token)
