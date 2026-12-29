"""Per-session main-model override (``GET/PUT /sessions/model``).

The session can run on one of the client's env-config profiles instead of the
env-configured main LLM: a descriptor
``{id, label, provider, model, base_url, api_key, context_window}`` stored under
``StateKey.LLM_MAIN_MODEL``. Absent = follow the env config. It composes with the
thinking control: the middleware builds that provider/model with the session's
thinking variant.

This module also owns the model IDENTITY helpers the other controls need, since
every one of them is "the session's effective model" questions:
:func:`session_model_identity` reads the parked-aware override and falls back to
the env identity, so a mid-turn model switch already decides the mode the next
turn will use.
"""

from config.features.agent_side.token_guard import MIN_MAX_OUTPUT_TOKEN
from pub.func.validator import is_safe_session_id
from runtime import StateKey

from server.service.session import settings_kv as kv

#: Descriptor fields accepted by ``PUT /sessions/model`` (unknown keys are
#: rejected so a typo in the client cannot silently store junk).
_OVERRIDE_FIELDS = (
    "id",
    "label",
    "provider",
    "model",
    "base_url",
    "api_key",
    "context_window",
)
#: Upper bound per string field (credentials/urls stay far below this).
_MAX_FIELD_LEN = 512


def main_model_identity() -> tuple[str | None, str | None]:
    """(provider, model_name) of the env-configured main LLM."""
    from models.LLMs import main_llm as main_llm_module

    return main_llm_module.model_provider, main_llm_module.api_name


def effective_override(session_id: str) -> dict | None:
    """The override that will apply from the next turn (parked value wins)."""
    parked, value = kv.pending_value(session_id, StateKey.LLM_MAIN_MODEL_PENDING)
    raw = value if parked else kv.read_value(session_id, StateKey.LLM_MAIN_MODEL)
    if not isinstance(raw, dict) or not raw.get("model"):
        return None
    return raw


def session_model_identity(session_id: str | None) -> tuple[str | None, str | None]:
    """(provider, model_name) the given session will run on.

    The EFFECTIVE override counts: a parked mid-turn model choice already
    decides the mode the next turn will use (so the client can offer the right
    thinking control for the model the user just picked). The override's
    provider falls back to the env one, mirroring the builder.
    """
    if session_id:
        override = effective_override(session_id)
        if override:
            provider = override.get("provider") or main_model_identity()[0]
            return provider, override.get("model")
    return main_model_identity()


def sanitize_main_model_override(
    descriptor: object, *, allow_max_output: bool = False
) -> dict[str, str]:
    """Validate/normalize a profile descriptor (``ValueError`` on junk).

    Only the whitelisted string fields survive; ``model`` is mandatory, blank
    optional fields are dropped (so the builder falls back to the env value)
    and over-long values are rejected instead of being truncated into a
    different credential.

    ``allow_max_output`` opens the subagent-only ``max_output_tokens`` field
    (a decimal string). It defaults to the 8192 output floor when omitted; the
    main-model override deliberately does NOT accept it (its output budget is
    the env family's).
    """
    allowed: set[str] = set(_OVERRIDE_FIELDS)
    if allow_max_output:
        allowed.add("max_output_tokens")
    if not isinstance(descriptor, dict):
        raise ValueError("'profile' must be an object or null")
    unknown = sorted(set(descriptor) - allowed)
    if unknown:
        raise ValueError(f"unknown profile field(s): {', '.join(unknown)}")
    model = descriptor.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("'profile.model' is required")
    cleaned: dict[str, str] = {"model": model.strip()}
    for field in _OVERRIDE_FIELDS:
        if field == "model":
            continue
        value = descriptor.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"'profile.{field}' must be a string")
        value = value.strip()
        if not value:
            continue
        if len(value) > _MAX_FIELD_LEN:
            raise ValueError(f"'profile.{field}' exceeds {_MAX_FIELD_LEN} characters")
        if field == "context_window":
            try:
                window = int(value)
            except ValueError:
                raise ValueError("'profile.context_window' must be an integer") from None
            if window <= 0:
                raise ValueError("'profile.context_window' must be positive")
            value = str(window)
        cleaned[field] = value
    if allow_max_output:
        raw_output = descriptor.get("max_output_tokens")
        if raw_output is None or (isinstance(raw_output, str) and not raw_output.strip()):
            output_tokens = MIN_MAX_OUTPUT_TOKEN
        else:
            if isinstance(raw_output, bool) or not isinstance(raw_output, int | str):
                raise ValueError("'profile.max_output_tokens' must be an integer")
            try:
                output_tokens = int(str(raw_output).strip())
            except ValueError:
                raise ValueError("'profile.max_output_tokens' must be an integer") from None
            if output_tokens < MIN_MAX_OUTPUT_TOKEN:
                raise ValueError(
                    f"'profile.max_output_tokens' must be >= {MIN_MAX_OUTPUT_TOKEN} (8K)"
                )
        cleaned["max_output_tokens"] = str(output_tokens)
    return cleaned


