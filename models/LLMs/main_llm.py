import json
import os
from typing import Any

from config.features import LLM_CLIENT_DEFAULTS, THINKING_LEVEL_CONFIG
from config.path import load_env
from langchain.chat_models import init_chat_model
from loguru import logger
from models.LLMs.reasoning_normalizer import NormalizingChatModel
from models.LLMs.reasoning_openai import ReasoningChatOpenAI, ReasoningDeepSeekChat
from models.LLMs.reasoning_payload import (
    build_reasoning_kwargs,
    build_thinking_kwargs,
    get_thinking_budget,
    is_zhipu_reasoning_model,
)
from models.env_builder import ModelEnvBuilder, clean_client_kwargs
from models.LLMs.provider_max_output import configured_max_output, resolve_max_output_kwargs
from models.LLMs.provider_repetition_penalty import family_repetition_penalty_kwargs

#: The level a plain ON maps to (the shared declarative config).
_DEFAULT_ON_LEVEL = THINKING_LEVEL_CONFIG["default_level"]

# Load environment variables (.env, then the .network overlay — which wins)
load_env()
# ``model_provider``/``api_name`` are read verbatim (no strip) because the
# reasoning-payload dispatch consumes them directly; the builder below reads its
# own copies of the four credential vars for the client config.
api_name = os.getenv("MAIN_LLM_NAME")
model_provider = os.getenv("MAIN_LLM_PROVIDER")
max_tokens = os.getenv("MAIN_LLM_MAX_TOKEN")
if max_tokens:
    try:
        max_tokens = int(max_tokens)
    except ValueError as exc:
        # A typo ("200K") must name the variable instead of dying inside int().
        raise ValueError(
            f"MAIN_LLM_MAX_TOKEN must be an integer number of tokens, got {max_tokens!r}"
        ) from exc

# Reasoning/thinking mode is OFF by default (matching the non-reasoning
# behaviour users expect from the main LLM). Set MAIN_LLM_ENABLE_THINKING=true
# in .env to opt in. When enabled, build_reasoning_kwargs maps the switch to the
# correct reasoning payload for the configured MAIN_LLM_PROVIDER:
#   deepseek                         -> extra_body {thinking: enabled} (V3.2+ chat API)
#   openai + compatible gateways     -> reasoning_effort (o-series / gpt-5 only)
#   openai/zhipu + GLM (glm-4.5+)    -> extra_body {thinking: enabled} (bigmodel v4 API)
#   anthropic                        -> thinking + budget_tokens (claude-3-7/4/opus/sonnet only)
#   all other providers / non-reasoning models -> no-op (never a 400 crash)
# Reasoning supports tool calls; the chain-of-thought surfaces on
# AIMessageChunk.additional_kwargs["reasoning_content"] and is streamed to the
# client as {"type": "reasoning"} by server/service/messages.py (see
# reasoning_normalizer.py).
enable_thinking = os.getenv("MAIN_LLM_ENABLE_THINKING", "").strip().lower() == "true"
reasoning_effort = os.getenv("MAIN_LLM_REASONING_EFFORT")

# Output-token budget when thinking is enabled. SAME env/default as
# MaxTokensBoostMiddleware's boost base (agent/middlewares/max_tokens_boost/core.py)
# so the boost sequence always starts above the configured output cap.
OUTPUT_MAX_TOKEN = int(os.getenv("MAIN_LLM_OUTPUT_MAX_TOKEN", "8192"))

# Explicit per-request output cap (distinct from the context window above).
# Unset = do not send a field (provider default); set = validated >= 8192 (M9)
# and sent under the provider's own kwarg name.
MAX_OUTPUT_TOKENS = configured_max_output("MAIN_LLM_MAX_OUTPUT_TOKEN")


def get_max_output_tokens() -> int | None:
    """The configured main-model output cap, or None when unset (M3 seam)."""
    return MAX_OUTPUT_TOKENS


_TRUTHY_ENV_VALUES = frozenset({"true", "1", "yes"})


