"""BaseTool wrapping tests: metadata, args_schema, lane/timeout wiring."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError

from agent.tools.pub_base.tool_metadata import REQUIRED_FIELDS
from agent.tools.wasm_plugin.metadata import WASM_TOOL_METADATA
from agent.tools.wasm_plugin.tool import build_wasm_tool, json_schema_to_pydantic

pytestmark = [pytest.mark.unit]


def test_schema_to_pydantic_required_and_optional() -> None:
    model = json_schema_to_pydantic(
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
                "tags": {"type": "array"},
            },
            "required": ["path"],
        }
    )
    obj = model(path="a.py")
    assert obj.path == "a.py"  # type: ignore[attr-defined]
    assert obj.limit == 5  # type: ignore[attr-defined]
    with pytest.raises(ValidationError):
        model()


def test_schema_to_pydantic_unknown_type_degrades_to_any() -> None:
    model = json_schema_to_pydantic(
        {"type": "object", "properties": {"weird": {"type": "unknown"}}}
    )
    obj = model(weird={"nested": [1, 2]})
    assert obj.weird == {"nested": [1, 2]}  # type: ignore[attr-defined]


def test_tool_name_and_metadata(make_plugin) -> None:
    plugin, _ = make_plugin("echo")
    tool = build_wasm_tool(plugin)
    assert tool.name == "wasm__echo"
    assert tool.description == "Test plugin echo"
    assert tool.handle_tool_error is True
    assert tool.metadata is not None
    for key in REQUIRED_FIELDS:
        assert key in tool.metadata
    assert tool.metadata["scope"] == "both"
    assert tool.metadata["compactable"] is True


def test_manifest_metadata_overrides_defaults(make_plugin) -> None:
    plugin, _ = make_plugin(
        "echo",
        manifest_overrides={"metadata": {"idempotent": True, "compactable": False}},
    )
    tool = build_wasm_tool(plugin)
    assert tool.metadata is not None
    assert tool.metadata["idempotent"] is True
    assert tool.metadata["compactable"] is False


def test_default_metadata_contract() -> None:
    assert WASM_TOOL_METADATA.get("concurrent_safe") is False
    assert WASM_TOOL_METADATA.get("destructive") is False
    assert WASM_TOOL_METADATA.get("scope") == "both"


def test_tool_invocation_goes_through_lane(make_plugin) -> None:
    plugin, _ = make_plugin("echo")
    tool = build_wasm_tool(plugin)
    result = asyncio.run(tool.ainvoke({"msg": "lane"}))
    assert "lane" in result


def test_tool_timeout_is_reported(make_plugin, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin, _ = make_plugin("echo", manifest_overrides={"timeout_ms": 1})
    tool = build_wasm_tool(plugin)

    def _slow(*args: Any, **kwargs: Any) -> None:
        import time

        time.sleep(0.5)
        return None

    monkeypatch.setattr(plugin, "invoke", _slow)
    # handle_tool_error=True converts ToolException into an error string.
    result = asyncio.run(tool.ainvoke({"msg": "x"}))
    assert "timed out" in str(result)


def test_build_wasm_tools_registers_enabled_only(
    make_plugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent.tools.wasm_plugin as wp

    plugin, directory = make_plugin("echo")
    from agent.tools.wasm_plugin.discovery import DiscoveredPlugin

    monkeypatch.setattr(
        wp,
        "discover_wasm_plugins",
        lambda: [
            DiscoveredPlugin(name="echo", directory=directory, plugin=plugin),
            DiscoveredPlugin(name="broken", directory=directory, error="bad manifest"),
        ],
    )
    tools = wp.build_wasm_tools()
    assert [t.name for t in tools] == ["wasm__echo"]
