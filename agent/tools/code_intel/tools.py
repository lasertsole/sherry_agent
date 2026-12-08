"""LangChain tool wrappers for the code intelligence index — CODE_INTEL_ROLES.

The six tools (``explore`` / ``callers`` / ``callees`` / ``impact`` / ``path`` /
``semantic_code_search``) are never registered in ``_MAIN_TOOLS_BUILDERS``;
``agent/tools/subagent/spawn/core.py`` injects them into a child agent only when
its functional role is in ``CODE_INTEL_ROLES`` (researcher / librarian /
executor / general). Each carries ``metadata={"scope": "code_intel"}`` so the
tag is visible to policy layers, and the outputs are JSON strings, matching the
rest of the tool surface.

``semantic_code_search`` is the embedding-backed, concept-level search
over the same symbol table. It is fail-open — an unavailable embedding model or
reranker degrades the result instead of failing the call.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from loguru import logger
from pydantic import BaseModel, Field, PrivateAttr

from agent.tools.pub_base.tool_utils import instantiate_tool

from config.features.agent_side import (
    CODE_INTEL,
    CODE_INTEL_SEMANTIC,
    CodeEmbedderProfile,
    CodeIntelConfig,
    CodeIntelSemanticConfig,
)
from config.path import CODE_INTEL_DIR
from models.embed_model.code import build_code_embed_model, code_embedder_enabled

from .roots import index_db_for_root, resolve_root, root_for_call

from .query import (
    CalleeInfo,
    CallerInfo,
    CodeQuery,
    ExploreResult,
    ImpactResult,
    PathResult,
)
from .semantic import SemanticSearch, build_semantic_search_tool

_DB_ENV_KEY = "SHERRY_CODE_INTEL_DB"
_SCOPE_METADATA: dict[str, Any] = {
    "scope": "code_intel",
    "concurrent_safe": True,
    "idempotent": True,
}


def _resolve_db_path(config: CodeIntelConfig, session_id: str, explicit_root: Path | None) -> str:
    """The index DB for this spawn, resolved against the session's own root."""
    root = root_for_call(explicit_root, session_id, resolve_root())
    return index_db_for_root(root, config["code_intel_index_db_path"], CODE_INTEL_DIR)


class ExploreInput(BaseModel):
    """Input for the ``explore`` tool."""

    query: str = Field(description="Concept, symbol name, or natural-language intent to explore.")


class CallersInput(BaseModel):
    """Input for the ``callers`` tool."""

    symbol: str = Field(description="Symbol name whose callers should be listed.")


class CalleesInput(BaseModel):
    """Input for the ``callees`` tool."""

    symbol: str = Field(description="Symbol name whose outgoing calls should be listed.")


class ImpactInput(BaseModel):
    """Input for the ``impact`` tool."""

    symbol: str = Field(description="Symbol name whose blast radius should be analysed.")


class PathInput(BaseModel):
    """Input for the ``path`` tool."""

    symbol_a: str = Field(description="Symbol name at the start of the path.")
    symbol_b: str = Field(description="Symbol name at the end of the path.")