def _proxy_client_extras() -> dict[str, Any]:
    """Opt-in client kwargs an OpenAI-compatible proxy requires.

    Some gateways (e.g. InferHub) only accept ``stream=true`` requests and/or
    require a custom identifying header, neither of which the stock client
    sends. Both are explicit deployment switches:

    * ``MAIN_LLM_STREAMING=true|1|yes`` -> ``streaming=True``;
    * ``MAIN_LLM_DEFAULT_HEADERS`` must be a JSON object of string values
      (e.g. ``{"x-zcode-agent":"glm"}``); a malformed or non-object value is
      ignored with a warning so a header typo cannot take the model down.

    The values ride on the PRISTINE client config, so every per-session
    thinking variant (and the memory review's cache-warm rebuild) inherits
    them instead of silently dropping back to the stock request shape.
    """
    extras: dict[str, Any] = {}
    if os.getenv("MAIN_LLM_STREAMING", "").strip().lower() in _TRUTHY_ENV_VALUES:
        extras["streaming"] = True
    raw_headers = os.getenv("MAIN_LLM_DEFAULT_HEADERS", "").strip()
    if raw_headers:
        try:
            parsed = json.loads(raw_headers)
        except (TypeError, ValueError):
            logger.warning("MAIN_LLM_DEFAULT_HEADERS is not valid JSON; ignoring it")
        else:
            if isinstance(parsed, dict) and all(
                isinstance(name, str) and isinstance(value, str) for name, value in parsed.items()
            ):
                extras["default_headers"] = parsed
            else:
                logger.warning(
                    "MAIN_LLM_DEFAULT_HEADERS must be a JSON object of string values; ignoring it"
                )
    return extras


def _uses_env_gateway(provider: str | None, base_url: str | None) -> bool:
    """Whether a profile request targets the ``MAIN_LLM_*`` env gateway.

    A per-session model override or per-role profile that names a DIFFERENT
    provider or base URL keeps its own client defaults: a proxy requirement
    must never leak onto an unrelated provider. ``None`` means "inherit the
    env value", so only an explicit mismatch disqualifies the request.
    """
    env_provider = (os.getenv("MAIN_LLM_PROVIDER") or "").strip().lower()
    env_base = (os.getenv("MAIN_LLM_API_BASE") or "").strip()
    provider_ok = provider is None or (provider or "").strip().lower() == env_provider
    base_ok = base_url is None or (base_url or "").strip() == env_base
    return provider_ok and base_ok


