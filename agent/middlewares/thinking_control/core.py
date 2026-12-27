"""ThinkingControlMiddleware — per-session model and thinking/reasoning control.

The client's chat toolbar writes two per-session values into the state
register:

* ``StateKey.LLM_THINKING_ENABLED`` (``PUT /sessions/thinking``) — the
  thinking choice: a boolean switch, or ``"low"``/``"high"``/``"max"`` for
  always-think models whose control is a selector (glm-5 series).
* ``StateKey.LLM_MAIN_MODEL`` (``PUT /sessions/model``) — a profile descriptor
  ``{id, label, provider, model, base_url, api_key}`` picked from the client's
  env-config profiles, so THIS session runs on that model instead of the
  env-configured main LLM. Absent = follow the env config.

This middleware reads both on every main-chain model call and swaps
``request.model`` for the matching client:

* either control set → a variant built on the calling loop;
* both set → the profile's provider/model with the session's thinking variant
  (the two compose: ``build_main_llm_for_profile(..., thinking=...)``).

Design notes
    * Variants are built lazily on first use and cached per
      ``thinking-key + profile fingerprint`` — one HTTP client per
      (choice) pair, constructed on the calling loop (the loop-binding pitfall
      documented on ``build_main_llm``). This middleware instance is created
      once per compiled graph, and the graph itself is loop-keyed, so the cache
      can never straddle loops. The fingerprint (provider/model/base/key) is
      part of the key so editing a profile in the env config cannot serve a
      stale client.
    * Both flags are read from ``state_register_mem`` only — never the SQLite
      register — so no blocking I/O lands on the event loop. The HTTP layer
      writes both registers and rehydrates mem from db on read, which is what
      makes the choices survive a restart (the client re-GETs on mount).
    * Timing: the swap happens at model-call time, and the HTTP layer refuses
      writes while a turn is in flight — so a switch lands on the NEXT turn,
      never in the middle of one.
    * Frozen-memory refresh: the memory store's system-prompt snapshot is
      frozen for the session's lifetime to protect the prefix cache. A model
      switch starts a new cache namespace, and a thinking switch was measured
      to drop cache_read to 0 on an identical prefix (DeepSeek, 2026-10-22), so
      the cache is already cold. The ``before_model`` hook detects either
      switch at the first model call of a turn and reloads the snapshot +
      invalidates ``StateKey.SYSTEM_PROMPT``; the prompt then rebuilds with
      the mid-session FACTS/MEMORY/USER writes on the FIRST call, not after a
      tool-loop step.
    * Disable ladder: gateways whose server default is thinking ON need an
      explicit disable payload; ALWAYS-THINK models (glm-5 series) reject it
      with a "thinking cannot be disabled" 400. On that rejection the off request is retried
      once with the minimum thinking level ("low") and the learned capability
      is cached, so later off calls skip the failed rung. The retry keeps the
      session's model override.
    * Fail-open: any variant build failure logs a warning and returns the
      original request; the turn proceeds with the env-default model. A
      snapshot reload failure logs and leaves the cached prompt in place
      rather than replacing it with a half-read one.
"""

import hashlib
from dataclasses import dataclass
from typing import Any, Protocol

from langchain.agents.middleware import AgentMiddleware
from loguru import logger

from models.LLMs.reasoning_payload import is_thinking_disable_rejection
from runtime.session.scope import SessionScope
from runtime.session.state_keys import StateKey


#: Every thinking-level token the client may store (off + the six efforts).
#: ``off`` as a STRING is distinct from ``False``: the string names the OFF
#: level explicitly on a model whose level map defines it, while ``False`` is
#: the switch's off position (identical payloads, different provenance). The
#: set is derived from the shared config so the client and backend cannot drift.
def _thinking_level_tokens() -> frozenset[str]:
    from config.features import EXTENDED_THINKING_LEVELS

    return frozenset(EXTENDED_THINKING_LEVELS)


THINKING_LEVEL_TOKEN_SET = _thinking_level_tokens()


