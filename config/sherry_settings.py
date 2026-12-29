"""Project-root ``sherry.jsonc`` — application-level settings split out of ``.env``.

These settings used to live in the ``.env`` environment file (editable through
the environment-config dialog). They are stored in ``sherry.jsonc`` at the
repository root as JSON5 (comments + trailing commas allowed) and read through
this module instead of ``os.getenv`` — the environment file is no longer a
source for them.

Most settings are top-level keys. Grouped settings live in nested objects and
are addressed with dotted paths: the ``"curator"`` object holds the background
skill-maintenance settings, so ``"curator.enabled"`` resolves to the ``enabled``
leaf inside the ``"curator"`` object.

Values are typed: ``TOOL_CALL_TIMEOUT_MINUTES`` and the curator counters coerce
to numbers, the boolean switches to ``bool``, everything else to ``str``. A
missing file, a missing key, or an unparseable value falls back to the typed
default so the application always boots.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import json5

from config._home import resolve_app_home, resolve_code_root

_CODE_ROOT = Path(__file__).resolve().parents[1]
#: Shipped templates live under ``_MEIPASS`` in a frozen onedir build; the
#: frozen module's synthetic ``__file__`` is not a reliable anchor.
_TEMPLATE_ROOT = resolve_code_root(_CODE_ROOT)
# APP_HOME honours the shell's ``--sherry-home`` CLI flag (and the transitional
# SHERRY_HOME env): the packaged shell passes the flag only, so reading the
# environment alone sent this file to the READ-ONLY bundle. Shared resolver —
# see config/_home.py.
APP_HOME = resolve_app_home(_CODE_ROOT)

SHERRY_CONFIG_PATH = APP_HOME / "sherry.jsonc"


def ensure_sherry_config_file() -> None:
    """Seed ``sherry.jsonc`` from the shipped template when it is missing.

    Called at import AND from the write path: an install where the file was
    never seeded (or was deleted) must still be able to load and save the App
    Config panel instead of answering a bare HTTP 500. Never overwrites an
    existing file; a seed failure is logged (not swallowed) and left for the
    handler's structured 503.
    """
    if SHERRY_CONFIG_PATH.exists():
        return
    template = _TEMPLATE_ROOT / "sherry.jsonc"
    if template == SHERRY_CONFIG_PATH:
        return
    from loguru import logger

    if not template.is_file():
        logger.warning(
            "sherry.jsonc template not found at {} (code_root={}); seeding skipped",
            template,
            _TEMPLATE_ROOT,
        )
        return
    try:
        SHERRY_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        SHERRY_CONFIG_PATH.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    except OSError as exc:
        logger.warning(
            "Failed to seed sherry.jsonc from {} to {}: {}", template, SHERRY_CONFIG_PATH, exc
        )


# Seed the editable copy from the shipped file so the App Config panel has the
# full key list (comments included) to write into.
ensure_sherry_config_file()

# Single source of truth for accepted keys and their typed defaults. Nested
# objects in sherry.jsonc are addressed with dotted paths ("GROUP.KEY").
# Secret-class keys live in the gitignored .env / .models / .network on purpose —
# sherry.jsonc is git-tracked and must never hold an API key.
SHERRY_SETTING_DEFAULTS: dict[str, Any] = {
    "TOOL_CALL_TIMEOUT_MINUTES": 5,
    # Default cumulative-token cap for a session that never set its own
    # (0 = unlimited, the historical behaviour). A session's own cap wins; a
    # session that sets 0 stays unlimited even when this key is positive.
    "TOKEN_BUDGET_DEFAULT_CAP": 0,
    # Default per-turn cap across the main agent and all its subagents
    # (0 = unlimited). A session's own turn cap wins; 0 there is explicit.
    "TOKEN_BUDGET_DEFAULT_TURN_CAP": 0,
    # Master switch for the per-session USD hard cap. OFF by default: an
    # untouched install keeps the token-only behaviour and no USD cap is
    # enforced even if a session carries one. The operator enables it in
    # System Config → App Config; the agent middleware reads it (restart to
    # apply, like the other token-budget defaults).
    "TOKEN_BUDGET_USD_ENABLED": False,
    "LOG_LEVEL": "INFO",
    # Persisted process-level default project directory ("where the agent
    # works"). Empty = unset -> ROOT_DIR. SHERRY_PROJECT_DIR still wins over
    # this key so an operator can repoint a single launch (see
    # config/path.py::resolve_default_project_dir).
    "project_dir": "",
    "WORKSPACE_TEMPLATE_LANG": "en",
    # Per-model multimodal capability overrides, merged over the tracked
    # config/model_capabilities.json catalog:
    # {"custom-provider/my-model": {"supports_images": true}}
    "model_capabilities": {},
    # MCP servers as configured in sherry.jsonc (``mcp.servers``). The same
    # spec shape as the drop folder, consumed by agent/tools/mcp_plugin.py;
    # empty by default so an untouched install still uses only bundled/drop-folder servers.
    "mcp.servers": {},
    # Live-stream safety filter (keyword rules + optional LLM moderation).
    # OFF by default: an untouched install behaves exactly as before. These are
    # read LIVE (the System Config → Live Safety tab flips them from a switch), not only
    # at boot.
    "safety_filter.enabled": False,
    "safety_filter.llm_moderation_mode": "off",
    # Empty = no review model configured → LLM moderation stays off.
    "safety_filter.llm_moderation_model": "",
    "safety_filter.keyword_file": "sensitive_words.json",
    # Global heartbeat scheduler switch (the Heartbeat panel's toggle). Off by
    # default: the periodic heartbeat is opt-in, and the boot path reads this
    # value, so a session that never touches the switch never wakes the agent.
    "heartbeat.enabled": False,
    # User-facing extraction switches (Preset Roles → Advanced). These are the GLOBAL
    # values a session inherits; the session may override experience learning
    # and the two iteration ceilings, while flow replay compilation is
    # global-only (a session cannot override it). Defaults keep every
    # extraction path ON, exactly like the pre-switch behaviour:
    # 210 = the main agent's model-call ceiling, 150 = the subagent ceiling
    # (a child role's own lower limit still wins, so this is a cap for children).
    "extraction.skill_extraction_enabled": True,
    "extraction.flow_extraction_enabled": True,
    "extraction.iteration_budget_main": 210,
    "extraction.iteration_budget_sub": 150,
    # LangSmith tracing moved to the .network file (LANGSMITH_* keys) — it is a
    # network service, and that file is gitignored while this one is tracked.
    "curator.enabled": True,
    "curator.interval_hours": 168,
    "curator.min_idle_hours": 2,
    "curator.stale_after_days": 30,
    "curator.archive_after_days": 90,
    "curator.consolidate": True,
    "curator.prune_builtins": True,
    # User-configurable lifecycle hooks (agent/middlewares/user_hooks): the
    # master switch for the ``hooks`` section's commands. OFF by default and
    # registered here so the App Config panel can flip it and the shipped
    # sherry.jsonc stays complete; the per-event hook LISTS are read by
    # ``load_sherry_hooks`` (they are lists of objects, not scalars).
    "hooks.enabled": False,
    # Browser debug capture (System Config → App Config): console / uncaught exceptions /
    # failed requests for the agent's live browser page. The browser feature is
    # itself opt-in; this switch only controls the passive CDP domains.
    "browser.debug_capture": True,
    # Restart-recovery effect queue (runtime/effects/). OFF by default: an
    # untouched install keeps the existing boot sweepers. ``shadow_mode``
    # records intents while the original path still runs (observation only);
    # execution requires effects.enabled + worker_enabled and is disabled
    # while shadow mode is on.
    # Side-process super-agent orchestrator (superagent/ package). OFF by
    # default so an untouched install never starts the side process or exposes
    # the /internal/superagent/* loopback routes; restart required to enable.
    "superagent.enabled": False,
    "superagent.port": 3082,
    "effects.enabled": False,
    "effects.shadow_mode": False,
    "effects.worker_enabled": False,
    "effects.restart_replay": False,
    "effects.poll_interval_s": 2,
    "effects.retry_initial_s": 5,
    "effects.retry_max_s": 300,
    "effects.max_attempts": 10,
}

SHERRY_SETTING_KEYS: tuple[str, ...] = tuple(SHERRY_SETTING_DEFAULTS)

_INT_KEYS = frozenset(
    {
        "TOOL_CALL_TIMEOUT_MINUTES",
        "TOKEN_BUDGET_DEFAULT_CAP",
        "TOKEN_BUDGET_DEFAULT_TURN_CAP",
        "curator.interval_hours",
        "curator.stale_after_days",
        "curator.archive_after_days",
        "effects.poll_interval_s",
        "effects.retry_initial_s",
        "effects.retry_max_s",
        "effects.max_attempts",
        "extraction.iteration_budget_main",
        "extraction.iteration_budget_sub",
        "superagent.port",
    }
)
_FLOAT_KEYS = frozenset({"curator.min_idle_hours"})
#: Keys whose value is a JSON object (dict) rather than a scalar. The value is
#: already parsed by json5; a string form is accepted for API writes.
_OBJECT_KEYS = frozenset({"model_capabilities", "mcp.servers"})
_BOOL_KEYS = frozenset(
    {
        "safety_filter.enabled",
        "heartbeat.enabled",
        "hooks.enabled",
        "TOKEN_BUDGET_USD_ENABLED",
        "browser.debug_capture",
        "curator.enabled",
        "curator.consolidate",
        "curator.prune_builtins",
        "effects.enabled",
        "effects.shadow_mode",
        "effects.worker_enabled",
        "effects.restart_replay",
        "extraction.skill_extraction_enabled",
        "extraction.flow_extraction_enabled",
        "superagent.enabled",
    }
)


def _coerce(key: str, value: Any) -> Any:
    """Coerce a parsed value to the key's declared type."""
    if key in _OBJECT_KEYS:
        if isinstance(value, dict):
            return dict(value)
        text = str(value).strip()
        if not text:
            return {}
        parsed = json5.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError(f"{key} must be a JSON object")
        return parsed
    if key in _INT_KEYS:
        return int(value)
    if key in _FLOAT_KEYS:
        return float(value)
    if key in _BOOL_KEYS:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() == "true"
    return str(value)


