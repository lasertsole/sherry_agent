"""Team-identity log scope for host-side turns.

The team name is bound to a session as ``StateKey.TEAM_ID`` and survives in the
durable register, but turn logs had no ``team_id`` extra — so logs from the
same team across sessions could not be filtered together. This module provides
a mem-only context manager for the three turn entries and a boot-time primer
that restores bindings after a restart.

Both readers fail open: identity is advisory and must never break a turn.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

__all__ = ["prime_team_ids_into_mem", "team_log_scope"]


@contextlib.contextmanager
def team_log_scope(session_id: str) -> Iterator[None]:
    """Bind the session's team name to every log record inside the scope.

    Reads the mem tier only: the durable register is warmed once at boot by
    :func:`prime_team_ids_into_mem`. An unbound or malformed value is a no-op,
    so existing unbound sessions keep their current log shape.
    """
    from runtime import StateKey, state_register_mem

    try:
        team_id = state_register_mem.get_state(session_id, StateKey.TEAM_ID, None)
    except Exception:  # noqa: BLE001 - advisory identity, never blocks a turn
        team_id = None
    if not isinstance(team_id, str) or not team_id:
        yield
        return
    from loguru import logger

    with logger.contextualize(team_id=team_id):
        yield


def prime_team_ids_into_mem() -> int:
    """Warm the mem tier with every persisted team binding (called once at boot).

    :returns: How many bindings were restored. Failures are swallowed — a
    broken mirror must not stop the boot; those sessions simply log without a
    ``team_id`` until their next bind.
    """
    from runtime import StateKey, state_register_db, state_register_mem

    warmed = 0
    try:
        for session_id in state_register_db.get_all_session_ids():
            if state_register_mem.get_state(session_id, StateKey.TEAM_ID, None):
                continue
            team_id = state_register_db.get_state(session_id, StateKey.TEAM_ID, None)
            if isinstance(team_id, str) and team_id.strip():
                state_register_mem.set_state(session_id, StateKey.TEAM_ID, team_id)
                warmed += 1
    except Exception as exc:  # noqa: BLE001 - boot must not depend on the mirror
        from loguru import logger

        logger.warning("team_scope: failed to prime the mem tier from the store: {}", exc)
        return warmed
    if warmed:
        from loguru import logger

        logger.info("team_scope: primed {} team binding(s) from the durable store", warmed)
    return warmed
