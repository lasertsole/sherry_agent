import importlib
from typing import Any

_MODULE_MAP = {
    "build_main_llm": ".LLMs",
    "build_main_llm_for_profile": ".LLMs",
    "build_auxiliary_llm": ".LLMs",
    "build_taskflow_llm": ".LLMs",
    "build_compression_llm": ".LLMs",
    "build_role_llm": ".LLMs",
    "role_family": ".LLMs",
    "role_llm_configured": ".LLMs",
    "ROLE_LLM_FAMILIES": ".LLMs",
    "NormalizingChatModel": ".LLMs",
    "AnthropicCacheControlChatModel": ".LLMs",
    "maybe_wrap_anthropic_cache": ".LLMs",
    "ReasoningChatOpenAI": ".LLMs",
    "build_reasoning_kwargs": ".LLMs",
    "is_openai_reasoning_model": ".LLMs",
    "is_zhipu_reasoning_model": ".LLMs",
    "ITTT_model": ".ITTT_model",
    "build_ittt_model": ".ITTT_model",
    "TTI_model": ".TTI_model",
    "build_tti_model": ".TTI_model",
    "VTTT_model": ".VTTT_model",
    "build_vttt_model": ".VTTT_model",
    "build_embed_model": ".embed_model",
    "build_code_embed_model": ".embed_model",
    "try_build_embed_model": ".embed_model",
    "last_embed_error": ".embed_model",
    "EmbeddingUnavailableError": ".embed_model",
    "validate_embedding_vector": ".embed_model",
    "reranker_model": ".reranker_model",
    "build_reranker_model": ".reranker_model",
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
