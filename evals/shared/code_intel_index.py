"""Prebuild the code-intel symbol index before an eval task starts.

The product's code-intel tools refresh the tree-sitter index on their first
query. That first call is slow on a fresh checkout, so a model that tries
``explore`` once pays a visible latency spike and usually falls back to rg /
read_file. Eval drivers call :func:`prebuild_code_intel_index` on the prepared
workspace so the first ``explore``/``callers`` call is a warm read.

The helper is fail-open and imports the agent runtime lazily: an unavailable
indexer, an unsupported repo or a malformed file must never fail an eval run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["prebuild_code_intel_index"]


def prebuild_code_intel_index(
    root: str | Path, *, db_path: str | Path | None = None
) -> dict[str, Any] | None:
    """Index *root* into the code-intel DB; return a summary or ``None`` on failure.

    ``db_path`` is for the Docker-free local driver, which keeps the DB outside
    the graded work tree. The container suite passes no path so the index lands
    at the per-project ``<root>/.sherry/codeintel/index.db`` the child tools
    resolve; its patch builder already excludes ``.sherry``.
    """
    from loguru import logger

    repo = Path(root).resolve()
    try:
        from agent.tools.code_intel.indexer import CodeIndexer
        from agent.tools.code_intel.roots import index_db_for_root
        from config.features.agent_side import CODE_INTEL
        from config.path import CODE_INTEL_DIR

        target = (
            Path(db_path).expanduser().resolve()
            if db_path is not None
            else Path(
                index_db_for_root(
                    repo,
                    CODE_INTEL["code_intel_index_db_path"],
                    CODE_INTEL_DIR,
                )
            )
        )
        result = CodeIndexer(target, CODE_INTEL).index_directory(repo, force=False)
        summary: dict[str, Any] = {
            "root": str(repo),
            "db_path": str(target),
            "indexed_files": int(result.indexed_files),
            "skipped_files": int(result.skipped_files),
            "error_files": int(result.error_files),
            "total_symbols": int(result.total_symbols),
            "elapsed_s": round(float(result.elapsed_s), 2),
        }
        if summary["indexed_files"] or summary["skipped_files"]:
            logger.info(
                "code-intel prebuild: {} file(s) indexed, {} symbol(s), {} skipped, {:.1f}s ({})",
                summary["indexed_files"],
                summary["total_symbols"],
                summary["skipped_files"],
                summary["elapsed_s"],
                summary["db_path"],
            )
        else:
            logger.warning(
                "code-intel prebuild: 0 files indexed for {} (unsupported language or empty repo)",
                repo,
            )
        return summary
    except Exception as exc:  # noqa: BLE001 - prebuild is an optimization, never a gate
        logger.warning("code-intel prebuild failed for {}: {}", repo, exc)
        return None