def apply_thinking_budget(
    model_config: dict[str, Any],
    provider: str | None,
    model_name: str | None,
    enabled: bool,
    *,
    level: str | None = None,
    base_output_tokens: int | None = None,
    custom_mapping: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inflate ``max_tokens`` by the provider's thinking budget when thinking is on.

    Thinking tokens share the output budget, so the config gets headroom equal
    to :func:`get_thinking_budget`'s value. When thinking is off (or the model
    accepts no reasoning payload) the key stays ABSENT so providers keep
    applying their own default output cap. ``base_output_tokens`` lets a
    per-role profile keep its own cap instead of the MAIN env value. A custom
    mapping's own per-level headroom wins over the global table.
    """
    budget = get_thinking_budget(
        provider, model_name, enabled, level=level, custom_mapping=custom_mapping
    )
    if budget > 0:
        base = (
            base_output_tokens
            if base_output_tokens is not None
            else (MAX_OUTPUT_TOKENS or OUTPUT_MAX_TOKEN)
        )
        model_config["max_tokens"] = base + budget
    return model_config


#: Proxy-required kwargs, frozen at import like every other MAIN_LLM_* value.
_PROXY_EXTRAS: dict[str, Any] = _proxy_client_extras()

model_config: dict[str, Any] = ModelEnvBuilder(
    {
        "model_provider": "MAIN_LLM_PROVIDER",
        "model": "MAIN_LLM_NAME",
        "api_key": "MAIN_LLM_API_KEY",
        "base_url": "MAIN_LLM_API_BASE",
    },
    strip=False,
).build(
    {
        "temperature": 0,
        "max_retries": LLM_CLIENT_DEFAULTS["main_max_retries"],
        # Explicit bounded window for each LLM request (seconds).
        "timeout": LLM_CLIENT_DEFAULTS["main_timeout"],
        # Max idle gap between streamed chunks before aborting.
        "stream_chunk_timeout": LLM_CLIENT_DEFAULTS["main_stream_chunk_timeout"],
        "profile": {"max_input_tokens": max_tokens},  # Set model context window size
        **resolve_max_output_kwargs(model_provider, api_name, MAX_OUTPUT_TOKENS),
        **family_repetition_penalty_kwargs("MAIN_LLM", model_provider, api_name),
        **_PROXY_EXTRAS,
    }
)
# Pristine snapshot of the client config BEFORE the reasoning payload and the
# thinking budget are merged in. Per-session thinking variants rebuild from
# this copy (build_main_llm(thinking=...)), so flipping the switch can both
# add and remove the provider's reasoning keys without leaking the previous
# variant's payload into the next one.
_pristine_config: dict[str, Any] = dict(model_config)
# Map the universal switch to the provider-correct reasoning payload. Returns
# {} (no-op) for providers/models that don't accept one, so it never crashes.
model_config.update(
    build_reasoning_kwargs(
        provider=model_provider,
        model_name=api_name,
        enabled=enable_thinking,
        reasoning_effort=reasoning_effort,
    )
)
apply_thinking_budget(model_config, model_provider, api_name, enable_thinking)
model_config = clean_client_kwargs(model_config)


def _reasoning_for_state(
    *,
    provider: str | None,
    model_name: str | None,
    thinking: bool | None,
    thinking_level: str | None,
    thinking_floor: bool,
    custom_mapping: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool, str | None]:
    """Provider-correct reasoning kwargs for one forced thinking state.

    Returns ``(kwargs, budget_enabled, level_used)``: the caller merges the
    kwargs into the client config, inflates ``max_tokens`` when the second value
    is true, and passes ``level_used`` so the headroom can scale per level.
    ``thinking is None`` with no level keeps the env default
    (``MAIN_LLM_ENABLE_THINKING``), mirroring the module-init path; every other
    combination forces that state (same dispatch as the per-session toggle).
    """
    if thinking_level is not None:
        return (
            build_thinking_kwargs(
                provider, model_name, thinking_level, custom_mapping=custom_mapping
            ),
            True,
            thinking_level,
        )
    if thinking is True:
        return (
            build_thinking_kwargs(
                provider, model_name, _DEFAULT_ON_LEVEL, custom_mapping=custom_mapping
            ),
            True,
            _DEFAULT_ON_LEVEL,
        )
    if thinking is False:
        if thinking_floor:
            return (
                build_thinking_kwargs(
                    provider, model_name, "minimal", custom_mapping=custom_mapping
                ),
                True,
                "minimal",
            )
        return (
            build_thinking_kwargs(provider, model_name, "off", custom_mapping=custom_mapping),
            False,
            None,
        )
    if custom_mapping:
        # A custom wire mapping means every call goes through the custom map;
        # the env switch decides WHICH level it runs at.
        level = _DEFAULT_ON_LEVEL if enable_thinking else "off"
        return (
            build_thinking_kwargs(provider, model_name, level, custom_mapping=custom_mapping),
            enable_thinking,
            level,
        )
    return (
        build_reasoning_kwargs(
            provider=provider,
            model_name=model_name,
            enabled=enable_thinking,
            reasoning_effort=reasoning_effort,
        ),
        enable_thinking,
        _DEFAULT_ON_LEVEL if enable_thinking else None,
    )


def _variant_client_config(
    *,
    enabled: bool,
    level: str | None = None,
    thinking_floor: bool = False,
    custom_mapping: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Client config for a forced thinking state, env-independent.

    Rebuilt from the pristine pre-reasoning snapshot so toggling is symmetric:
    enabling adds the provider payload + budget headroom, disabling restores
    the exact config the process would have had with the switch off.

    * ``level`` pins an explicit thinking level (low/high/max) for always-think
      models whose toggle is a selector rather than a switch.
    * ``thinking_floor`` only matters with ``enabled=False``: for always-think
      models that reject the disable payload, it swaps in the minimum thinking
      level instead (the closest possible approximation of "off").
    """
    cfg = dict(_pristine_config)
    reasoning, budget_enabled, level_used = _reasoning_for_state(
        provider=model_provider,
        model_name=api_name,
        thinking=None if level is not None else enabled,
        thinking_level=level,
        thinking_floor=thinking_floor,
        custom_mapping=custom_mapping,
    )
    cfg.update(reasoning)
    apply_thinking_budget(
        cfg,
        model_provider,
        api_name,
        budget_enabled,
        level=level_used,
        custom_mapping=custom_mapping,
    )
    return clean_client_kwargs(cfg)