def get_main_model_override(session_id: str, *, mask_secrets: bool = False) -> dict | None:
    """The session's EFFECTIVE main-model override (parked value wins).

    ``mask_secrets=True`` (the HTTP representation) drops ``api_key`` and
    reports ``has_api_key`` instead — credentials never travel back to the
    client, which already holds the profile it sent. The agent-side middleware
    reads the live key itself, so it never sees a parked value early.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    value = effective_override(session_id)
    if value is None:
        return None
    if not mask_secrets:
        return dict(value)
    masked = {key: item for key, item in value.items() if key != "api_key"}
    masked["has_api_key"] = bool(value.get("api_key"))
    return masked


def set_main_model_override(session_id: str, descriptor: dict | None) -> None:
    """Write the session's main-model choice to the LIVE keys (``None`` clears).

    Direct entry point (tests / idle callers); the HTTP layer goes through
    :func:`apply_main_model_choice`, which parks the value while a turn runs.
    ``ValueError`` for invalid sessions/descriptors.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")

    if descriptor is None:
        kv.delete_value(session_id, StateKey.LLM_MAIN_MODEL)
        kv.delete_value(session_id, StateKey.LLM_MAIN_MODEL_PENDING)
        return

    cleaned = sanitize_main_model_override(descriptor)
    kv.write_value(session_id, StateKey.LLM_MAIN_MODEL, cleaned)
    # A live write supersedes any parked choice for the same control.
    kv.delete_value(session_id, StateKey.LLM_MAIN_MODEL_PENDING)


def get_main_model_state(session_id: str) -> dict:
    """Return ``{"override", "env_model", "pending"}`` for the session.

    ``override`` is the effective (parked-aware, credential-masked) profile,
    ``env_model`` the env identity the "follow env config" entry stands for,
    and ``pending`` whether the choice only lands on the next turn.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    if not kv.turn_active(session_id):
        kv.promote_pending_settings_sync(session_id)
    parked, _value = kv.pending_value(session_id, StateKey.LLM_MAIN_MODEL_PENDING)
    provider, model_name = main_model_identity()
    return {
        "override": get_main_model_override(session_id, mask_secrets=True),
        "env_model": {"provider": provider, "model": model_name},
        "pending": parked,
    }


async def apply_main_model_choice(session_id: str, descriptor: dict | None) -> bool:
    """HTTP entry for ``PUT /sessions/model``; returns ``pending``.

    ``None`` clears the override (follow the env config) — also parkable, so a
    clear issued mid-turn lands on the next turn too.
    """
    if not session_id or not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")
    if descriptor is not None:
        descriptor = sanitize_main_model_override(descriptor)
    return await kv.apply_session_choice(
        session_id,
        live_key=StateKey.LLM_MAIN_MODEL,
        pending_key=StateKey.LLM_MAIN_MODEL_PENDING,
        value=descriptor,
        write_live=lambda: set_main_model_override(session_id, descriptor),
    )
