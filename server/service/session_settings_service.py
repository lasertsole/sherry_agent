"""Per-session main-model and thinking control state.

Backs the client's toolbar controls (``GET/PUT /sessions/thinking`` and
``GET/PUT /sessions/model``). Both values are dual-written to the in-memory
register (what the agent-side middleware reads on every model call, keeping
blocking I/O off the event loop) and the durable SQLite register (what survives
a restart; reads rehydrate mem).

Thinking (``StateKey.LLM_THINKING_ENABLED``) — the stored value depends on the
control mode of the model the session actually runs on
(``thinking_control_mode``):

* ``"on_off"``  → ``True`` / ``False`` (a switch);
* ``"levels"``  → ``"low"`` / ``"high"`` / ``"max"`` (always-think models).

An absent flag = the user never made an explicit choice → the
``MAIN_LLM_ENABLE_THINKING`` env default applies.

Model (``StateKey.LLM_MAIN_MODEL``) — a profile descriptor
``{id, label, provider, model, base_url, api_key}`` the session runs on
instead of the env-configured main LLM (the client's env-config profiles);
absent = follow the env config. It composes with the thinking flag: the
middleware builds that provider/model with the session's thinking variant.

Mid-turn writes park instead of switching
-----------------------------------------
A turn runs many model calls, so applying a control change the moment it
arrives would swap the model/variant in the MIDDLE of that turn. Writes
therefore land in the live key while the session is idle, and in a sibling
``*_pending`` key while a turn is in flight — the running turn keeps the value
it started with. ``promote_pending_settings`` moves each parked value into the
live key once the turn ends (``turn_runner.on_turn_finished``), and an idle
read promotes too, so a parked value can never linger forever (restart, a
turn that ended without the hook). The pending entry is ``{"value": <value>}``
so a "cleared / follow the env config" choice parks distinctly from "nothing
parked"; ``value: null`` means clear on promotion.

Module map
----------
This module is the public face of the five control domains, so the server keeps
one import site per control. The behaviour lives in:

* :mod:`server.service.session_settings_kv` — the dual-register storage seam,
  the ``*_pending`` twins, the park-or-write decision and turn-boundary
  promotion (shared by every control);
* :mod:`server.service.thinking_mode_service` — the thinking switch/level;
* :mod:`server.service.thinking_mapping_service` — the custom wire mapping;
* :mod:`server.service.model_override_service` — the main-model override and
  the "which model does this session run on" identity helpers;
* :mod:`server.service.token_budget_service` — the session / per-turn caps;
* :mod:`server.service.search_backend_service` — the web-search backend choice.

The historical underscore names (``_read_value`` & co, :data:`LEGACY_ALIASES`)
stay importable here because the agent-side services and the eval harnesses
import them from this module. They are aliases of the functions above, not a
second implementation — patch the defining module when a test needs to.
"""

from server.service.model_override_service import (
    apply_main_model_choice,
    effective_override,
    get_main_model_override,
    get_main_model_state,
    main_model_identity,
    sanitize_main_model_override,
    session_model_identity,
    set_main_model_override,
)
from server.service.search_backend_service import (
    apply_search_backend_choice,
    get_search_backend_state,
)
from server.service.session_settings_kv import (
    SETTINGS_KEYS,
    apply_session_choice,
    delete_value,
    park_value,
    pending_value,
    promote_pending_settings,
    promote_pending_settings_sync,
    read_value,
    session_turn_active,
    turn_active,
    write_value,
)
from server.service.thinking_mapping_service import (
    apply_custom_thinking_mapping,
    clear_custom_thinking_mapping,
    get_custom_thinking_mapping,
    set_custom_thinking_mapping,
    validate_custom_mapping,
)
from server.service.thinking_mode_service import (
    DEFAULT_LEVEL,
    VALID_LEVELS,
    apply_thinking_choice,
    clear_thinking_value,
    default_enabled,
    get_thinking_mode,
    get_thinking_state,
    set_thinking_value,
    supported_levels,
)
from server.service.token_budget_service import (
    apply_token_budget_choice,
    apply_turn_token_budget_choice,
    apply_usd_budget_choice,
    get_token_budget_state,
    reset_token_budget,
    write_budget_cap,
    write_budget_turn_cap,
    write_budget_usd_cap,
)

#: Historical underscore spelling of the shared seam. Kept as module globals so
#: ``from server.service.session_settings_service import _read_value`` and
#: ``monkeypatch.setattr("...session_settings_service._write_value", ...)`` keep
#: working for the callers that import them lazily inside a function.
_read_value = read_value
_write_value = write_value
_delete_value = delete_value
_pending_value = pending_value
_park_value = park_value
_session_turn_active = turn_active
_apply_session_choice = apply_session_choice
_SETTINGS_KEYS = SETTINGS_KEYS

_main_model_identity = main_model_identity
_session_model_identity = session_model_identity
_effective_override = effective_override

_VALID_LEVELS = VALID_LEVELS
_DEFAULT_LEVEL = DEFAULT_LEVEL
_default_enabled = default_enabled
_supported_levels = supported_levels

_validate_custom_mapping = validate_custom_mapping

_write_budget_cap = write_budget_cap
_write_budget_turn_cap = write_budget_turn_cap
_write_budget_usd_cap = write_budget_usd_cap

LEGACY_ALIASES = (
    "_read_value",
    "_write_value",
    "_delete_value",
    "_pending_value",
    "_park_value",
    "_session_turn_active",
    "_apply_session_choice",
    "_SETTINGS_KEYS",
    "_main_model_identity",
    "_session_model_identity",
    "_effective_override",
    "_VALID_LEVELS",
    "_DEFAULT_LEVEL",
    "_default_enabled",
    "_supported_levels",
    "_validate_custom_mapping",
    "_write_budget_cap",
    "_write_budget_turn_cap",
    "_write_budget_usd_cap",
)

__all__ = [
    "LEGACY_ALIASES",
    "apply_custom_thinking_mapping",
    "apply_main_model_choice",
    "apply_search_backend_choice",
    "apply_thinking_choice",
    "apply_token_budget_choice",
    "apply_turn_token_budget_choice",
    "apply_usd_budget_choice",
    "clear_custom_thinking_mapping",
    "clear_thinking_value",
    "get_custom_thinking_mapping",
    "get_main_model_override",
    "get_main_model_state",
    "get_search_backend_state",
    "get_thinking_mode",
    "get_thinking_state",
    "get_token_budget_state",
    "promote_pending_settings",
    "promote_pending_settings_sync",
    "reset_token_budget",
    "sanitize_main_model_override",
    "session_turn_active",
    "set_custom_thinking_mapping",
    "set_main_model_override",
    "set_thinking_value",
]