def _build_inner_chat_model_from(
    config: dict[str, Any],
    *,
    provider: str | None = None,
    model_name: str | None = None,
):
    """Construct an inner chat model from an explicit client config.

    GLM (Zhipu bigmodel) via the generic ``openai`` provider must use
    ``ReasoningChatOpenAI``: vanilla ``ChatOpenAI`` drops ``delta.reasoning_content``
    during streaming conversion (langchain-openai does not extract it), which
    silently kills the whole reasoning pipeline even when the thinking payload
    is sent correctly.

    ``MAIN_LLM_STREAMING`` forces the same class for ANY ``openai`` model: the
    class aggregates a forced ``streaming=True`` response back into one
    ``ChatResult`` (see ``_AggregateForcedStreaming``), so the non-streaming
    call sites keep working. With the switch off and a non-GLM model,
    ``init_chat_model`` stays the single source of truth (unchanged contract).

    ``provider``/``model_name`` default to the module-level env identity; a
    per-session model override passes its own pair so the right client class is
    chosen for THAT model, not the env one.
    """
    effective_provider = model_provider if provider is None else provider
    effective_model = api_name if model_name is None else model_name
    # A missing model identity makes ``init_chat_model(model=None)`` return a
    # ``_ConfigurableModel``, which the ``NormalizingChatModel(inner=...)``
    # field rejects with a raw pydantic "Input should be ... BaseChatModel"
    # error — the confusing failure an empty data directory produced. Name the
    # missing configuration instead; the provider/model/key are the operator's.
    if not (config.get("model") or effective_model):
        raise RuntimeError(
            "主模型未配置：MAIN_LLM_NAME 为空。请在环境配置（.models / .env）中设置 "
            "MAIN_LLM_PROVIDER、MAIN_LLM_NAME 与 MAIN_LLM_API_KEY 后重启后端。"
        )
    if "model" not in config:
        config = {**config, "model": effective_model}
        if effective_provider and "model_provider" not in config:
            config = {**config, "model_provider": effective_provider}
    if effective_provider == "openai" and (
        _PROXY_EXTRAS.get("streaming")
        or (effective_model and is_zhipu_reasoning_model(effective_model))
    ):
        kwargs = {k: v for k, v in config.items() if k != "model_provider"}
        return ReasoningChatOpenAI(**kwargs)
    if effective_provider == "deepseek":
        # DeepSeek returns reasoning_content on assistant turns and requires it
        # back on a replay; ChatDeepSeek's payload builder omits it.
        kwargs = {k: v for k, v in config.items() if k != "model_provider"}
        return ReasoningDeepSeekChat(**kwargs)
    inner = init_chat_model(**config)
    # Anthropic's prompt cache is opt-in: without explicit ``cache_control``
    # breakpoints the frozen system prompt earns nothing there. The wrapper is
    # mounted for that provider only (every other client is returned untouched).
    from models.LLMs.anthropic_cache import maybe_wrap_anthropic_cache

    return maybe_wrap_anthropic_cache(inner, effective_provider)


def _build_inner_chat_model():
    """Construct the inner chat model for ``build_main_llm``."""
    return _build_inner_chat_model_from(model_config)


