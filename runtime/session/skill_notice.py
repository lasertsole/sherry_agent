"""The one-shot "a reusable skill was extracted" notice for the next turn.

The session system prompt is cached (and must stay byte-identical for the
provider prefix cache), so a skill created by the plan-completion review cannot
enter that session's ``<available_skills>`` index immediately. Instead the
review queues the produced skill names here; the reminder catalogue pops them
on the next turn's first model call and injects a transient
``<system-reminder>`` pointing the agent at ``skill_view`` / ``skill_manage``.

State lives in both registers: the memory copy serves the normal in-process
turn, the DB copy survives a restart between extraction and the next user turn.
Every operation is fail-open — a notice is advisory and must never break a turn
or a review.
"""

from __future__ import annotations

import time
from typing import Any

from loguru import logger

from runtime import StateKey, state_register_db, state_register_mem

__all__ = ["pending_skill_notice", "pop_skill_notice", "queue_skill_notice"]

#: Keep the reminder small: a plan cannot legitimately produce dozens of
#: skills, and a runaway review must not bloat the next turn's reminder.
_MAX_NAMES = 8


def _read_payload(session_id: str) -> dict[str, Any]:
    """Read the pending payload (memory first, then the persistent copy)."""
    payload = state_register_mem.get_state(session_id, StateKey.SKILL_REVIEW_NOTICE, None)
    if not isinstance(payload, dict):
        payload = state_register_db.get_state(session_id, StateKey.SKILL_REVIEW_NOTICE, None)
    return payload if isinstance(payload, dict) else {}


def pending_skill_notice(session_id: str) -> list[str]:
    """Names waiting to be announced, without consuming them."""
    names = _read_payload(session_id).get("names")
    if not isinstance(names, list):
        return []
    return [str(name) for name in names if str(name).strip()]


def queue_skill_notice(session_id: str, names: list[str]) -> None:
    """Queue produced/updated skill names for the session's next user turn.

    Merges with a notice that has not been delivered yet, so two plans finishing
    before the next turn produce ONE reminder (and a repeated name is shown
    once). Fail-open.
    """
    cleaned: list[str] = []
    for name in names:
        text = str(name or "").strip()
        if text and text not in cleaned:
            cleaned.append(text)
    if not cleaned:
        return
    merged = pending_skill_notice(session_id)
    for name in cleaned:
        if name not in merged:
            merged.append(name)
    payload = {"names": merged[:_MAX_NAMES], "at": time.time()}
    try:
        state_register_mem.set_state(session_id, StateKey.SKILL_REVIEW_NOTICE, payload)
        state_register_db.set_state(session_id, StateKey.SKILL_REVIEW_NOTICE, payload)
    except Exception:  # noqa: BLE001 - a notice is advisory
        logger.debug("skill notice: queue failed for {}", session_id, exc_info=True)


def pop_skill_notice(session_id: str) -> list[str]:
    """Return the pending names and clear both copies (one-shot delivery)."""
    names = pending_skill_notice(session_id)
    if not names:
        return []
    for register in (state_register_mem, state_register_db):
        try:
            register.delete_state(session_id, StateKey.SKILL_REVIEW_NOTICE)
        except Exception:  # noqa: BLE001 - delivery already decided
            logger.debug("skill notice: clear failed for {}", session_id, exc_info=True)
    return names
