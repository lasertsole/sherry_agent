"""Shared storage + turn-boundary plumbing for the per-session controls.

Every per-session control (thinking, main model, custom mapping, token budget,
search backend) stores its value the same way, so the mechanism lives here once
and the domain modules only describe WHAT they store:

* **Dual register** — a value is written to the in-memory register (what the
  agent-side middleware reads on every model call, keeping blocking I/O off the
  event loop) and to the durable SQLite mirror (what survives a restart; a read
  rehydrates mem from it).
* **Pending twins** — a turn runs many model calls, so applying a control change
  the moment it arrives would swap the value in the MIDDLE of that turn. Writes
  therefore land in the live key while the session is idle and in a sibling
  ``*_pending`` key while a turn is in flight: the running turn keeps the value
  it started with. :func:`promote_pending_settings_sync` moves each parked value
  into its live key once the turn ends, and an idle read promotes too, so a
  parked value can never linger forever (restart, a turn that ended without the
  hook). The pending entry is ``{"value": <value>}`` so a "cleared / follow the
  env config" choice parks distinctly from "nothing parked"; ``value: null``
  means clear on promotion.

The domain modules (:mod:`thinking_mode_service`, :mod:`model_override_service`,
:mod:`thinking_mapping_service`, :mod:`token_budget_service`,
:mod:`search_backend_service`) go through this seam, and
``server.service.session_settings_service`` re-exports it under the historical
underscore names (``_read_value`` & co) that the rest of the server imports.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from agent.tools.subagent.registry.session_state import is_session_busy
from pub.func.validator import is_safe_session_id
from runtime import StateKey, state_register_db, state_register_mem

#: (live key, pending key) twins for the per-session controls.
SETTINGS_KEYS: tuple[tuple[StateKey, StateKey], ...] = (
    (StateKey.LLM_THINKING_ENABLED, StateKey.LLM_THINKING_ENABLED_PENDING),
    (StateKey.LLM_MAIN_MODEL, StateKey.LLM_MAIN_MODEL_PENDING),
    (StateKey.AGENT_CONFIG, StateKey.AGENT_CONFIG_PENDING),
    (StateKey.SEARCH_BACKEND, StateKey.SEARCH_BACKEND_PENDING),
    (StateKey.CUSTOM_THINKING_MAPPING, StateKey.CUSTOM_THINKING_MAPPING_PENDING),
    (StateKey.TOKEN_BUDGET_CAP, StateKey.TOKEN_BUDGET_CAP_PENDING),
    (StateKey.TOKEN_BUDGET_USD_CAP, StateKey.TOKEN_BUDGET_USD_CAP_PENDING),
    (StateKey.TOKEN_BUDGET_TURN_CAP, StateKey.TOKEN_BUDGET_TURN_CAP_PENDING),
    # 预设角色 → 高级: experience learning + the two iteration ceilings. Flow
    # replay compilation is global-only, so it never appears in this payload.
    (StateKey.EXTRACTION, StateKey.EXTRACTION_PENDING),
)


def read_value(session_id: str, key: str) -> Any:
    """Read a register value, rehydrating mem from the durable mirror."""
    value = state_register_mem.get_state(session_id, key, None)
    if value is not None:
        return value
    value = state_register_db.get_state(session_id, key, None)
    if value is not None:
        # Rehydrate mem so the agent-side middleware (mem-only reads) sees the
        # persisted value without another db hit.
        state_register_mem.set_state(session_id, key, value)
    return value


def write_value(session_id: str, key: str, value: Any) -> None:
    """Dual-write a register value (mem + durable SQLite)."""
    state_register_mem.set_state(session_id, key, value)
    state_register_db.set_state(session_id, key, value)


def delete_value(session_id: str, key: str) -> None:
    """Remove a register value from both registers."""
    state_register_mem.delete_state(session_id, key)
    state_register_db.delete_state(session_id, key)


def pending_value(session_id: str, pending_key: str) -> tuple[bool, Any]:
    """``(is_parked, value)`` for a pending key; ``value: None`` = clear."""
    parked = read_value(session_id, pending_key)
    if not isinstance(parked, dict) or "value" not in parked:
        return False, None
    return True, parked["value"]


def park_value(session_id: str, pending_key: str, value: Any) -> None:
    """Park a value (``None`` = clear) for the next turn."""
    write_value(session_id, pending_key, {"value": value})


def turn_active(session_id: str) -> bool:
    """Whether a turn is running (park decision for writes)."""
    try:
        if is_session_busy(session_id):
            return True
    except Exception:  # pragma: no cover - defensive, hooks may be unregistered
        return False
    return False


async def session_turn_active(session_id: str) -> bool:
    """Whether the session has a turn in flight — the durable, client-readable form.

    The in-memory signal alone is NOT enough: a normal chat stream never writes
    ``_active_tasks``/``ANSWERING``, so the live fact is a QUEUED/CLAIMED row in
    the input queue. Both are checked (the same pair the park decision uses), and
    the queue rows are read under the session lock so a submit racing this read
    cannot report "idle" for a turn that is about to start.

    ``GET /sessions/turn_state`` serves this: the composer uses it as a watchdog,
    so a client that missed the turn's terminal frame (socket swapped, frame
    dropped) still learns the turn is over instead of showing 停止 for ever.
    """
    from agent.tools.subagent.registry.session_state import normalize_session_key
    from server.queue.user_input_queue import UserInputQueueStatus
    from server.service.input_queue_service import _get_session_lock, get_default_queue

    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    async with _get_session_lock(session_id):
        if turn_active(session_id):
            return True
        try:
            queue = get_default_queue()
            rows = await queue.list_active(normalize_session_key(session_id))
        except Exception:  # pragma: no cover - defensive, queue may be absent
            return False
        return any(
            row.status in (UserInputQueueStatus.QUEUED, UserInputQueueStatus.CLAIMED)
            for row in rows
        )


def promote_pending_settings_sync(session_id: str) -> list[str]:
    """Move every parked choice into its live key; returns the promoted keys.

    Idempotent and cheap when nothing is parked (one mem read per control).
    A parked ``value: null`` clears the live key. Called at turn end
    (:func:`promote_pending_settings`) and by idle reads, so a parked choice
    cannot linger after its turn.

    A promotion is a LIVE write, so the latches and caches a live write would
    reset are reset here too: the running turn's "limited" flag, the budget
    notice, and the cached system prompt (a promoted agent config carries a new
    skills selection).
    """
    promoted: list[str] = []
    for live_key, pending_key in SETTINGS_KEYS:
        parked, value = pending_value(session_id, pending_key)
        if not parked:
            continue
        if value is None:
            delete_value(session_id, live_key)
        else:
            write_value(session_id, live_key, value)
        delete_value(session_id, pending_key)
        promoted.append(str(live_key))
        if live_key == StateKey.TOKEN_BUDGET_CAP:
            # A promoted cap starts a fresh latch, exactly like a live write:
            # otherwise a session that was raised into headroom would keep
            # reporting ``limited: true`` (and never warn again).
            delete_value(session_id, StateKey.TOKEN_BUDGET_LIMITED)
            from agent.middlewares.token_budget import reset_budget_notice

            reset_budget_notice(session_id)
        if live_key == StateKey.TOKEN_BUDGET_USD_CAP:
            # A promoted USD cap starts a fresh latch, same as the token cap.
            delete_value(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED)
            from agent.middlewares.token_budget import reset_budget_notice

            reset_budget_notice(session_id)
        if live_key == StateKey.TOKEN_BUDGET_TURN_CAP:
            # The per-turn cap has its own latch on the running turn.
            delete_value(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED)
            from agent.middlewares.token_budget import reset_budget_notice

            reset_budget_notice(session_id)
        if live_key == StateKey.AGENT_CONFIG:
            # The promoted payload carries the skills selection, which lives
            # inside the cached system prompt — drop it so the next turn rebuilds
            # the <available_skills> index from the new value.
            from server.service.agent_config_service import invalidate_session_prompt

            invalidate_session_prompt(session_id)
    return promoted


async def promote_pending_settings(session_id: str) -> list[str]:
    """Async turn-end promotion (same work, off the event loop)."""
    if not session_id or not is_safe_session_id(session_id):
        return []
    return await asyncio.to_thread(promote_pending_settings_sync, session_id)


async def apply_session_choice(
    session_id: str,
    *,
    live_key: StateKey,
    pending_key: StateKey,
    value: Any,
    write_live: Callable[[], None],
) -> bool:
    """Apply a control choice under the session lock; returns ``pending``.

    While a turn is in flight (any ``detect_state`` signal or a live queue row)
    the choice is PARKED so the running turn keeps its model/variant and the
    change lands on the next turn; otherwise it goes straight to the live keys.
    Holding the input queue's per-session lock keeps the check-and-write atomic
    against a racing submit.
    """
    from agent.tools.subagent.registry.session_state import normalize_session_key
    from server.queue.user_input_queue import UserInputQueueStatus
    from server.service.input_queue_service import _get_session_lock, get_default_queue

    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")

    async with _get_session_lock(session_id):
        busy = turn_active(session_id)
        if not busy:
            try:
                queue = get_default_queue()
                rows = await queue.list_active(normalize_session_key(session_id))
                busy = any(
                    row.status in (UserInputQueueStatus.QUEUED, UserInputQueueStatus.CLAIMED)
                    for row in rows
                )
            except Exception:  # pragma: no cover - defensive, queue may be absent
                busy = False
        if busy:
            await asyncio.to_thread(park_value, session_id, pending_key, value)
            return True
        await asyncio.to_thread(write_live)
        return False
