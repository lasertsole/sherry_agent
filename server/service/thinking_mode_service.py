"""Per-session thinking control (``GET/PUT /sessions/thinking``).

The stored value depends on the control mode of the model the session actually
runs on (:func:`get_thinking_mode`):

* ``"on_off"``  → ``True`` / ``False`` (a switch);
* ``"levels"``  → ``"low"`` / ``"high"`` / ``"max"`` (always-think models).

An absent flag = the user never made an explicit choice → the
``MAIN_LLM_ENABLE_THINKING`` env default applies. The read model reports that
default (``default_enabled`` / ``default_level``) and the levels the EFFECTIVE
model accepts, so the client's picker can neither offer a level the model cannot
take nor display a default it had to guess.
"""

from pub.func.validator import is_safe_session_id
from runtime import StateKey

from server.service import session_settings_kv as kv
from server.service.model_override_service import session_model_identity
from server.service.thinking_mapping_service import get_custom_thinking_mapping


def _valid_levels() -> tuple[str, ...]:
    """Every thinking-level token the API accepts (the shared 7-level enum).

    Derived from ``config.features.EXTENDED_THINKING_LEVELS`` so the value domain
    can never drift from the declarative engine's own level list.
    """
    from config.features import EXTENDED_THINKING_LEVELS

    return tuple(EXTENDED_THINKING_LEVELS)


VALID_LEVELS = _valid_levels()

#: The level an always-think session starts at when the user never picked one
#: (mirrors the ``reasoning_effort`` default in ``models/LLMs/reasoning_payload.py``).
DEFAULT_LEVEL = "high"


def default_enabled() -> bool:
    """The env default (``MAIN_LLM_ENABLE_THINKING``) an unset session follows.

    Read live from the model module (its import-time global) so the payload can
    never disagree with what ``build_main_llm()`` actually does; a broken import
    degrades to ``False`` — the same fail-open posture as the rest of the module.
    """
    try:
        from models.LLMs import main_llm as main_llm_module

        return bool(main_llm_module.enable_thinking)
    except Exception:  # pragma: no cover - defensive
        return False


def supported_levels(session_id: str) -> list[str]:
    """The thinking levels the session's EFFECTIVE model accepts, clamp order.

    Unmapped pairs report ``["off"]`` (the declarative engine's own fallback).
    The client renders its picker from this, so a level the model cannot take
    is never offered — the clamp then never has to fire in practice. A custom
    wire mapping overrides the built-in map, so the picker follows IT too:
    otherwise a level the user declared in the mapping could never be selected.
    """
    try:
        from models.LLMs.reasoning_payload import get_supported_thinking_levels

        provider, model_name = session_model_identity(session_id)
        mapping = get_custom_thinking_mapping(session_id)
        return get_supported_thinking_levels(provider, model_name, custom_mapping=mapping)
    except Exception:  # noqa: BLE001 - a read model must not break on lookup
        # The loguru logger is imported lazily: the module keeps its import
        # surface small and this path must not fail on a missing logger either.
        import logging

        logging.getLogger(__name__).exception(
            "thinking levels lookup failed; offering the full enum"
        )
        return list(VALID_LEVELS)


def get_thinking_mode(session_id: str | None = None) -> str:
    """The session's model thinking-control mode: "on_off" or "levels"."""
    from models.LLMs.reasoning_payload import thinking_control_mode

    provider, model_name = session_model_identity(session_id)
    return thinking_control_mode(provider, model_name)


def _check_mode_compat(session_id: str, value: object) -> None:
    """Reject a value that contradicts the session model's control mode."""
    mode = get_thinking_mode(session_id)
    if mode == "levels":
        if not (isinstance(value, str) and value in VALID_LEVELS):
            raise ValueError(f"'value' must be one of {VALID_LEVELS} for this model")
    elif not isinstance(value, bool):
        raise ValueError("'value' must be a boolean for this model")


def get_thinking_state(session_id: str) -> dict:
    """Return ``{"mode", "enabled", "level", "pending"}`` for the session.

    ``enabled`` is the explicit on/off choice (``None`` when unset); ``level``
    is the explicit low/high/max choice for level-selector models. Both
    describe the EFFECTIVE next-turn choice (a parked mid-turn selection is what
    the user just picked), while ``pending`` reports that it only lands on the
    next turn. ``mode`` follows the session's model (override-aware).

    ``default_enabled`` / ``default_level`` carry what an UNSET control follows
    (the env flag and the level default). Without them a client has to guess the
    env default, and a hardcoded guess of ``false`` shows "thinking off" for a
    session whose model is still thinking — the mismatch that made a live session
    look like the switch had been ignored.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    if not kv.turn_active(session_id):
        kv.promote_pending_settings_sync(session_id)
    mode = get_thinking_mode(session_id)
    parked, parked_value = kv.pending_value(session_id, StateKey.LLM_THINKING_ENABLED_PENDING)
    value = parked_value if parked else kv.read_value(session_id, StateKey.LLM_THINKING_ENABLED)
    defaults = {
        "default_enabled": default_enabled(),
        "default_level": DEFAULT_LEVEL,
        "levels": supported_levels(session_id),
    }
    if isinstance(value, bool):
        return {"mode": mode, "enabled": value, "level": None, "pending": parked, **defaults}
    if isinstance(value, str) and value in VALID_LEVELS:
        return {"mode": mode, "enabled": None, "level": value, "pending": parked, **defaults}
    return {"mode": mode, "enabled": None, "level": None, "pending": parked, **defaults}


def set_thinking_value(session_id: str, value: bool | str) -> None:
    """Write the session's explicit thinking choice to the LIVE keys.

    Direct entry point (tests / idle callers); the HTTP layer goes through
    :func:`apply_thinking_choice`, which parks the value while a turn runs.
    ``ValueError`` for invalid sessions or values that contradict the model's
    control mode.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")

    _check_mode_compat(session_id, value)

    kv.write_value(session_id, StateKey.LLM_THINKING_ENABLED, value)
    # A live write supersedes any parked choice for the same control.
    kv.delete_value(session_id, StateKey.LLM_THINKING_ENABLED_PENDING)


def clear_thinking_value(session_id: str) -> None:
    """Drop the explicit thinking choice (back to the env default).

    Symmetric with :func:`set_main_model_override`'s ``None``: the live key is
    removed and a parked twin is dropped too, since "unset" is itself a choice.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    kv.delete_value(session_id, StateKey.LLM_THINKING_ENABLED)
    kv.delete_value(session_id, StateKey.LLM_THINKING_ENABLED_PENDING)


async def apply_thinking_choice(session_id: str, value: bool | str | None) -> bool:
    """HTTP entry for ``PUT /sessions/thinking``; returns ``pending``.

    ``None`` clears the explicit choice (back to the env default). Otherwise the
    value is validated against the session's (effective) model mode, then
    written live or parked, so switching is allowed at any moment and takes
    effect on the next turn.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")

    if value is None:
        return await kv.apply_session_choice(
            session_id,
            live_key=StateKey.LLM_THINKING_ENABLED,
            pending_key=StateKey.LLM_THINKING_ENABLED_PENDING,
            value=None,
            write_live=lambda: clear_thinking_value(session_id),
        )

    _check_mode_compat(session_id, value)

    return await kv.apply_session_choice(
        session_id,
        live_key=StateKey.LLM_THINKING_ENABLED,
        pending_key=StateKey.LLM_THINKING_ENABLED_PENDING,
        value=value,
        write_live=lambda: set_thinking_value(session_id, value),
    )
