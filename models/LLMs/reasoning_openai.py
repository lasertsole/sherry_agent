"""``ReasoningChatOpenAI`` — a ``BaseChatOpenAI`` subclass that lifts
``reasoning_content`` out of OpenAI-compatible streaming responses.

Why it exists
    ``langchain-openai`` (Chat Completions path) does **not** extract
    ``reasoning_content`` from assistant deltas — the key is dropped during
    delta → ``AIMessageChunk`` conversion (see ``_convert_delta_to_message_chunk``),
    so reasoning models behind OpenAI-compatible gateways (Zhipu bigmodel GLM,
    vLLM, siliconflow, ...) lose their chain-of-thought entirely.

    ``langchain_deepseek.ChatDeepSeek`` solves this for DeepSeek by overriding
    ``_convert_chunk_to_generation_chunk`` (streaming) and ``_create_chat_result``
    (non-streaming) to copy ``reasoning_content`` into
    ``additional_kwargs["reasoning_content"]``. This module applies the exact
    same pattern, provider-agnostic, for the generic ``openai`` provider used by
    ``main_llm.py`` (GLM via ``open.bigmodel.cn/api/paas/v4`` and friends).

    Downstream, ``models/LLMs/reasoning_normalizer.py`` folds these deltas
    cumulatively into the canonical ``reasoning_content`` key and
    ``server/service/messages.py`` streams them to the client as
    ``{"type": "reasoning"}`` chunks.
"""

from __future__ import annotations

from typing import Any

import openai
from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.chat_models import (
    agenerate_from_stream,
    generate_from_stream,
)
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_deepseek import ChatDeepSeek
from langchain_openai.chat_models.base import BaseChatOpenAI


class _AggregateForcedStreaming:
    """Aggregate a forced SSE response back into one ``ChatResult``.

    ``streaming=True`` is a LangChain CLIENT flag: the OpenAI SDK is then told
    to send ``stream=true`` even for a ``generate()`` / ``ainvoke()`` call, but
    the OpenAI chat model does NOT aggregate that SSE body — the raw
    ``AsyncStream`` reaches ``_create_chat_result`` and raises ``'AsyncStream'
    object has no attribute 'model_dump'`` (live-verified against the
    configured gateway, 2026-12-04). ``MAIN_LLM_STREAMING`` exists for proxies
    that REQUIRE streaming, so the non-streaming call sites (subagents,
    judges, compaction, tests) must keep working: consume our own stream and
    let ``langchain_core`` merge the chunks into one message. ``streaming=False``
    (the default) delegates untouched, so nothing changes unless the switch is
    on.
    """

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if not getattr(self, "streaming", False):
            # Mixin: super() resolves to BaseChatOpenAI / ChatDeepSeek on the
            # concrete class, which pyright cannot see from this body.
            return super()._generate(  # pyright: ignore[reportAttributeAccessIssue]
                messages, stop=stop, run_manager=run_manager, **kwargs
            )
        return generate_from_stream(
            self._stream(  # pyright: ignore[reportAttributeAccessIssue]
                messages, stop=stop, run_manager=run_manager, **kwargs
            )
        )

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if not getattr(self, "streaming", False):
            return await super()._agenerate(  # pyright: ignore[reportAttributeAccessIssue]
                messages, stop=stop, run_manager=run_manager, **kwargs
            )
        return await agenerate_from_stream(
            self._astream(  # pyright: ignore[reportAttributeAccessIssue]
                messages, stop=stop, run_manager=run_manager, **kwargs
            )
        )