def build_main_llm(
    temperature: float | None = None,
    *,
    thinking: bool | None = None,
    thinking_level: str | None = None,
    thinking_floor: bool = False,
    level: str | None = None,
    custom_mapping: dict[str, Any] | None = None,
):
    """Create a fresh LLM instance bound to the current event loop.

    The module-level ``main_llm`` singleton is created at import time on the
    main thread.  Its internal ``openai.AsyncOpenAI`` → ``httpx.AsyncClient``
    transport pool contains ``asyncio.Lock`` objects that are bound to the
    event loop active at creation time.  When the subagent daemon thread
    tries to use this same client via ``agent.ainvoke()``, those locks
    deadlock silently.

    Call this factory from any async context (e.g. the subagent daemon
    thread) to get a fresh instance whose transport pool is correctly
    bound to the *current* event loop.

    ``thinking`` forces the reasoning payload for THIS instance regardless of
    the ``MAIN_LLM_ENABLE_THINKING`` env default: ``True``/``False`` build the
    thinking-on/off client variant (same provider dispatch, symmetric on/off
    configs), ``None`` keeps the env-derived default. Used by the per-session
    thinking toggle (ThinkingControlMiddleware). With ``thinking=False`` and
    ``thinking_floor=True`` the variant carries the MINIMUM thinking level for
    always-think models that reject the disable payload. ``thinking_level`` (or
    its unified alias ``level``) pins an explicit level instead — any of the
    seven (off/minimal/low/medium/high/xhigh/max); the declarative engine
    clamps it to the nearest level the model actually accepts.
    """
    thinking_level = thinking_level or level
    if thinking is None and thinking_level is None:
        inner = _build_inner_chat_model()
    else:
        inner = _build_inner_chat_model_from(
            _variant_client_config(
                enabled=bool(thinking),
                level=thinking_level,
                thinking_floor=thinking_floor,
                custom_mapping=custom_mapping,
            )
        )
    model = NormalizingChatModel(inner=inner)
    if temperature is not None:
        model = model.bind(temperature=temperature)
    return model


def _profile_client_config(
    *,
    provider: str | None,
    model: str,
    api_key: str | None = None,
    base_url: str | None = None,
    context_window: int | None = None,
    max_output_tokens: int | None = None,
    custom_mapping: dict[str, Any] | None = None,
    thinking: bool | None = None,
    thinking_level: str | None = None,
    thinking_floor: bool = False,
) -> dict[str, Any]:
    """Client config for an explicit model identity (session override).

    Provider/model replace the env identity; a missing provider or credential
    falls back to the ``MAIN_LLM_*`` env value, so an override that only names
    a different model keeps the configured gateway and key. Thinking handling
    mirrors the env path via :func:`_reasoning_for_state`. ``max_output_tokens``
    lets a subagent's per-role profile carry its own output cap; ``None`` keeps
    the env family's ``MAX_OUTPUT_TOKENS``.
    """
    effective_provider = provider or model_provider
    output_tokens = max_output_tokens if max_output_tokens is not None else MAX_OUTPUT_TOKENS
    config: dict[str, Any] = clean_client_kwargs(
        {
            "model_provider": effective_provider,
            "model": model,
            "api_key": api_key if api_key is not None else os.getenv("MAIN_LLM_API_KEY"),
            "base_url": base_url if base_url is not None else os.getenv("MAIN_LLM_API_BASE"),
            "temperature": 0,
            "max_retries": LLM_CLIENT_DEFAULTS["main_max_retries"],
            "timeout": LLM_CLIENT_DEFAULTS["main_timeout"],
            "stream_chunk_timeout": LLM_CLIENT_DEFAULTS["main_stream_chunk_timeout"],
            "profile": {"max_input_tokens": context_window if context_window else max_tokens},
            **resolve_max_output_kwargs(effective_provider, model, output_tokens),
            **family_repetition_penalty_kwargs("MAIN_LLM", effective_provider, model),
        }
    )
    # A profile that INHERITS the env gateway still talks to the same proxy, so
    # it needs the same transport switches; one naming another provider/base
    # keeps its own defaults.
    if _uses_env_gateway(effective_provider, base_url):
        config.update(_PROXY_EXTRAS)
    reasoning, budget_enabled, level_used = _reasoning_for_state(
        provider=effective_provider,
        model_name=model,
        thinking=thinking,
        thinking_level=thinking_level,
        thinking_floor=thinking_floor,
        custom_mapping=custom_mapping,
    )
    config.update(reasoning)
    apply_thinking_budget(
        config,
        effective_provider,
        model,
        budget_enabled,
        level=level_used,
        base_output_tokens=output_tokens,
        custom_mapping=custom_mapping,
    )
    return config