class _CodeIntelTool(BaseTool):
    """Shared engine/root/config wiring for the five tools."""

    model_config = {"arbitrary_types_allowed": True}

    _engine: CodeQuery = PrivateAttr()
    _config: CodeIntelConfig = PrivateAttr()
    _root: Path = PrivateAttr()
    _explicit_root: Path | None = PrivateAttr(default=None)
    _session_id: str = PrivateAttr(default="")

    def __init__(
        self,
        engine: CodeQuery,
        config: CodeIntelConfig,
        root: Path,
        session_id: str = "",
        explicit_root: Path | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._engine = engine
        self._config = config
        self._root = root
        self._explicit_root = explicit_root
        self._session_id = session_id

    def _session_root(self) -> Path:
        """The project directory this call runs against (see :func:`root_for_call`)."""
        return root_for_call(self._explicit_root, self._session_id, self._root)

    def _run(self, *args: Any, **kwargs: Any) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    async def _arun(self, **kwargs: Any) -> str:
        """Run the blocking index/query work off the event loop."""
        return await asyncio.to_thread(lambda: self._run(**kwargs))

    def _json(self, payload: dict[str, Any]) -> str:
        return json.dumps(payload, ensure_ascii=False)


class ExploreTool(_CodeIntelTool):
    """Fuzzy intent → symbol source + immediate call paths."""

    name: str = "explore"
    description: str = (
        "Find code related to a concept, function name, or natural language query. "
        "Returns source code plus immediate callers/callees for the most relevant symbols. "
        "Use FIRST when you need to understand how something works, where it is defined, or "
        "what calls it. Falls back to terminal when no symbol matches. "
        'Example: explore("database connection pooling")'
    )
    args_schema: ArgsSchema | None = ExploreInput
    metadata: dict[str, Any] | None = {
        **_SCOPE_METADATA,
        "compactable": False,
        "prune_summary": "code explore",
    }

    def _run(self, query: str, **kwargs: Any) -> str:
        result = self._engine.explore(query, self._session_root())
        return self._json(_explore_payload(result))


class CallersTool(_CodeIntelTool):
    """List functions/methods that call a symbol."""

    name: str = "callers"
    description: str = (
        "Find all functions/methods that call the given symbol. "
        "Returns caller name, file, line, and the call site line. "
        'Example: callers("built_agent")'
    )
    args_schema: ArgsSchema | None = CallersInput
    metadata: dict[str, Any] | None = {
        **_SCOPE_METADATA,
        "compactable": True,
        "prune_summary": "callers",
    }

    def _run(self, symbol: str, **kwargs: Any) -> str:
        rows = self._engine.callers(symbol, self._session_root())
        return self._json(_callers_payload(symbol, rows))


class CalleesTool(_CodeIntelTool):
    """List functions/methods called by a symbol."""

    name: str = "callees"
    description: str = (
        "Find all functions/methods called by the given symbol. "
        "Returns callee name, resolved target file/line when known, and the call site line. "
        'Example: callees("built_agent")'
    )
    args_schema: ArgsSchema | None = CalleesInput
    metadata: dict[str, Any] | None = {
        **_SCOPE_METADATA,
        "compactable": True,
        "prune_summary": "callees",
    }

    def _run(self, symbol: str, **kwargs: Any) -> str:
        rows = self._engine.callees(symbol, self._session_root())
        return self._json(_callees_payload(symbol, rows))


class ImpactTool(_CodeIntelTool):
    """Blast radius of modifying a symbol."""

    name: str = "impact"
    description: str = (
        "Analyse the blast radius of modifying the given symbol by traversing the call graph "
        "upward (callers direction) to the configured depth. Use before refactoring to "
        "understand what might break. Each affected entry is a BFS path: `depth` is its hop "
        "count from the queried symbol and `via` is the callee name of the previous hop (the "
        "edge label on the path), not a standalone match. "
        'Example: impact("build_main_tools")'
    )
    args_schema: ArgsSchema | None = ImpactInput
    metadata: dict[str, Any] | None = {
        **_SCOPE_METADATA,
        "compactable": True,
        "prune_summary": "impact",
    }

    def _run(self, symbol: str, **kwargs: Any) -> str:
        result = self._engine.impact(symbol, self._session_root())
        return self._json(_impact_payload(result))


class PathTool(_CodeIntelTool):
    """Shortest path between two symbols across the indexed graph."""

    name: str = "path"
    description: str = (
        "Find the shortest directed path from symbol_a to symbol_b across calls, imports, "
        "inheritance and mixins (bidirectional BFS: forward from A, backward from B). "
        "Returns the hop sequence with each hop's edge type and confidence (EXTRACTED = "
        'resolved in source, INFERRED = name-only match). Use for "how does A reach B" '
        "questions and cross-module dependency chains. "
        'Example: path("UserService", "DatabasePool")'
    )
    args_schema: ArgsSchema | None = PathInput
    metadata: dict[str, Any] | None = {
        **_SCOPE_METADATA,
        "compactable": True,
        "prune_summary": "path",
    }

    def _run(self, symbol_a: str, symbol_b: str, **kwargs: Any) -> str:
        result = self._engine.path(symbol_a, symbol_b, self._session_root())
        return self._json(_path_payload(result))


def _explore_payload(result: ExploreResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "query": result.query,
        "count": len(result.entries),
        "truncated": result.truncated,
        "degraded": result.degraded,
        "results": [
            {
                "name": entry.symbol.name,
                "kind": entry.symbol.kind,
                "file": entry.symbol.file_path,
                "line_start": entry.symbol.line_start,
                "line_end": entry.symbol.line_end,
                "score": entry.symbol.score,
                "doc": entry.symbol.doc_string,
                "source": entry.source,
                "callers": entry.callers,
                "callees": entry.callees,
            }
            for entry in result.entries
        ],
    }
    if result.suggestion:
        payload["suggestion"] = result.suggestion
    return payload


def _callers_payload(symbol: str, rows: list[CallerInfo]) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "count": len(rows),
        "callers": [
            {
                "name": row.name,
                "kind": row.kind,
                "file": row.file_path,
                "line": row.line_start,
                "call_line": row.call_line,
                "confidence": row.confidence,
            }
            for row in rows
        ],
    }


def _callees_payload(symbol: str, rows: list[CalleeInfo]) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "count": len(rows),
        "callees": [
            {
                "name": row.name,
                "target_file": row.target_file,
                "target_line": row.target_line,
                "call_line": row.call_line,
                "resolved": row.resolved,
                "confidence": row.confidence,
            }
            for row in rows
        ],
    }


