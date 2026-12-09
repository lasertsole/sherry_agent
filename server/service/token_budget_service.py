"""Per-session token budget (``GET/PUT /sessions/budget`` + the turn cap).

Three caps share one shape: a SESSION token cap on accumulated usage, an
optional SESSION USD cap on accumulated estimated cost, and a PER-TURN token cap
across the main agent and all descendants. For each token cap, ``None`` = never
set (inherit the app-config default), ``0`` = explicitly unlimited, ``>0`` = a
cap. The USD cap has no app default: ``None``/``0`` = no USD cap, ``>0`` = a cap.

A new cap starts a fresh latch: the "limited" flag and the budget notice are the
agent middleware's memory of having already warned at this cap, so a raised or
cleared cap must reset both — otherwise a session lifted into headroom would keep
reporting ``limited: true`` and never warn again. The same reset happens when a
parked cap is promoted at the turn boundary.
"""

from typing import Any

from agent.middlewares.token_budget import (
    default_token_cap,
    default_turn_cap,
    usd_cap_enabled,
)
from config.features import MODEL_PRICING
from pub.func.validator import is_safe_session_id
from runtime import StateKey

from server.service.session import settings_kv as kv


def get_token_budget_state(session_id: str) -> dict[str, Any]:
    """Return the session's budget state.

    Shape: ``{cap, session_cap, default_cap, inherited, used, cost, limited,
    pending, usd_cap, session_usd_cap, usd_limited, usd_pending,
    usd_warn_threshold, turn_cap, session_turn_cap, default_turn_cap,
    inherited_turn, turn_used, turn_main_used, turn_child_used, turn_cost,
    turn_limited, turn_pending, turn_id}``.

    * ``cap`` / ``turn_cap`` — the caps enforced on the next turn, ``None`` when
      unlimited. A parked mid-turn choice counts (it lands at the turn end).
    * ``session_cap`` / ``session_turn_cap`` — the session's OWN values:
      ``None`` = never set (inherits), ``0`` = explicitly unlimited, ``>0`` = a cap.
    * ``default_cap`` / ``default_turn_cap`` — the app-config defaults.
    * ``used`` / ``cost`` / ``limited`` — SESSION totals (main + children).
    * ``usd_enabled`` — the APP-level master switch (``TOKEN_BUDGET_USD_ENABLED``,
      OFF by default). While off, ``usd_cap``/``usd_limited`` report as off even
      if the session stored a cap; ``session_usd_cap`` keeps that stored value.
    * ``usd_cap`` — the USD cap ENFORCED on the next turn (gated by the switch),
      ``None`` when off. ``session_usd_cap`` is the session's OWN value
      (``None``/``0`` = off); ``usd_limited`` is its gated exhausted latch;
      ``usd_pending`` reports a parked change; ``usd_warn_threshold`` is the
      shared fraction for the warning.
    * ``turn_used`` / ``turn_main_used`` / ``turn_child_used`` / ``turn_cost`` /
      ``turn_limited`` — the CURRENT turn's totals (main + all descendants).
    * ``pending`` / ``turn_pending`` report parked token-cap changes.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    if not kv.turn_active(session_id):
        kv.promote_pending_settings_sync(session_id)
    parked, parked_value = kv.pending_value(session_id, StateKey.TOKEN_BUDGET_CAP_PENDING)
    live_cap = kv.read_value(session_id, StateKey.TOKEN_BUDGET_CAP)
    session_cap = parked_value if parked else live_cap
    default_cap = default_token_cap()
    effective = int(session_cap) if session_cap is not None else default_cap
    turn_parked, turn_parked_value = kv.pending_value(
        session_id, StateKey.TOKEN_BUDGET_TURN_CAP_PENDING
    )
    live_turn_cap = kv.read_value(session_id, StateKey.TOKEN_BUDGET_TURN_CAP)
    session_turn_cap = turn_parked_value if turn_parked else live_turn_cap
    default_turn = default_turn_cap()
    effective_turn = int(session_turn_cap) if session_turn_cap is not None else default_turn
    used = kv.read_value(session_id, StateKey.TOKEN_BUDGET_USED) or 0
    cost = kv.read_value(session_id, StateKey.TOKEN_BUDGET_COST) or 0.0
    limited = bool(kv.read_value(session_id, StateKey.TOKEN_BUDGET_LIMITED) or False)
    usd_parked, usd_parked_value = kv.pending_value(
        session_id, StateKey.TOKEN_BUDGET_USD_CAP_PENDING
    )
    live_usd_cap = kv.read_value(session_id, StateKey.TOKEN_BUDGET_USD_CAP)
    session_usd_cap = usd_parked_value if usd_parked else live_usd_cap
    usd_enabled = usd_cap_enabled()
    usd_limited = bool(kv.read_value(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED) or False)
    turn_used = kv.read_value(session_id, StateKey.TOKEN_BUDGET_TURN_USED) or 0
    turn_main_used = kv.read_value(session_id, StateKey.TOKEN_BUDGET_TURN_MAIN_USED) or 0
    turn_child_used = kv.read_value(session_id, StateKey.TOKEN_BUDGET_TURN_CHILD_USED) or 0
    turn_cost = kv.read_value(session_id, StateKey.TOKEN_BUDGET_TURN_COST) or 0.0
    turn_limited = bool(kv.read_value(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED) or False)
    turn_id = str(kv.read_value(session_id, StateKey.TOKEN_BUDGET_TURN_ID) or "")
    return {
        "cap": effective if effective > 0 else None,
        "session_cap": int(session_cap) if session_cap is not None else None,
        "default_cap": default_cap,
        "inherited": session_cap is None,
        "used": int(used),
        "cost": round(float(cost), 6),
        "limited": limited,
        "pending": parked,
        # effective USD fields are gated by the app-level switch so the panel
        # shows no active USD fence until the operator enables it; the session's
        # OWN value is still reported so it survives a switch-off/on.
        "usd_enabled": usd_enabled,
        "usd_cap": float(session_usd_cap) if usd_enabled and session_usd_cap else None,
        "session_usd_cap": float(session_usd_cap) if session_usd_cap is not None else None,
        "usd_limited": usd_enabled and usd_limited,
        "usd_pending": usd_parked,
        "usd_warn_threshold": float(MODEL_PRICING["budget_warn_threshold"]),
        "turn_cap": effective_turn if effective_turn > 0 else None,
        "session_turn_cap": int(session_turn_cap) if session_turn_cap is not None else None,
        "default_turn_cap": default_turn,
        "inherited_turn": session_turn_cap is None,
        "turn_used": int(turn_used),
        "turn_main_used": int(turn_main_used),
        "turn_child_used": int(turn_child_used),
        "turn_cost": round(float(turn_cost), 6),
        "turn_limited": turn_limited,
        "turn_pending": turn_parked,
        "turn_id": turn_id,
    }


def _reset_latch(session_id: str, latch_key: StateKey) -> None:
    """Clear one "already warned at this cap" latch and the notice behind it."""
    kv.delete_value(session_id, latch_key)
    from agent.middlewares.token_budget import reset_budget_notice

    reset_budget_notice(session_id)


def write_budget_cap(session_id: str, cap: int | None) -> None:
    """Live write of the cap; a new cap starts a fresh 'limited' latch."""
    if cap is None:
        kv.delete_value(session_id, StateKey.TOKEN_BUDGET_CAP)
    else:
        kv.write_value(session_id, StateKey.TOKEN_BUDGET_CAP, int(cap))
    # A raised/cleared cap must not leave the exhausted latch on.
    _reset_latch(session_id, StateKey.TOKEN_BUDGET_LIMITED)


def write_budget_usd_cap(session_id: str, cap: float | None) -> None:
    """Live write of the USD cap; a new cap starts a fresh 'limited' latch."""
    if not cap:
        kv.delete_value(session_id, StateKey.TOKEN_BUDGET_USD_CAP)
    else:
        kv.write_value(session_id, StateKey.TOKEN_BUDGET_USD_CAP, float(cap))
    _reset_latch(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED)


def write_budget_turn_cap(session_id: str, cap: int | None) -> None:
    """Live write of the per-turn cap; a new cap starts a fresh turn latch."""
    if cap is None:
        kv.delete_value(session_id, StateKey.TOKEN_BUDGET_TURN_CAP)
    else:
        kv.write_value(session_id, StateKey.TOKEN_BUDGET_TURN_CAP, int(cap))
    _reset_latch(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED)


async def apply_token_budget_choice(session_id: str, cap: int | None) -> bool:
    """HTTP entry for ``PUT /sessions/budget``; returns ``pending``.

    ``None`` clears the session's own cap — it goes back to INHERITING the
    app-config default (``TOKEN_BUDGET_DEFAULT_CAP``). ``0`` makes it explicitly
    unlimited even when that default is positive. A positive integer caps the
    session's accumulated token usage. The same park/promote rule as the other
    controls: a change made mid-turn lands on the next turn.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    if cap is not None:
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
            raise ValueError("'cap' must be a non-negative integer or null")
    return await kv.apply_session_choice(
        session_id,
        live_key=StateKey.TOKEN_BUDGET_CAP,
        pending_key=StateKey.TOKEN_BUDGET_CAP_PENDING,
        value=cap,
        write_live=lambda: write_budget_cap(session_id, cap),
    )