def build_main_llm_for_profile(
    *,
    provider: str | None,
    model: str,
    api_key: str | None = None,
    base_url: str | None = None,
    context_window: int | None = None,
    max_output_tokens: int | None = None,
    temperature: float | None = None,
    thinking: bool | None = None,
    thinking_level: str | None = None,
    thinking_floor: bool = False,
    level: str | None = None,
    custom_mapping: dict[str, Any] | None = None,
):
    """Build a main-LLM instance for an explicit identity (session override).

    Same contract as :func:`build_main_llm` — a fresh instance bound to the
    calling loop, wrapped in ``NormalizingChatModel``, optionally temperature-
    bound — but provider/model/credentials come from the caller (the client's
    env-config profile) instead of the ``MAIN_LLM_*`` env vars. Missing
    credentials fall back to the env values, so an override that only changes
    the model name keeps the configured gateway and key.

    Thinking handling mirrors the env path: ``thinking``/``thinking_level``/
    ``thinking_floor`` force that state for THIS model, ``None`` keeps the
    ``MAIN_LLM_ENABLE_THINKING`` default. The context window
    (``profile.max_input_tokens``) stays the env's ``MAIN_LLM_MAX_TOKEN``: the
    token guard reads that process-wide value, it is not a per-profile knob.
    ``max_output_tokens`` is the subagent role profile's own cap; ``None`` keeps
    the env family's output budget.
    """
    effective_provider = provider or model_provider
    config = _profile_client_config(
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        custom_mapping=custom_mapping,
        thinking=thinking,
        thinking_level=thinking_level,
        thinking_floor=thinking_floor,
    )
    inner = _build_inner_chat_model_from(config, provider=effective_provider, model_name=model)
    model_obj = NormalizingChatModel(inner=inner)
    if temperature is not None:
        model_obj = model_obj.bind(temperature=temperature)
    return model_obj


def build_fallback_chain():
    """Build the model fallback chain from ``FALLBACK_LLM_{i}_*`` env vars.

    Reads ``FALLBACK_LLM_{i}_{PROVIDER,NAME,API_KEY,API_BASE}`` for i = 1..
    and stops at the first missing NAME. PROVIDER defaults to ``openai``
    (OpenAI-compatible gateways). Candidates are plain client objects — no
    network I/O happens here; a candidate whose provider client cannot be
    constructed is skipped with a warning so an optional fallback never
    breaks agent startup.
    """
    from pub.types.llm import FallbackCandidate

    chain: list[FallbackCandidate] = []
    index = 1
    while True:
        name = os.getenv(f"FALLBACK_LLM_{index}_NAME")
        if not name:
            break
        provider = os.getenv(f"FALLBACK_LLM_{index}_PROVIDER") or "openai"
        candidate_config: dict[str, Any] = {
            "model_provider": provider,
            "model": name,
            "api_key": os.getenv(f"FALLBACK_LLM_{index}_API_KEY"),
            "base_url": os.getenv(f"FALLBACK_LLM_{index}_API_BASE"),
            "temperature": 0,
            "max_retries": LLM_CLIENT_DEFAULTS["fallback_max_retries"],
            "timeout": LLM_CLIENT_DEFAULTS["fallback_timeout"],
        }
        candidate_config = clean_client_kwargs(candidate_config)
        try:
            # Same decorator chain as the primary path: GLM/DeepSeek keep
            # reasoning_content round-trips and Anthropic keeps cache_control.
            inner = _build_inner_chat_model_from(
                candidate_config, provider=provider, model_name=name
            )
        except Exception as exc:
            logger.warning("Skipping unusable fallback LLM {} ({}): {}", index, name, exc)
            index += 1
            continue
        chain.append(
            FallbackCandidate(
                provider=provider, model_name=name, model=NormalizingChatModel(inner=inner)
            )
        )
        index += 1
    return chain