#: The model CONFIGURATION the session's last main-chain model call ran with,
#: per session (process-local, advisory). The memory review forks off the turn
#: and must run on the same model identity: the provider's prefix cache matches
#: on the request prefix, which is keyed on the model build. A DESCRIPTOR, not
#: the instance — the graph is rebuilt and its clients closed every turn, so a
#: captured instance can outlive its transport pool; the review builds a fresh
#: instance from this and serialises the identical body. A miss (no turn yet in
#: this process) simply means the review builds the env-default model.
_applied_model_configs: SessionScope[dict[str, Any]] = SessionScope(
    "thinking_control.applied_model_configs"
)


#: The last (thinking key, profile fingerprint, custom-mapping fingerprint)
#: applied to a session's main-chain call. PROCESS-level, not instance-level:
#: the WS turn runner calls ``built_agent(force_rebuild=True)`` every turn, so
#: a middleware instance never survives to see the previous turn and could not
#: detect a switch. ``off_floor`` is normalized to ``off`` — it is the learned
#: fallback for the same request choice, not a second user-visible switch.
_last_applied: SessionScope[tuple[str | None, str, str]] = SessionScope(
    "thinking_control.last_applied"
)


def clear_session_state(session_id: str) -> bool:
    """Drop one session's cached model descriptors and switch history (B30).

    Both dicts are keyed by session_id and had no pruning path, so a long-lived
    server retained an entry per session it ever served. Called on session purge.
    """
    removed = _applied_model_configs.pop(session_id, None) is not None
    removed |= _last_applied.pop(session_id, None) is not None
    return removed


