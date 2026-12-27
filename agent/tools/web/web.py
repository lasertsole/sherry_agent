"""The merged ``web`` tool: one surface over search and page fetch.

The model sees a single tool:

* ``web(action="search", query="...")`` — pick the configured search backend;
* ``web(action="fetch", url="...")`` — read one URL as markdown/text.

The original search/fetch implementations remain the handlers. This module only
validates the flat action-shaped arguments and delegates, so retry/backoff,
backend selection, SSRF guards, DNS pinning and output caps stay in exactly one
place. Search keeps its injected ``session_id`` because the per-session backend
choice is resolved inside the handler.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool, ToolException
from langchain_core.tools.base import ArgsSchema, ToolExceptionHandlerOutput
from pydantic import BaseModel, Field
from pydantic.fields import PrivateAttr

from agent.tools.pub_base import SessionId

from .web_fetch import build_web_fetch_tool
from .web_search import build_web_search_tool

WEB_ACTIONS: tuple[str, ...] = ("search", "fetch")

_REQUIRED: dict[str, tuple[str, ...]] = {
    "search": ("query",),
    "fetch": ("url",),
}


class WebInput(BaseModel):
    """Arguments of the merged ``web`` tool; only the action's fields are used."""

    action: str = Field(
        description=(
            "One of: search, fetch. search→query; fetch→url. "
            "Typical flow: search, pick a relevant URL, then fetch it."
        ),
        json_schema_extra={"enum": list(WEB_ACTIONS)},
    )
    query: str | None = Field(default=None, description="Search query; search.")
    url: str | None = Field(default=None, description="Absolute http(s) URL; fetch.")
    session_id: SessionId = ""


def _missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


async def _invoke_handler(handler: BaseTool, **kwargs: Any) -> Any:
    """Call an internal handler with only the arguments it accepts.

    The Tavily branch is a class-based tool (no ``coroutine`` attribute, custom
    ``_arun``); the SearXNG/unavailable/fetch branches are ``@tool``
    ``StructuredTool`` instances. Two call shapes exist:

    * an async tool exposes ``coroutine`` — call it directly with the filtered
      kwargs (this is the historical fast path);
    * a SYNCHRONOUS tool (the "neither backend configured" answer, and any
      sync ``@tool`` branch) has no coroutine. Calling its ``_arun`` directly
      raised ``StructuredTool._arun() missing 1 required keyword-only argument:
      'config'`` on LangChain 1.3 — ``ainvoke`` is the API that owns the config
      wiring, so use it and keep the schema-filtered payload.
    """
    handler_coroutine = getattr(handler, "coroutine", None)
    # Both shapes are awaitable at runtime; BaseTool._arun's own annotation is
    # loose (it may report the sync body), so the seam is typed ``Any``.
    if callable(handler_coroutine):
        target: Any = handler_coroutine
        parameters = inspect.signature(target).parameters
        accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())
        payload = {
            name: value for name, value in kwargs.items() if accepts_kwargs or name in parameters
        }
        return await target(**payload)

    schema = getattr(handler, "args_schema", None)
    schema_fields = set(getattr(schema, "model_fields", {}) or {})
    payload = {name: value for name, value in kwargs.items() if name in schema_fields}
    return await handler.ainvoke(payload)


class WebToolMerged(BaseTool):
    """Model-facing ``web`` tool over the two read-only web verbs."""

    name: str = "web"
    description: str = (
        "Search the web or fetch one page. Choose action: search→query (Tavily or "
        "SearXNG is selected automatically); fetch→url (SSRF-guarded, returns "
        "markdown/text). Typical flow: search, pick a relevant URL, then fetch it."
    )
    args_schema: ArgsSchema | None = WebInput
    handle_tool_error: bool | str | Callable[[ToolException], ToolExceptionHandlerOutput] | None = (
        True
    )
    metadata: dict[str, Any] | None = {
        "scope": "both",
        "concurrent_safe": True,
        "compactable": True,
        "prune_summary": "web",
        "delegation_pressure": "count",
        "idempotent": False,
    }

    _search_handler: BaseTool = PrivateAttr()
    _fetch_handler: BaseTool = PrivateAttr()

    def __init__(
        self,
        *,
        search_handler: BaseTool,
        fetch_handler: BaseTool,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._search_handler = search_handler
        self._fetch_handler = fetch_handler

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("web tools are asynchronous — invoke them through the agent graph")

    async def _arun(
        self,
        action: str,
        query: str | None = None,
        url: str | None = None,
        session_id: str = "",
        **kwargs: Any,
    ) -> Any:
        if action not in WEB_ACTIONS:
            return f"Error: web has unknown action '{action}'. Available: {', '.join(WEB_ACTIONS)}."

        required = _REQUIRED[action]
        missing = [name for name in required if _missing(query if name == "query" else url)]
        if missing:
            return (
                f"Error: web action='{action}': missing required parameter(s): "
                f"{', '.join(missing)}. Required: {', '.join(required)}."
            )

        # ToolException must reach BaseTool: with handle_tool_error=True it
        # becomes a ToolMessage(status="error") that the failure guardrails see.
        if action == "search":
            return await _invoke_handler(self._search_handler, query=query, session_id=session_id)
        return await _invoke_handler(self._fetch_handler, url=url)


def build_web_tool() -> BaseTool:
    """Build the single model-facing ``web`` tool over the existing handlers."""
    return WebToolMerged(
        search_handler=build_web_search_tool(),
        fetch_handler=build_web_fetch_tool(),
    )


__all__ = ["WEB_ACTIONS", "WebInput", "WebToolMerged", "build_web_tool"]
