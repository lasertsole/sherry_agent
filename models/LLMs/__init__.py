import importlib
from typing import Any

_MODULE_MAP = {
    "ReasoningChatOpenAI": ".reasoning_openai",
    "build_main_llm": ".main_llm",
    "build_main_llm_for_profile": ".main_llm",
    "build_auxiliary_llm": ".auxiliary_llm",
    "build_taskflow_llm": ".taskflow_llm",
    "build_compression_llm": ".compression_llm",
    "build_role_llm": ".role_llm",
    "role_family": ".role_llm",
    "role_llm_configured": ".role_llm",
    "ROLE_LLM_FAMILIES": ".role_llm",
    "NormalizingChatModel": ".reasoning_normalizer",
    "AnthropicCacheControlChatModel": ".anthropic_cache",
    "maybe_wrap_anthropic_cache": ".anthropic_cache",
    "build_reasoning_kwargs": ".reasoning_payload",
    "is_openai_reasoning_model": ".reasoning_payload",
    "is_zhipu_reasoning_model": ".reasoning_payload",
}

__all__ = list(_MODULE_MAP)  # pyright: ignore[reportUnsupportedDunderAll] — lazy via __getattr__


def __getattr__(name: str) -> Any:
    if name in _MODULE_MAP:
        module = importlib.import_module(_MODULE_MAP[name], __package__)
        attr = getattr(module, name)
        globals()[name] = attr
        return attr

    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def __dir__() -> list[str]:
    return list(__all__)
