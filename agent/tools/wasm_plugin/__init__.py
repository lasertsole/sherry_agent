"""In-process WASM plugin tools.

A plugin is a self-contained ``APP_HOME/wasm_plugins/<name>/`` directory with
a ``plugin.json`` manifest and a compiled ``module.wasm``. Plugins are
discovered at tool-build time, wrapped as ``wasm__<name>`` tools, and executed
inside a fresh wasmtime Store with capability-gated host functions, fuel and
memory ceilings (ADR-0006). Discovery failures are logged and skipped so one
bad plugin never blocks the rest (same contract as MCP).
"""

from __future__ import annotations

from langchain_core.tools import BaseTool
from loguru import logger

from agent.tools.pub_base.tool_metadata import ensure_tool_metadata

from .discovery import discover_wasm_plugins
from .host import WasmPlugin, WasmPluginError
from .metadata import WASM_TOOL_METADATA
from .tool import build_wasm_tool, json_schema_to_pydantic


def build_wasm_tools() -> list[BaseTool]:
    """Discover WASM plugins and wrap each enabled one as a BaseTool."""
    tools: list[BaseTool] = []
    for entry in discover_wasm_plugins():
        if entry.error:
            logger.warning("WASM plugin '{}' failed to load: {}", entry.name, entry.error)
            continue
        if not entry.enabled:
            logger.debug("WASM plugin '{}' is disabled", entry.name)
            continue
        if entry.plugin is None:
            logger.warning("WASM plugin '{}' has no loaded plugin object", entry.name)
            continue
        try:
            tool = build_wasm_tool(entry.plugin)
            ensure_tool_metadata(tool, defaults=WASM_TOOL_METADATA)
            tools.append(tool)
        except Exception as exc:  # noqa: BLE001 — per-plugin failure isolation
            logger.warning("WASM plugin '{}' failed to wrap: {}", entry.name, exc)
    return tools


__all__ = [
    "WASM_TOOL_METADATA",
    "WasmPlugin",
    "WasmPluginError",
    "build_wasm_tools",
    "build_wasm_tool",
    "discover_wasm_plugins",
    "json_schema_to_pydantic",
]
