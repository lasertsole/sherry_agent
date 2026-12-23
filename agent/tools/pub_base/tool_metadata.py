"""The one tool-metadata schema shared by every tool family.

Metadata is the contract between a tool's author and the middlewares that read
it (parallel safety, result pruning, microcompact, delegation pressure, HITL,
redaction).  Instead of each middleware keeping its own hardcoded name list,
the tool declares the facts once and :func:`ensure_tool_metadata` completes the
remaining fields at registration time.  The ``delegation_pressure`` signal is
consumed by ExecutionAdvisorGate.

Two kinds of field:

* **required** — ``scope`` and ``concurrent_safe``.  A wrong default changes
  which agent layer may see the tool or whether two calls may run at once, so
  a built-in tool must declare them explicitly.
* **optional** — everything else has a conservative default that is filled in
  when the tool is registered.  External tools (MCP servers, plugins) get a
  stricter default set instead: unknown means high-risk, non-concurrent and
  non-compactable.
"""

from __future__ import annotations

from typing import TypedDict

from langchain_core.tools import BaseTool

__all__ = [
    "DEFAULT_TOOL_METADATA",
    "MCP_TOOL_METADATA",
    "REQUIRED_FIELDS",
    "ToolMetadata",
    "ensure_tool_metadata",
]


class ToolMetadata(TypedDict, total=False):
    """Sherry's unified tool metadata schema.

    ``scope`` uses ``"main_only"`` / ``"subagent"`` / ``"both"`` for built-ins;
    the code-intel families additionally use their existing ``"code_intel"``
    and ``"subagent_only"`` values, which the inheritance policy already
    understands.  ``concurrent_safe`` is True only for read-only calls.
    """

    # ── required: built-ins must declare both ──
    scope: str
    concurrent_safe: bool

    # ── optional: filled from the defaults below ──
    destructive: bool
    side_effect_scope: str
    compactable: bool
    prune_summary: str
    delegation_pressure: str
    high_risk: bool
    idempotent: bool
    subagent_roles: list[str]
    skip_heartbeat: bool
    skip_heartbeat_actions: tuple[str, ...]


#: Conservative defaults for built-in tools.  Unknown behavior is never
#: compactable and never counted as exploration pressure.
DEFAULT_TOOL_METADATA: ToolMetadata = {
    "destructive": False,
    "side_effect_scope": "unknown",
    "compactable": False,
    "prune_summary": "",
    "delegation_pressure": "",
    "high_risk": False,
    "idempotent": False,
}

#: Stricter defaults for tools this process does not own (MCP servers etc.).
#: An unknown external tool is assumed destructive, high-risk, main-only and
#: never parallel-safe or compactable.
MCP_TOOL_METADATA: ToolMetadata = {
    **DEFAULT_TOOL_METADATA,
    "scope": "main_only",
    "concurrent_safe": False,
    "destructive": True,
    "side_effect_scope": "system",
    "high_risk": True,
}

#: A built-in tool must make these two decisions itself.
REQUIRED_FIELDS: frozenset[str] = frozenset({"scope", "concurrent_safe"})


def ensure_tool_metadata(
    tool: BaseTool,
    *,
    defaults: ToolMetadata | None = None,
) -> BaseTool:
    """Complete *tool*'s metadata in place and return it.

    Built-ins (``defaults=None``) must already declare ``scope`` and
    ``concurrent_safe``; a missing one raises instead of silently picking a
    default that could expose a dangerous tool to a child or parallelize a
    write.  Optional fields are then filled from :data:`DEFAULT_TOOL_METADATA`.

    External tools pass ``defaults=MCP_TOOL_METADATA``: every field, including
    the required ones, is filled because an MCP server cannot know Sherry's
    schema.  The hand-written ``setdefault`` block in ``mcp_plugin`` is replaced
    by this single path.
    """
    meta = getattr(tool, "metadata", None)
    if not isinstance(meta, dict):
        meta = {}
        tool.metadata = meta

    base: ToolMetadata = defaults if defaults is not None else DEFAULT_TOOL_METADATA

    if defaults is None:
        missing = [field for field in sorted(REQUIRED_FIELDS) if field not in meta]
        if missing:
            raise ValueError(
                f"Tool {tool.name!r} is missing required metadata field(s): "
                f"{', '.join(missing)}. Declare them on the tool, e.g. "
                "metadata = {'scope': 'both', 'concurrent_safe': False}."
            )

    for key, value in base.items():
        meta.setdefault(key, value)
    return tool