async def apply_usd_budget_choice(session_id: str, cap: float | None) -> bool:
    """HTTP entry for the ``usd_cap`` field of ``PUT /sessions/budget``.

    ``None``/``0`` clears the session's USD cap (the USD dimension becomes a
    pure pass-through); a positive number caps the session's accumulated
    ESTIMATED USD cost. Same park/promote rule as the token cap: a change made
    mid-turn lands on the next turn.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    if cap is not None:
        if isinstance(cap, bool) or not isinstance(cap, int | float) or cap < 0:
            raise ValueError("'usd_cap' must be a non-negative number or null")
        cap = float(cap)
    return await kv.apply_session_choice(
        session_id,
        live_key=StateKey.TOKEN_BUDGET_USD_CAP,
        pending_key=StateKey.TOKEN_BUDGET_USD_CAP_PENDING,
        value=cap,
        write_live=lambda: write_budget_usd_cap(session_id, cap),
    )


async def apply_turn_token_budget_choice(session_id: str, turn_cap: int | None) -> bool:
    """HTTP entry for a per-turn cap; returns ``pending``.

    ``None`` clears the session's own per-turn cap (inherit
    ``TOKEN_BUDGET_DEFAULT_TURN_CAP``), ``0`` is explicitly unlimited, and a
    positive integer caps the CURRENT turn's total across the main agent and all
    descendants. Same park/promote rule as the session cap.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    if turn_cap is not None:
        if isinstance(turn_cap, bool) or not isinstance(turn_cap, int) or turn_cap < 0:
            raise ValueError("'turn_cap' must be a non-negative integer or null")
    return await kv.apply_session_choice(
        session_id,
        live_key=StateKey.TOKEN_BUDGET_TURN_CAP,
        pending_key=StateKey.TOKEN_BUDGET_TURN_CAP_PENDING,
        value=turn_cap,
        write_live=lambda: write_budget_turn_cap(session_id, turn_cap),
    )


def reset_token_budget(session_id: str) -> dict[str, Any]:
    """Clear USED / COST / LIMITED (token and USD) and the turn counters (caps stay)."""
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_USED)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_COST)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_LIMITED)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_USD_LIMITED)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_TURN_USED)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_TURN_MAIN_USED)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_TURN_CHILD_USED)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_TURN_COST)
    kv.delete_value(session_id, StateKey.TOKEN_BUDGET_TURN_LIMITED)
    from agent.middlewares.token_budget import reset_budget_notice

    reset_budget_notice(session_id)
    return get_token_budget_state(session_id)
