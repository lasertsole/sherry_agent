"""Expert-team session binding (client UI → ``/teams/session``).

Binding a session to a team is deliberately OPT-IN and additive: it writes the
team's host coordination persona into per-session state (``TEAM_HOST_PROMPT``
/ ``TEAM_ID``) and invalidates the cached system prompt so the next turn
rebuilds with the "## Expert Team Host" overlay. A session that is never bound
has no such keys -> Mode 1 prompts are byte-for-byte unchanged.

Mirrors the other per-session settings services (thinking / model / project):
blocking register I/O lives here; HTTP handlers call it through a worker
thread or async wrapper.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from pub.func.validator import is_safe_session_id
from runtime import StateKey, state_register_db, state_register_mem

__all__ = ["bind_team_session", "get_team_session", "unbind_team_session"]


def _write(session_id: str, team_id: str, host_prompt: str) -> None:
    for register in (state_register_mem, state_register_db):
        register.set_state(session_id, StateKey.TEAM_ID, team_id)
        register.set_state(session_id, StateKey.TEAM_HOST_PROMPT, host_prompt)
        # Force build_system_prompt to re-run with the new persona overlay.
        register.delete_state(session_id, StateKey.SYSTEM_PROMPT)


def bind_team_session(session_id: str, team_name: str) -> dict[str, Any]:
    """Bind *session_id* to team *team_name*; return the resolved host context.

    Raises ``ValueError`` on an unsafe session id, ``TeamRegistryError`` on an
    unknown team. Only the stable persona keys are written — member spawn
    config is resolved live by ``taskflow_dispatch._resolve_expert`` from step
    ``expert`` names, so it is returned to the caller but not cached here.
    """
    if not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    from agent.tools.team_registry import team_host_context

    context = team_host_context(team_name)
    _write(session_id, team_name, context["host_prompt"])
    logger.info(
        "Team session bound: session={} team={} members={} missing={}",
        session_id,
        team_name,
        len(context["members"]),
        len(context["missing"]),
    )
    return {"session_id": session_id, **context}


def unbind_team_session(session_id: str) -> dict[str, Any]:
    """Remove the team overlay from *session_id* (back to a plain Mode 1 session)."""
    if not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    for register in (state_register_mem, state_register_db):
        register.delete_state(session_id, StateKey.TEAM_ID)
        register.delete_state(session_id, StateKey.TEAM_HOST_PROMPT)
        register.delete_state(session_id, StateKey.SYSTEM_PROMPT)
    return {"session_id": session_id, "bound": False}


def get_team_session(session_id: str) -> dict[str, Any]:
    """Return this session's team binding, resolved to a full host context.

    ``bound: false`` (with empty team/members) for a Mode 1 session. A bound
    session whose team was deleted since still reports its stored ``team_id``
    with an empty host prompt rather than raising — the session keeps working.
    """
    if not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    team_id = state_register_mem.get_state(session_id, StateKey.TEAM_ID, None)
    if not isinstance(team_id, str) or not team_id:
        team_id = state_register_db.get_state(session_id, StateKey.TEAM_ID, None)
    if not isinstance(team_id, str) or not team_id:
        return {"session_id": session_id, "bound": False, "team": "", "members": [], "missing": []}
    from agent.tools.team_registry import TeamRegistryError, team_host_context

    try:
        context = team_host_context(team_id)
    except TeamRegistryError:
        # The team was deleted after binding: the session's stored overlay
        # prompt still applies (the system prompt was built from it), so just
        # report the stale binding without a member list.
        context = {
            "team": team_id,
            "host": "coordinator",
            "host_prompt": "",
            "reusable": True,
            "members": [],
            "missing": [],
        }
    return {"session_id": session_id, "bound": True, **context}