class _ThinkingStrategy(Protocol):
    """One thinking choice → the ``build_main_llm*`` keyword arguments."""

    def kwargs(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class _SwitchStrategy:
    """The on/off switch positions (``off_floor`` is the learned fallback)."""

    enabled: bool
    floor: bool = False

    def kwargs(self) -> dict[str, Any]:
        result: dict[str, Any] = {"thinking": self.enabled}
        if self.floor:
            result["thinking_floor"] = True
        return result


@dataclass(frozen=True)
class _LevelStrategy:
    """One explicit effort level (``level:<token>``)."""

    level: str

    def kwargs(self) -> dict[str, Any]:
        return {"thinking_level": self.level}


class _EnvDefaultStrategy:
    """No explicit choice: keep ``MAIN_LLM_ENABLE_THINKING``."""

    def kwargs(self) -> dict[str, Any]:
        return {}


_ENV_DEFAULT_THINKING = _EnvDefaultStrategy()
_SWITCH_STRATEGIES: dict[str, _ThinkingStrategy] = {
    "on": _SwitchStrategy(enabled=True),
    "off": _SwitchStrategy(enabled=False),
    "off_floor": _SwitchStrategy(enabled=False, floor=True),
}
_LEVEL_PREFIX = "level:"


def _thinking_strategy(cache_key: str | None) -> _ThinkingStrategy:
    if not cache_key:
        return _ENV_DEFAULT_THINKING
    if cache_key.startswith(_LEVEL_PREFIX):
        return _LevelStrategy(cache_key.split(":", 1)[1])
    return _SWITCH_STRATEGIES.get(cache_key, _ENV_DEFAULT_THINKING)


def _mapping_signature(custom_mapping: dict | None) -> str:
    """A stable fingerprint of the session's custom wire mapping."""
    if not custom_mapping:
        return "builtin"
    return repr(sorted((str(k), repr(v)) for k, v in custom_mapping.items()))


def current_session_model_config(session_id: str | None) -> dict[str, Any] | None:
    """The model config this session's last main-chain call used, when known.

    ``{"override": profile|None, "thinking_kwargs": {...}, "temperature": float|None}``
    — everything :func:`~models.build_main_llm` / ``build_main_llm_for_profile``
    need to rebuild the same request body.
    """
    if not session_id:
        return None
    config = _applied_model_configs.get(session_id)
    return dict(config) if config is not None else None


class ThinkingControlMiddleware(AgentMiddleware):
    """Swap the per-call model for the session's model/thinking choice."""

    def __init__(self, temperature: float | None = None) -> None:
        self._temperature = temperature
        self._variants: dict[str, Any] = {}
        # Learned capability: the gateway rejects the disable payload.
        self._off_floor_learned = False

    @staticmethod
    def _thinking_kwargs(cache_key: str | None) -> dict[str, Any]:
        """``build_main_llm*`` keyword arguments for one variant key.

        An empty dict means "keep the env default" (``MAIN_LLM_ENABLE_THINKING``)
        — only reachable together with a model override, since a bare thinking
        toggle always resolves to one of the explicit keys. The mapping is a
        strategy table (2026-11-09 audit M6): adding a switch position is one
        registration, not another branch here.
        """
        return _thinking_strategy(cache_key).kwargs()

    def _build(
        self,
        cache_key: str | None,
        override: dict | None,
        custom_mapping: dict | None = None,
    ) -> Any:
        from models import build_main_llm

        thinking_kwargs = self._thinking_kwargs(cache_key)
        if override is None:
            return build_main_llm(
                temperature=self._temperature,
                custom_mapping=custom_mapping,
                **thinking_kwargs,
            )

        # models/__init__ exports lazily via __getattr__ (invisible to pyright);
        # resolving the package attribute at CALL time is the seam tests patch.
        from models import build_main_llm_for_profile  # pyright: ignore[reportAttributeAccessIssue]

        context_window: int | None = None
        raw_window = override.get("context_window")
        if raw_window:
            try:
                parsed = int(raw_window)
            except (TypeError, ValueError):
                parsed = 0
            if parsed > 0:
                context_window = parsed
        return build_main_llm_for_profile(
            provider=override.get("provider"),
            model=override["model"],
            api_key=override.get("api_key"),
            base_url=override.get("base_url"),
            context_window=context_window,
            temperature=self._temperature,
            custom_mapping=custom_mapping,
            **thinking_kwargs,
        )

    @staticmethod
    def _override_signature(override: dict | None) -> str:
        """Cache-key fragment identifying the exact profile configuration.

        Provider/model/base/key all participate: editing a profile (new key or
        gateway) must not serve the previously cached client, while two
        sessions choosing the same profile share one.
        """
        if not override:
            return "env"
        fields = "|".join(
            str(override.get(field) or "")
            for field in ("provider", "model", "base_url", "api_key", "context_window")
        )
        digest = hashlib.blake2s(fields.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
        return f"{override.get('model')}#{digest}"

    def _variant(
        self,
        cache_key: str | None,
        override: dict | None,
        custom_mapping: dict | None = None,
    ) -> Any:
        # The mapping participates in the signature: editing it must build a
        # fresh client, while two calls with the same mapping share one.
        signature = (
            f"{cache_key or 'default'}::{self._override_signature(override)}"
            f"::{_mapping_signature(custom_mapping)}"
        )
        cached = self._variants.get(signature)
        if cached is None:
            cached = self._build(cache_key, override, custom_mapping)
            self._variants[signature] = cached
        return cached

    def _cache_key_for(self, value: Any) -> str | None:
        """Map a stored thinking flag to a variant cache key (None = no swap)."""
        if isinstance(value, bool):
            if value:
                return "on"
            # After the gateway taught us it always thinks, go straight to the
            # minimum-thinking variant instead of replaying the rejected rung.
            return "off_floor" if self._off_floor_learned else "off"
        if isinstance(value, str) and value in THINKING_LEVEL_TOKEN_SET:
            return f"level:{value}"
        return None

    def _read_controls(self, session_id: str) -> tuple[str | None, dict | None, dict | None]:
        """(thinking cache key, model override, custom wire mapping) as stored.

        Mem-register only (no blocking I/O on the loop). A malformed override
        (no usable model name) is ignored, mirroring the service's validation;
        so is a custom mapping without a usable level map. PURE: recording the
        applied control is :meth:`_record_control`, so ``before_model`` can
        compare against the PREVIOUS turn before the wrap call updates it.
        """
        from runtime import state_register_mem

        desired = state_register_mem.get_state(session_id, StateKey.LLM_THINKING_ENABLED, None)
        cache_key = self._cache_key_for(desired)
        raw_override = state_register_mem.get_state(session_id, StateKey.LLM_MAIN_MODEL, None)
        override = (
            raw_override if isinstance(raw_override, dict) and raw_override.get("model") else None
        )
        raw_mapping = state_register_mem.get_state(
            session_id, StateKey.CUSTOM_THINKING_MAPPING, None
        )
        custom_mapping = (
            raw_mapping if isinstance(raw_mapping, dict) and raw_mapping.get("level_map") else None
        )
        if custom_mapping is not None:
            # The mapping names ONE provider's wire shape; it is stamped with the
            # model key at write time and must not ride into a different model.
            # Switching back re-activates it (the stored stamp is unchanged).
            from models.LLMs.model_identity import main_model_key

            stored = custom_mapping.get("model")
            if not isinstance(stored, str) or stored != main_model_key(override):
                custom_mapping = None
            else:
                custom_mapping = {
                    key: value for key, value in custom_mapping.items() if key != "model"
                }
        if cache_key is None and override is None and custom_mapping is None:
            return None, None, None
        return cache_key, override, custom_mapping

    def _control_signature(
        self,
        cache_key: str | None,
        override: dict | None,
        custom_mapping: dict | None,
    ) -> tuple[str | None, str, str]:
        """The cache-relevant identity of one request configuration.

        Thinking key + profile fingerprint (provider/model/base/key/window) +
        mapping fingerprint. Any change means the provider is looking at a
        different request configuration, so the frozen prompt may be reloaded
        without extra cache cost.
        """
        thinking = "off" if cache_key == "off_floor" else cache_key
        return (
            thinking,
            self._override_signature(override),
            _mapping_signature(custom_mapping),
        )

    def _record_control(
        self,
        session_id: str,
        cache_key: str | None,
        override: dict | None,
        custom_mapping: dict | None,
    ) -> None:
        """Record the control the wrap call is about to apply (change-only log)."""
        applied = self._control_signature(cache_key, override, custom_mapping)
        if _last_applied.get(session_id) != applied:
            logger.info(
                "Model control: session {} → model={} thinking={} (model call override)",
                session_id,
                (override or {}).get("model") or "env",
                cache_key or "env-default",
            )
            _last_applied[session_id] = applied

    @staticmethod
    def _session_id(state: Any) -> str:
        if not hasattr(state, "get"):
            return ""
        return str((state or {}).get("session_id") or "")

    def _refresh_frozen_snapshot_if_switched(self, state: Any) -> bool:
        """Reload the frozen memory snapshot when the request config changed.

        Runs as a ``before_model`` hook, i.e. BEFORE the outermost
        ``system_prompt_injection.wrap_model_call`` resolves the prompt, so the
        first model call of the switched turn already sees the new snapshot.
        A first turn has no previous control to compare (the agent's own
        ``init()`` already loaded the snapshot) and stays untouched.
        """
        session_id = self._session_id(state)
        if not session_id:
            return False

        cache_key, override, custom_mapping = self._read_controls(session_id)
        applied = self._control_signature(cache_key, override, custom_mapping)
        last = _last_applied.get(session_id)
        if last is None or last == applied:
            return False

        try:
            from agent.tools.memory import memory_store

            memory_store.load_from_store()
        except Exception:
            # Fail-open: a half-read snapshot must not replace the frozen one,
            # and a broken memory file must never break the turn.
            logger.exception(
                "ThinkingControlMiddleware: memory snapshot reload failed for session {}",
                session_id,
            )
            return False

        from runtime import state_register_db, state_register_mem

        state_register_mem.delete_state(session_id, StateKey.SYSTEM_PROMPT)
        state_register_db.delete_state(session_id, StateKey.SYSTEM_PROMPT)
        # Record now, not only in the wrap layer: an outer middleware (the
        # token budget) can short-circuit the model call, and a short-circuited
        # turn must not reload the whole memory store again next turn.
        self._record_control(session_id, cache_key, override, custom_mapping)
        logger.info(
            "ThinkingControlMiddleware: request config changed for session {} "
            "({} → {}), refreshed the frozen memory snapshot + invalidated "
            "the system prompt cache",
            session_id,
            last,
            applied,
        )
        return True

    def before_model(self, state: Any, runtime: Any = None) -> dict[str, Any] | None:
        """Sync path of the frozen-snapshot refresh (see the async sibling)."""
        self._refresh_frozen_snapshot_if_switched(state)
        return None

    async def abefore_model(self, state: Any, runtime: Any = None) -> dict[str, Any] | None:
        """Refresh the frozen memory snapshot when model/thinking switched.

        The refresh is intentionally synchronous: ``load_from_store`` takes the
        memory file lock for a few milliseconds and this runs only on an
        actual switch, never on every model call. The prompt-cache delete must
        complete before ``system_prompt_injection`` runs, and both state
        registers are synchronous.
        """
        self._refresh_frozen_snapshot_if_switched(state)
        return None

    def _maybe_swap(self, request: Any) -> tuple[Any, str | None, dict | None]:
        """Return (request, applied_thinking_key, override) — original when no-op."""
        state = getattr(request, "state", None) or {}
        session_id = state.get("session_id") if hasattr(state, "get") else None
        if not session_id:
            return request, None, None

        cache_key, override, custom_mapping = self._read_controls(session_id)
        self._record_control(session_id, cache_key, override, custom_mapping)
        if cache_key is None and override is None and custom_mapping is None:
            _applied_model_configs[session_id] = self._descriptor(None, None, None)
            return request, None, None

        try:
            variant = self._variant(cache_key, override, custom_mapping)
        except Exception as exc:
            logger.warning(
                "Model variant build failed (thinking={}, model={}), keeping env-default model: {}",
                cache_key,
                (override or {}).get("model"),
                exc,
            )
            _applied_model_configs[session_id] = self._descriptor(None, None, custom_mapping)
            return request, None, None
        _applied_model_configs[session_id] = self._descriptor(cache_key, override, custom_mapping)
        return request.override(model=variant), cache_key, override

    def _descriptor(
        self,
        cache_key: str | None,
        override: dict | None,
        custom_mapping: dict | None = None,
    ) -> dict[str, Any]:
        """The rebuildable config of the variant for ``(cache_key, override)``."""
        return {
            "override": override,
            "thinking_kwargs": self._thinking_kwargs(cache_key),
            "temperature": self._temperature,
            "custom_mapping": custom_mapping,
        }

    def _retry_with_floor(self, request: Any, handler: Any, override: dict | None) -> Any:
        """Re-run the handler with the minimum-thinking variant after the
        gateway rejected the disable payload (always-think model)."""
        self._off_floor_learned = True
        logger.info("Gateway rejects thinking-off; falling back to the minimum thinking level")
        try:
            floor_variant = self._variant("off_floor", override)
        except Exception as exc:
            logger.warning("Thinking floor variant build failed: {}", exc)
            raise
        request_state = getattr(request, "state", None)
        session_id = request_state.get("session_id") if isinstance(request_state, dict) else None
        if session_id:
            _applied_model_configs[session_id] = self._descriptor("off_floor", override)
        swapped = request.override(model=floor_variant)
        return handler(swapped)

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        swapped, cache_key, override = self._maybe_swap(request)
        if cache_key != "off" or self._off_floor_learned:
            return handler(swapped)
        try:
            return handler(swapped)
        except Exception as exc:
            if is_thinking_disable_rejection(exc):
                return self._retry_with_floor(request, handler, override)
            raise

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        swapped, cache_key, override = self._maybe_swap(request)
        if cache_key != "off" or self._off_floor_learned:
            return await handler(swapped)
        try:
            return await handler(swapped)
        except Exception as exc:
            if is_thinking_disable_rejection(exc):
                return self._retry_with_floor(request, handler, override)
            raise