def _impact_payload(result: ImpactResult) -> dict[str, Any]:
    return {
        "symbol": result.root_symbol,
        "max_depth": result.max_depth,
        "count": len(result.entries),
        "truncated": result.truncated,
        "affected": [
            {
                "name": entry.symbol.name,
                "kind": entry.symbol.kind,
                "file": entry.symbol.file_path,
                "line": entry.symbol.line_start,
                "depth": entry.depth,
                "via": entry.via,
            }
            for entry in result.entries
        ],
    }


def _path_payload(result: PathResult) -> dict[str, Any]:
    return {
        "symbol_a": result.root_a,
        "symbol_b": result.root_b,
        "found": result.found,
        "truncated": result.truncated,
        "hops": [
            {
                "name": hop.symbol.name,
                "kind": hop.symbol.kind,
                "file": hop.symbol.file_path,
                "line": hop.symbol.line_start,
                "edge_type": hop.edge_type,
                "confidence": hop.edge_confidence,
            }
            for hop in result.hops
        ],
    }


def _semantic_profile(cfg: CodeIntelSemanticConfig) -> CodeEmbedderProfile | None:
    """The configured CodeEmbedder profile, or None for an illegal/BGE value."""
    name = str(cfg.get("code_intel_semantic_model", ""))
    if not name or name == "bge-m3":
        return None
    profiles = cfg.get("code_intel_semantic_profiles", {})
    return profiles.get(name)


def _semantic_enabled(cfg: CodeIntelSemanticConfig, embed_model: object | None) -> bool:
    """Whether the code-intel semantic layer may register its tool.

    Tests may inject an embedder (``embed_model``) to bypass provisioning; the
    production path is code-embedder-only — BGE is never accepted here.
    """
    mode = str(cfg.get("code_intel_semantic_enabled", "auto")).lower()
    if mode == "off":
        return False
    if str(cfg.get("code_intel_semantic_embedder", "code")).lower() not in {"code", "auto"}:
        return False
    profile = _semantic_profile(cfg)
    if profile is None:
        return False
    if embed_model is not None:
        return True
    if mode == "auto":
        return code_embedder_enabled(profile)
    return mode == "on"


def build_code_intel_tools(
    session_id: str,
    *,
    config: CodeIntelConfig | None = None,
    semantic_config: CodeIntelSemanticConfig | None = None,
    root: Path | None = None,
    db_path: str | None = None,
    embed_model: object | None = None,
    reranker: object | None = None,
) -> list[BaseTool]:
    """Build the RESEARCHER-only code intelligence tools.

    Five tools are always present (explore/callers/callees/impact/path).
    ``semantic_code_search`` is appended only when the code-intel semantic layer
    is enabled by a valid CodeEmbedder; BGE is deliberately never used here.
    Optional overrides exist for tests.
    """
    cfg = config or CODE_INTEL
    explicit_root = Path(root).resolve() if root is not None else None
    # The index DB follows the SESSION's project root: one index per project, so
    # switching projects does not rebuild a shared one (see roots.py).
    resolved_db = db_path or _resolve_db_path(cfg, session_id, explicit_root)
    try:
        engine = CodeQuery(resolved_db, cfg)
    except Exception as exc:  # noqa: BLE001 - missing tooling must not break a spawn
        logger.warning("code_intel: tools unavailable: {}", exc)
        return []
    resolved_root = resolve_root()
    tools: list[BaseTool] = [
        instantiate_tool(ExploreTool, engine, cfg, resolved_root, session_id, explicit_root),
        instantiate_tool(CallersTool, engine, cfg, resolved_root, session_id, explicit_root),
        instantiate_tool(CalleesTool, engine, cfg, resolved_root, session_id, explicit_root),
        instantiate_tool(ImpactTool, engine, cfg, resolved_root, session_id, explicit_root),
        instantiate_tool(PathTool, engine, cfg, resolved_root, session_id, explicit_root),
    ]
    sem_cfg = semantic_config or CODE_INTEL_SEMANTIC
    if not _semantic_enabled(sem_cfg, embed_model):
        return tools
    profile = _semantic_profile(sem_cfg)
    if embed_model is None:
        if profile is None:
            return tools
        embed_model = build_code_embed_model(profile)
    try:
        semantic = SemanticSearch(
            resolved_db,
            cfg,
            sem_cfg,
            embed_model=embed_model,
            reranker=reranker,
        )
        tools.append(
            build_semantic_search_tool(
                semantic, resolved_root, session_id, explicit_root=explicit_root
            )
        )
    except Exception as exc:  # noqa: BLE001 - semantic layer is additive, never fatal
        logger.warning("code_intel: semantic search unavailable: {}", exc)
    return tools
