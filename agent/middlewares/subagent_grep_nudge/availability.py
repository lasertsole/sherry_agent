"""code-intel availability probe: in-memory only, never written to state_register/DB/SQLite.

Semantics:
- Probing happens the first time a middleware instance needs to decide (each child
  spawn rebuilds the instance → re-probe); if the host later installs rg/a language
  server, the next spawn automatically restores the hint.
- Observing at runtime that a code-intel tool reports itself unavailable → set this
  instance to False (silences only this child).
- Any exception is treated as "available" (the hint is advisory and must not be lost
  just because probing failed).
"""

from __future__ import annotations

from loguru import logger

#: These markers in a tool result mean the tool reports itself unavailable
#: (code-intel tools are fail-open: they return JSON text, never raise).
UNAVAILABLE_MARKERS: tuple[str, ...] = (
    '"available": false',
    "not_installed",
    "binary_missing",
    "provisioning failed",
    "unavailable",
)


def code_intel_ready() -> bool:
    """Coarse probe: whether code-intel has at least one path that yields results.

    tree-sitter is a hard pyproject dependency (tree-sitter>=0.25 + language packs);
    explore/callers/callees do not need rg — rg only affects explore's fallback
    search and search_files. Order: tree-sitter importable → True; else either the
    rg or ast-grep binary available → True.
    """
    try:
        import tree_sitter  # noqa: F401

        return True
    except Exception:  # noqa: S110 - probe failure falls through to the next path, never a misjudgement
        pass
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        if resolve_rg():
            return True
    except Exception:
        logger.debug("code-intel probe: rg resolver failed", exc_info=True)
    try:
        from agent.tools.code_intel.ast_grep.resolver import resolve_sg_binary

        return resolve_sg_binary() is not None
    except Exception:
        return False


def result_reports_unavailable(content: str) -> bool:
    """Whether the result text reports itself unavailable (case-insensitive substring markers)."""
    lowered = content.lower()
    return any(marker in lowered for marker in UNAVAILABLE_MARKERS)
