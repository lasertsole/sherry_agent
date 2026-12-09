"""Wrap a discovered ``WasmPlugin`` as a LangChain ``BaseTool``.

Every invocation is gated by the MAIN lane (ADR-0012: in-process code
execution counts against the concurrency budget just like shell/PTC), bounded
by both ``asyncio.wait_for`` and the host's fuel/memory limits, and optionally
recorded as verification evidence when the plugin declares a command pattern.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from collections.abc import Mapping

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from loguru import logger
from pydantic import BaseModel, ConfigDict, create_model

from agent.tools.pub_base.path_utils import session_workspace_root
from agent.tools.pub_base.tool_metadata import ensure_tool_metadata

from .host import WasmPlugin, WasmPluginError
from .metadata import WASM_TOOL_METADATA

_JSON_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "object": dict,
    "array": list,
    "null": type(None),
}


def json_schema_to_pydantic(schema: Mapping[str, Any]) -> type[BaseModel]:
    """Build a Pydantic args model from a plugin's object JSON Schema.

    Only the common scalar/object/array shapes are mapped. Unknown or nested
    constructs degrade to ``Any`` (fail-open on schema complexity, never on
    security). A ``required`` list marks fields mandatory.
    """
    properties = schema.get("properties", {}) or {}
    if not isinstance(properties, Mapping):
        properties = {}
    required = set(schema.get("required", []) or [])
    fields: dict[str, Any] = {}
    for key, spec in properties.items():
        spec = spec if isinstance(spec, Mapping) else {}
        annotation = _JSON_TYPES.get(str(spec.get("type", "")), Any)
        if key in required:
            fields[key] = (annotation, ...)
        else:
            fields[key] = (annotation, spec.get("default", None))
    model = create_model("WasmPluginArgs", __config__=ConfigDict(extra="allow"), **fields)
    return model


def build_wasm_tool(plugin: WasmPlugin) -> BaseTool:
    """Create one StructuredTool for a WASM plugin."""
    args_model = json_schema_to_pydantic(plugin.manifest.get("args_schema", {}))

    async def _arun(**kwargs: Any) -> str:
        session_id = str(kwargs.pop("session_id", "") or "")
        project_root = session_workspace_root(session_id) or Path.cwd()
        timeout_s = plugin.timeout_ms() / 1000.0

        from runtime.lane import LaneType, lane_slot

        try:
            async with lane_slot(LaneType.MAIN):
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        plugin.invoke,
                        kwargs,
                        session_id=session_id,
                        project_root=project_root,
                    ),
                    timeout=timeout_s,
                )
        except TimeoutError as exc:
            raise ToolException(
                f"WASM plugin '{plugin.name}' timed out ({plugin.timeout_ms()}ms)"
            ) from exc
        except WasmPluginError as exc:
            raise ToolException(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 — plugin failures must stay isolated
            logger.warning("WASM plugin {} failed: {}", plugin.name, exc)
            raise ToolException(f"WASM plugin '{plugin.name}' failed: {exc}") from exc

        _maybe_record_evidence(plugin, kwargs, result, session_id)
        return json.dumps(result, ensure_ascii=False)

    tool = StructuredTool.from_function(
        coroutine=_arun,
        name=f"wasm__{plugin.name}",
        description=str(plugin.manifest.get("description", "")),
        args_schema=args_model,
    )
    # Manifest metadata is pre-stamped; ensure_tool_metadata's setdefault
    # semantics keep explicit declarations and fill required defaults.
    declared = plugin.manifest.get("metadata", {}) or {}
    if isinstance(declared, Mapping):
        tool.metadata = {**WASM_TOOL_METADATA, **dict(declared)}
    else:
        tool.metadata = dict(WASM_TOOL_METADATA)
    ensure_tool_metadata(tool, defaults=WASM_TOOL_METADATA)
    tool.handle_tool_error = True
    return tool


def _maybe_record_evidence(
    plugin: WasmPlugin, args: Mapping[str, Any], result: Mapping[str, Any], session_id: str
) -> None:
    """Record verification evidence only when a manifest declares a command."""
    command = plugin.manifest.get("evidence_command")
    if not command or not session_id:
        return
    try:
        rendered = str(command)
        for key, value in args.items():
            rendered = rendered.replace(f"{{{key}}}", str(value))
        from agent.tools.pub_base.evidence_recorder import record_verification_evidence

        record_verification_evidence(
            rendered,
            json.dumps(result, ensure_ascii=False),
            session_id,
            sandboxed=True,  # WASM sandbox is the capability gate
        )
    except Exception as exc:  # noqa: BLE001 — evidence is fail-open
        logger.debug("WASM evidence record skipped: {}", exc)


__all__ = ["build_wasm_tool", "json_schema_to_pydantic"]