def load_sherry_settings() -> dict[str, Any]:
    """Load every setting from ``sherry.jsonc`` merged over the typed defaults.

    Dotted keys resolve through their nested group object. A missing or
    unparseable file silently yields the typed defaults — the application must
    boot even when the config is absent or half-edited.
    """
    settings: dict[str, Any] = dict(SHERRY_SETTING_DEFAULTS)
    try:
        text = SHERRY_CONFIG_PATH.read_text(encoding="utf-8")
    except OSError:
        return settings
    try:
        data = json5.loads(text)
    except ValueError:
        return settings
    if not isinstance(data, dict):
        return settings
    for key in SHERRY_SETTING_KEYS:
        node: Any = data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                break
            node = node[part]
        else:
            try:
                settings[key] = _coerce(key, node)
            except (TypeError, ValueError):
                continue
            continue
        # The writer's append path (a group block missing from an older file)
        # emits the dotted key as a FLAT literal. Read it here too, otherwise
        # the value would be persisted by the UI and never seen by the loader.
        if key in data:
            try:
                settings[key] = _coerce(key, data[key])
            except (TypeError, ValueError):
                continue
    return settings


#: The list settings the API accepts (``/sherry-config/list/<key>``). A list
#: lives OUTSIDE the typed scalar registry: the consumer owns the defaults and
#: merges the user's entries (``load_sherry_list_setting``). Only these keys may
#: be written — a free-form key would let the UI author settings nobody reads.
LIST_SETTING_KEYS: tuple[str, ...] = (
    "regression_gate_allowed_executables",
    "yolo_deny_paths",
)


