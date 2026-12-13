"""The merged ``web`` tool: one registration, two action handlers.

The search/fetch internals have their own tests. These pin the model-facing
contract — the action enum, the required fields, parameter forwarding, and the
absence of the two old registrations.
"""

from __future__ import annotations
from tests.agent.tools._helpers import json_schema

import asyncio

import pytest
from langchain_core.tools import ToolException, tool

from agent.tools import _MAIN_TOOLS_BUILDERS
from agent.tools.web import build_web_fetch_tool, build_web_search_tool, build_web_tool
from agent.tools.web.web import WEB_ACTIONS, WebInput, WebToolMerged

pytestmark = [pytest.mark.unit]


@tool("fake_search")
async def _fake_search(query: str, session_id: str = "") -> str:
    """Return the search arguments so the test can assert forwarding."""
    return f"searched:{query}:{session_id}"


@tool("fake_fetch")
async def _fake_fetch(url: str) -> str:
    """Return the fetch URL so the test can assert forwarding."""
    return f"fetched:{url}"


@tool("fake_http_error")
async def _fake_http_error(url: str) -> str:
    """Mirror the fetch handler's HTTP-status failure contract."""
    raise ToolException(f"HTTP 404 for {url}")


def _merged() -> WebToolMerged:
    return WebToolMerged(search_handler=_fake_search, fetch_handler=_fake_fetch)


def test_only_the_merged_builder_is_registered() -> None:
    assert build_web_tool in _MAIN_TOOLS_BUILDERS
    assert build_web_search_tool not in _MAIN_TOOLS_BUILDERS
    assert build_web_fetch_tool not in _MAIN_TOOLS_BUILDERS
    assert build_web_tool().name == "web"


def test_the_model_schema_exposes_the_two_actions() -> None:
    schema = json_schema(WebInput)
    assert schema["properties"]["action"]["enum"] == ["search", "fetch"]
    assert schema["required"] == ["action"]

    tool_schema = json_schema(_merged().tool_call_schema)
    assert set(tool_schema["properties"]) == {"action", "query", "url"}
    assert "session_id" not in tool_schema["properties"]


def test_search_delegates_with_the_injected_session_id() -> None:
    result = asyncio.run(_merged()._arun(action="search", query="python cdp", session_id="sess-1"))
    assert result == "searched:python cdp:sess-1"


def test_a_synchronous_handler_is_invoked_through_ainvoke() -> None:
    """The "no backend configured" answer is a SYNC ``@tool``.

    Calling its ``_arun`` directly raised ``missing ... 'config'`` on
    LangChain 1.3; the merged tool must still return the handler's message.
    """

    @tool("fake_sync_search")
    def _sync_search(query: str) -> str:
        """Answer synchronously, like the unavailable-backend stub."""
        return f"sync:{query}"

    merged = WebToolMerged(search_handler=_sync_search, fetch_handler=_fake_fetch)

    result = asyncio.run(merged._arun(action="search", query="x", session_id="ignored"))

    assert result == "sync:x"


def test_fetch_delegates_with_the_url() -> None:
    result = asyncio.run(_merged()._arun(action="fetch", url="https://example.com"))
    assert result == "fetched:https://example.com"


@pytest.mark.parametrize(
    ("action", "kwargs", "field"),
    [
        ("search", {}, "query"),
        ("search", {"query": "  "}, "query"),
        ("fetch", {}, "url"),
        ("fetch", {"url": ""}, "url"),
    ],
)
def test_a_missing_action_field_is_a_readable_error(action, kwargs, field) -> None:
    result = asyncio.run(_merged()._arun(action=action, **kwargs))
    assert result.startswith(f"Error: web action='{action}'")
    assert field in result


def test_tool_exceptions_reach_the_tool_node() -> None:
    """The merged surface must not swallow the fetch handler's ToolException.

    BaseTool turns it into an error-status ToolMessage because the tool declares
    ``handle_tool_error=True``; swallowing it here would report an HTTP failure
    as a successful tool call.
    """
    merged = WebToolMerged(search_handler=_fake_search, fetch_handler=_fake_http_error)
    with pytest.raises(ToolException, match="HTTP 404"):
        asyncio.run(merged._arun(action="fetch", url="https://example.com/missing"))


def test_an_unknown_action_lists_the_supported_ones() -> None:
    result = asyncio.run(_merged()._arun(action="download"))
    assert "unknown action 'download'" in result
    for action in WEB_ACTIONS:
        assert action in result
