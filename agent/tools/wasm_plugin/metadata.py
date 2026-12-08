"""Conservative metadata contract for externally supplied WASM tools.

Mirrors ``MCP_TOOL_METADATA``: a plugin is untrusted code, so every unknown
behaviour defaults to destructive/high-risk/main-only. A manifest may relax
specific fields via ``metadata`` (applied with ``setdefault`` semantics by
``ensure_tool_metadata``), but may never leave a required field undeclared.
"""

from __future__ import annotations

from agent.tools.pub_base.tool_metadata import DEFAULT_TOOL_METADATA, ToolMetadata

WASM_TOOL_METADATA: ToolMetadata = {
    **DEFAULT_TOOL_METADATA,
    "scope": "both",  # WASI sandbox is host-mediated; subagents may call too.
    "concurrent_safe": False,  # Each invocation gets its own Store (conservative).
    "destructive": False,  # No fs_write capability by default.
    "side_effect_scope": "process",
    "compactable": True,  # Structured JSON results compress well.
    "prune_summary": "wasm result",
    "delegation_pressure": "",  # Function calls are not exploration.
    "high_risk": False,
    "idempotent": False,  # Manifest may declare True for pure functions.
}

__all__ = ["WASM_TOOL_METADATA"]