def _inject_reasoning_content(model, input_, payload: dict) -> dict:
    """Copy each AIMessage's ``reasoning_content`` into its outgoing dict.

    ``langchain-openai``/``langchain-deepseek`` drop unknown
    ``additional_kwargs`` when converting messages, but a thinking-mode
    provider requires the assistant turn's ``reasoning_content`` back on the
    next request (DeepSeek: ``400 ... must be passed back``). Pair the assistant
    messages in order — an injected system message must not shift the mapping.
    """
    try:
        messages = model._convert_input(input_).to_messages()
    except Exception:  # noqa: BLE001 - payload construction must never fail here
        return payload
    sources = [m for m in messages if isinstance(m, AIMessage)]
    targets = [
        m
        for m in payload.get("messages") or []
        if isinstance(m, dict) and m.get("role") == "assistant"
    ]
    for source, target in zip(sources, targets):
        reasoning = (source.additional_kwargs or {}).get("reasoning_content")
        if isinstance(reasoning, str) and reasoning:
            target["reasoning_content"] = reasoning
    return payload


_TOOL_IMAGE_BLOCK_TYPES = frozenset({"image_url", "image"})


def _tool_image_payload(message: ToolMessage) -> tuple[str, list[dict[str, Any]]] | None:
    """Extract a tool message's text and image blocks, or None when it has no image."""
    content = message.content
    if not isinstance(content, list):
        return None
    images = [
        block
        for block in content
        if isinstance(block, dict) and str(block.get("type") or "") in _TOOL_IMAGE_BLOCK_TYPES
    ]
    if not images:
        return None
    text_parts = [
        str(block.get("text") or "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(part for part in text_parts if part.strip()), images


def _lift_tool_images_for_deepseek(model, input_, payload: dict) -> dict:
    """Move tool-produced images from ``role=tool`` into a trailing user message.

    ``langchain_deepseek.ChatDeepSeek._get_request_payload`` serializes every
    tool message with list content with ``json.dumps`` (its API contract for a
    text-only tool role), which turns an ``image_url`` block into text. The
    vision model therefore never sees the screenshot. Keep the tool message
    text-only and append one multimodal user turn after each contiguous tool
    result group; the model still sees the originating tool result immediately
    before the image, and tool_call_id ordering stays valid.
    """
    try:
        messages = model._convert_input(input_).to_messages()
    except Exception:  # noqa: BLE001 - payload construction must never fail here
        return payload
    lifted: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    for message in messages:
        if not isinstance(message, ToolMessage):
            continue
        extracted = _tool_image_payload(message)
        if extracted is not None:
            lifted[str(message.tool_call_id)] = extracted
    if not lifted:
        return payload
    output: list[Any] = []
    pending_text: list[str] = []
    pending_images: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal pending_text, pending_images
        if not pending_images:
            return
        summary = "; ".join(text for text in pending_text if text) or "tool returned an image"
        content: list[dict[str, Any]] = [
            {"type": "text", "text": f"Image attachment(s) from tool result(s): {summary}"}
        ]
        content.extend(pending_images)
        output.append({"role": "user", "content": content})
        pending_text = []
        pending_images = []

    for item in payload.get("messages") or []:
        if not isinstance(item, dict):
            flush()
            output.append(item)
            continue
        if item.get("role") == "tool":
            call_id = str(item.get("tool_call_id") or "")
            if call_id in lifted:
                text, images = lifted[call_id]
                new_item = dict(item)
                new_item["content"] = text or "Tool returned an image."
                output.append(new_item)
                pending_text.append(text or "tool image")
                pending_images.extend(images)
            else:
                output.append(item)
            continue
        flush()
        output.append(item)
    flush()
    payload["messages"] = output
    return payload


class ReasoningChatOpenAI(_AggregateForcedStreaming, BaseChatOpenAI):
    """``BaseChatOpenAI`` + ``reasoning_content`` capture (DeepSeek-style).

    Mirrors ``langchain_deepseek.ChatDeepSeek``: on both the streaming and
    non-streaming paths, provider reasoning deltas are copied from the raw
    response into ``additional_kwargs["reasoning_content"]`` so the project's
    ``NormalizingChatModel`` and reasoning streaming pipeline can pick them up.
    Harmless no-op for models/gateways that return no ``reasoning_content``.
    """

    def _create_chat_result(
        self,
        response: dict | openai.BaseModel,
        generation_info: dict | None = None,
    ) -> ChatResult:
        rtn = super()._create_chat_result(response, generation_info)
        if not isinstance(response, openai.BaseModel):
            return rtn
        choices = getattr(response, "choices", None)
        if choices and hasattr(choices[0].message, "reasoning_content"):
            rtn.generations[0].message.additional_kwargs["reasoning_content"] = choices[
                0
            ].message.reasoning_content
        # Some gateways (e.g. OpenRouter) expose reasoning under ``model_extra``.
        elif choices and hasattr(choices[0].message, "model_extra"):
            model_extra = choices[0].message.model_extra
            if isinstance(model_extra, dict):
                reasoning = model_extra.get("reasoning") or model_extra.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning:
                    rtn.generations[0].message.additional_kwargs["reasoning_content"] = reasoning
        return rtn

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict,
        default_chunk_class: type,
        base_generation_info: dict | None,
    ) -> ChatGenerationChunk | None:
        generation_chunk = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if (choices := chunk.get("choices")) and generation_chunk:
            delta = choices[0].get("delta", {}) if isinstance(choices[0], dict) else {}
            if isinstance(generation_chunk.message, AIMessageChunk):
                reasoning_content = delta.get("reasoning_content")
                if reasoning_content is None:
                    # Gateway variant exposing the alias key instead.
                    reasoning_content = delta.get("reasoning")
                if reasoning_content is not None:
                    generation_chunk.message.additional_kwargs["reasoning_content"] = (
                        reasoning_content
                    )
        return generation_chunk

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        return _inject_reasoning_content(self, input_, payload)


class ReasoningDeepSeekChat(_AggregateForcedStreaming, ChatDeepSeek):
    """``ChatDeepSeek`` + reasoning replay and tool-image lifting.

    DeepSeek returns ``reasoning_content`` on assistant turns and requires it
    back when the turn is replayed (thinking mode). ``ChatDeepSeek`` extracts
    the field from responses but does not put it into the request payload;
    this subclass does, which is what fixes the stalled-stream replay 400.

    ``ChatDeepSeek`` also stringifies list-shaped tool message content for its
    text-only tool role; tool-produced screenshots are lifted into a trailing
    multimodal user message so vision models receive the actual image block.
    """

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        payload = _lift_tool_images_for_deepseek(self, input_, payload)
        return _inject_reasoning_content(self, input_, payload)


def build_reasoning_aware_chat_model(config: dict[str, Any], *, provider: str | None) -> Any:
    """Build an OpenAI-compatible client with the provider's replay contract.

    This is the auxiliary/per-role twin of the main model's factory: a child
    agent often runs on ``AUXILIARY_LLM_*`` or a per-role family, and both
    clients lose the provider's reasoning contract when built generically.

    * DeepSeek MUST use :class:`ReasoningDeepSeekChat` on every family:
      ``ChatDeepSeek`` extracts ``reasoning_content`` but omits it from the
      next request, so a thinking-mode tool-call replay ends in
      ``400 ... must be passed back``.
    * GLM (Zhipu) behind the ``openai`` provider MUST use
      :class:`ReasoningChatOpenAI`: vanilla ``ChatOpenAI`` drops
      ``delta.reasoning_content`` while streaming.

    Every other family keeps ``init_chat_model``, so provider dispatch is
    unchanged.
    """
    effective_provider = str(provider or config.get("model_provider") or "").strip()
    kwargs = {key: value for key, value in config.items() if key != "model_provider"}
    if effective_provider == "deepseek":
        return ReasoningDeepSeekChat(**kwargs)
    if effective_provider == "openai":
        from models.LLMs.reasoning_payload import is_zhipu_reasoning_model

        model_name = str(config.get("model") or "")
        if model_name and is_zhipu_reasoning_model(model_name):
            return ReasoningChatOpenAI(**kwargs)
    from langchain.chat_models import init_chat_model

    return init_chat_model(**config)


__all__ = [
    "ReasoningChatOpenAI",
    "ReasoningDeepSeekChat",
    "build_reasoning_aware_chat_model",
]