def load_sherry_list_setting(key: str) -> list[str]:
    """Load a top-level string-list setting from ``sherry.jsonc``.

    List settings are intentionally outside the typed scalar registry above:
    the caller owns the default and merges these user entries itself (see
    ``path_utils._get_yolo_deny_paths``). A missing file/key, a non-list
    value, or an unparseable document yields an empty list — the same
    always-boot fallback the scalar loader uses.
    """
    try:
        data = json5.loads(SHERRY_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    value = data.get(key)
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


#: Lifecycle-hook event vocabulary (``hooks.<Event>`` in sherry.jsonc). The
#: parser accepts all of them so a config written ahead of the implementation
#: validates; the dispatcher serves the Step-1 subset and logs the rest.
HOOK_EVENTS: tuple[str, ...] = (
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "Stop",
    "UserPromptSubmit",
    "SessionStart",
)

#: Fields one hook entry may carry (anything else is ignored).
_HOOK_ENTRY_KEYS: frozenset[str] = frozenset({"command", "matcher", "timeout_ms", "blocking"})


def load_sherry_hooks() -> dict[str, Any]:
    """Load the ``hooks`` section of ``sherry.jsonc``, validated.

    Shape::

        {"enabled": false, "PostToolUse": [{"command": ..., "matcher": "*",
                                            "timeout_ms": 5000, "blocking": false}]}

    Each entry needs a non-empty ``command`` (a string; split with
    ``shlex.split`` at dispatch time, never a shell) and defaults
    ``matcher="*"`` / ``timeout_ms=USER_HOOKS["default_timeout_ms"]`` /
    ``blocking=False``. ``timeout_ms`` is clamped to
    ``USER_HOOKS["max_timeout_ms"]`` and at most
    ``USER_HOOKS["max_hooks_per_event"]`` entries survive per event — extras
    are dropped with a warning.

    Fail-soft like the rest of this module: a missing key/file, a non-dict
    value or an entry without a usable command is skipped, never raised — the
    application must boot on a half-edited config. Returns
    ``{"enabled": bool, <Event>: [spec, ...]}`` with the events that carry at
    least one usable spec; an absent/disabled section yields ``{"enabled": False}``.
    """
    from config.features import USER_HOOKS

    try:
        data = json5.loads(SHERRY_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"enabled": False}
    if not isinstance(data, dict):
        return {"enabled": False}
    section = data.get("hooks")
    if not isinstance(section, dict):
        return {"enabled": False}

    result: dict[str, Any] = {"enabled": section.get("enabled") is True}
    for event in HOOK_EVENTS:
        raw_entries = section.get(event)
        if not isinstance(raw_entries, list):
            continue
        specs: list[dict[str, Any]] = []
        for raw in raw_entries:
            if not isinstance(raw, dict):
                continue
            command = raw.get("command")
            if not isinstance(command, str) or not command.strip():
                continue
            matcher = raw.get("matcher")
            timeout = raw.get("timeout_ms")
            try:
                timeout_ms = (
                    int(timeout) if timeout is not None else USER_HOOKS["default_timeout_ms"]
                )
            except (TypeError, ValueError):
                timeout_ms = USER_HOOKS["default_timeout_ms"]
            timeout_ms = max(1, min(timeout_ms, USER_HOOKS["max_timeout_ms"]))
            specs.append(
                {
                    "command": command.strip(),
                    "matcher": matcher.strip() if isinstance(matcher, str) else "*",
                    "timeout_ms": timeout_ms,
                    "blocking": raw.get("blocking") is True,
                    "unknown_keys": sorted(set(raw) - _HOOK_ENTRY_KEYS),
                }
            )
        if len(specs) > USER_HOOKS["max_hooks_per_event"]:
            # Lazy loguru import, the pattern config/path.py uses: the config
            # layer must stay importable before the logging sinks exist.
            from loguru import logger

            logger.warning(
                "sherry.jsonc hooks.{}: {} entries declared, only the first {} are kept",
                event,
                len(specs),
                USER_HOOKS["max_hooks_per_event"],
            )
            specs = specs[: USER_HOOKS["max_hooks_per_event"]]
        if specs:
            result[event] = specs
    return result


def get_sherry_setting(key: str) -> Any:
    """Return one typed setting, falling back to its default."""
    if key not in SHERRY_SETTING_DEFAULTS:
        raise KeyError(f"Unknown sherry setting: {key!r}")
    return load_sherry_settings()[key]


def parse_sherry_value(key: str, raw: str) -> Any:
    """Coerce a raw UI string into the key's typed value.

    Used by the config service when writing values back to ``sherry.jsonc``.
    Raises ``ValueError`` for values that do not fit the key's type.
    """
    if key not in SHERRY_SETTING_DEFAULTS:
        raise KeyError(f"Unknown sherry setting: {key!r}")
    return _coerce(key, raw)
