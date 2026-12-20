"""``NormalizingChatModel`` — a ``BaseChatModel`` wrapper that delegates to an
inner chat model while normalizing chain-of-thought (reasoning) output.

Why it exists
    ``main_llm.py`` / ``auxiliary_llm/core.py`` all build
    their model via ``langchain.chat_models.init_chat_model(...)`` and previously
    wrapped the result with ``.configurable_fields(temperature=ConfigurableField(id="temperature"))``.

    Reasoning models (e.g. DeepSeek's thinking mode, DeepSeek-R1 and Qwen
    reasoning variants) surface their chain-of-thought in provider-specific
    ``additional_kwargs`` keys — ``reasoning_content``, ``reasoning`` or
    ``reasoning_text`` — instead of inline ``content``. Downstream consumers
    (``server/service/messages.py``) read it exclusively from
    ``AIMessageChunk.additional_kwargs["reasoning_content"]`` and surface it as
    a ``{"type": "reasoning"}`` stream event.

    This wrapper collapses that provider variance into one canonical key so the
    rest of the codebase never has to special-case providers:

    * On full generation, any ``reasoning*`` key on the returned ``AIMessage``
      is normalized into ``additional_kwargs["reasoning_content"]``.
    * On streaming, each ``AIMessageChunk``'s ``reasoning*`` DELTA is renamed
      into ``additional_kwargs["reasoning_content"]`` verbatim (no
      accumulation).

Streaming delta contract (why chunks must carry deltas, not cumulative text)
    LangChain aggregates streamed chunks via ``AIMessageChunk.__add__``, whose
    ``merge_dicts`` helper CONCATENATES string ``additional_kwargs`` values
    (``merged[k] += v``). With per-chunk deltas that concatenation reconstructs
    the complete chain-of-thought on the aggregated final message — exactly how
    ``langchain_deepseek.ChatDeepSeek`` behaves natively. Writing cumulative
    values per chunk instead would make the aggregation concatenate every
    prefix, producing an O(n²)-duplicated blob on the final message (and on any
    consumer that accumulates per-chunk values, e.g. the stream-level
    repetition guard). Downstream consumers of the raw stream (the client)
    append each ``{"type": "reasoning"}`` chunk, which also requires deltas.

It is a genuine ``BaseChatModel`` (so ``langchain.agents.create_agent`` and the
``.with_structured_output`` / ``.bind_tools`` mechanisms keep working) that
delegates ``_generate`` / ``_agenerate`` / ``_stream`` / ``_astream`` to the
inner model. Bound kwargs such as ``temperature`` pass straight through, so
``NormalizingChatModel(inner=model).bind(temperature=...)`` behaves exactly like
the ``configurable_fields(temperature=ConfigurableField(id="temperature"))``
call it replaced.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from langchain_core.language_models.model_profile import ModelProfile

from loguru import logger
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence

from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.prompt_values import PromptValue
from pydantic import Field

_REASONING_KEYS = ("reasoning_content", "reasoning", "reasoning_text")


def _normalize_message_reasoning(message: BaseMessage) -> None:
    """Fold provider-specific reasoning keys into `reasoning_content`.

    Mutates ``message.additional_kwargs`` in place so the canonical key is
    present and stable. Existing ``reasoning_content`` wins over the aliases;
    aliases are then dropped to keep output predictable.
    """
    kwargs = dict(message.additional_kwargs or {})
    canonical = kwargs.get("reasoning_content")
    if not canonical:
        for key in _REASONING_KEYS[1:]:
            val = kwargs.get(key)
            if isinstance(val, str) and val:
                canonical = val
                break
    if isinstance(canonical, str) and canonical:
        kwargs["reasoning_content"] = canonical
    elif canonical is not None:
        kwargs["reasoning_content"] = str(canonical)
    for key in _REASONING_KEYS[1:]:
        kwargs.pop(key, None)
    message.additional_kwargs = kwargs


class NormalizingChatModel(BaseChatModel):
    """Delegate to an inner ``BaseChatModel``, normalizing reasoning output.

    Parameters
    ----------
    inner:
        The chat model to delegate generation to (e.g. the result of
        ``init_chat_model(...)`` or the local GGUF wrapper in
        ``auxiliary_llm``).
    """

    inner: BaseChatModel = Field(exclude=True)
    #: Extra request kwargs forced onto EVERY inner call. Unlike ``bind(...)``,
    #: these SURVIVE ``bind_tools`` — which returns the inner model and drops the
    #: wrapper's own binding — so provider-level options that must ride on each
    #: actual request (JSON mode's ``response_format``) live here.
    request_options: dict[str, Any] = Field(default_factory=dict, exclude=True)

    def with_request_options(self, options: dict[str, Any]) -> NormalizingChatModel:
        """A copy carrying ``options`` on every inner call (chainable)."""
        return self.model_copy(update={"request_options": {**self.request_options, **options}})

    async def reset_async_client(self) -> bool:
        """Rebuild the inner provider HTTP client after a stalled request.

        A retry on a pooled keep-alive connection that the provider or proxy
        already closed waits for the next read timeout instead of opening a new
        connection. ``LLMRetryMiddleware`` calls this after a timeout so the
        retry starts on a fresh pool. Returns False (leaving the old client
        intact) for an inner model that has no provider client to rebuild.
        """
        inner = self.inner
        attrs = (
            "client",
            "async_client",
            "root_client",
            "root_async_client",
            "http_client",
            "http_async_client",
        )
        saved = {attr: getattr(inner, attr, None) for attr in attrs if hasattr(inner, attr)}
        for attr in saved:
            try:
                setattr(inner, attr, None)
            except Exception:  # noqa: BLE001 - an immutable client is not rebuildable
                for key, value in saved.items():
                    setattr(inner, key, value)
                return False
        validate = getattr(inner, "validate_environment", None)
        if not callable(validate):
            for key, value in saved.items():
                setattr(inner, key, value)
            return False
        try:
            validate()
        except Exception:  # noqa: BLE001 - keep the old client on a failed rebuild
            for key, value in saved.items():
                setattr(inner, key, value)
            return False
        old_async = saved.get("root_async_client")
        old_sync = saved.get("root_client")
        if old_async is not None:
            try:
                await asyncio.wait_for(old_async.close(), timeout=5)
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug("provider client close skipped", exc_info=True)
        if old_sync is not None:
            try:
                old_sync.close()
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug("provider client close skipped", exc_info=True)
        return True

    def _request_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        if not self.request_options:
            return kwargs
        return {**kwargs, **self.request_options}

    @property
    def model_name(self) -> str | None:
        """Expose the inner model identity to LangChain's strategy detection.

        ``create_agent``'s AutoStrategy checks ``model_name``/``profile`` on the
        model object it receives; without this proxy the wrapper looked like an
        unknown provider and silently fell back from native structured output
        to a best-effort structured-output tool.
        """
        return (
            getattr(self.inner, "model_name", None)
            or getattr(self.inner, "model", None)
            or getattr(self.inner, "model_id", None)
        )

    def _resolve_model_profile(self) -> ModelProfile | None:
        profile = getattr(self.inner, "profile", None)
        if profile is not None:
            return profile
        resolver = getattr(self.inner, "_resolve_model_profile", None)
        if callable(resolver):
            try:
                resolved = resolver()
            except Exception:  # noqa: BLE001 - capability lookup is best effort
                return None
            return cast("ModelProfile", resolved) if isinstance(resolved, dict) else None
        return None

    @property
    def _llm_type(self) -> str:
        return f"normalizing+{self.inner._llm_type}"

    @property
    def _identifying_params(self) -> Mapping[str, Any]:
        return {
            "inner_type": self.inner._llm_type,
            **dict(getattr(self.inner, "_identifying_params", {}) or {}),
        }

    @property
    def lc_attributes(self) -> dict[str, Any]:
        return dict(self._identifying_params)

    # -- Generation ---------------------------------------------------------
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        result = self.inner._generate(
            messages, stop=stop, run_manager=run_manager, **self._request_kwargs(kwargs)
        )
        for gen in result.generations:
            _normalize_message_reasoning(gen.message)
        return result

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        result = await self.inner._agenerate(
            messages, stop=stop, run_manager=run_manager, **self._request_kwargs(kwargs)
        )
        for gen in result.generations:
            _normalize_message_reasoning(gen.message)
        return result

    # -- Streaming ----------------------------------------------------------
    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        for chunk in self.inner._stream(
            messages, stop=stop, run_manager=run_manager, **self._request_kwargs(kwargs)
        ):
            self._normalize_chunk_reasoning(chunk)
            yield chunk

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        async for chunk in self.inner._astream(
            messages, stop=stop, run_manager=run_manager, **self._request_kwargs(kwargs)
        ):
            self._normalize_chunk_reasoning(chunk)
            yield chunk

    def _normalize_chunk_reasoning(self, chunk: ChatGenerationChunk) -> None:
        """Rename a streamed reasoning DELTA onto the canonical key, verbatim.

        See the module docstring ("Streaming delta contract") for why chunks
        must carry per-chunk deltas rather than accumulated text: chunk
        aggregation concatenates string ``additional_kwargs`` values, so deltas
        reconstruct the full chain-of-thought on the final message while
        cumulative values would O(n²)-duplicate it.
        """
        msg = chunk.message
        kws = msg.additional_kwargs or {}
        delta = ""
        for key in _REASONING_KEYS:
            val = kws.get(key)
            if isinstance(val, str) and val:
                delta = val
                break
        if not delta:
            return
        for key in _REASONING_KEYS:
            kws.pop(key, None)
        kws["reasoning_content"] = delta
        msg.additional_kwargs = kws

    # -- Tool / structured-output delegation ---------------------------------
    def bind_tools(
        self,
        tools: Sequence[type | Any],
        *,
        tool_choice: Any = None,
        **kwargs: Any,
    ) -> Any:
        """Delegate tool binding to the inner model.

        With ``request_options`` set, the returned binding is re-bound with them
        AFTER tool binding (the wrapper itself is dropped here, so this is the
        only place they can be attached), and tools are marked strict — the
        OpenAI client's auto-parse path (taken when a ``response_format`` rides
        the request) rejects non-strict tools.
        """
        if self.request_options:
            kwargs = {"strict": True, **kwargs}
        bound = self.inner.bind_tools(tools, tool_choice=tool_choice, **kwargs)
        return bound.bind(**self.request_options) if self.request_options else bound

    def with_structured_output(
        self,
        schema: type | dict[str, Any],
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Delegate structured output to the inner model."""
        return self.inner.with_structured_output(schema, include_raw=include_raw, **kwargs)

    # -- Message-parsing helpers (delegate to inner to keep behaviour aligned) --
    def _convert_input(self, model_input: Any) -> PromptValue:
        return self.inner._convert_input(model_input)

    def get_num_tokens(self, text: str) -> int:
        return self.inner.get_num_tokens(text)

    def get_num_tokens_from_messages(
        self, messages: list[BaseMessage], tools: Sequence[Any] | None = None
    ) -> int:
        return self.inner.get_num_tokens_from_messages(messages, tools)


__all__ = ["NormalizingChatModel"]
