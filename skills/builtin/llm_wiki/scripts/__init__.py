"""
llm_wiki scripts package.

Cross-module references are loaded dynamically via importlib so the vendored
scripts stay independently runnable; normal package imports remain supported.
A module that fails to import is degraded in isolation: the rest of the skill
and every public name in ``__all__`` stay available.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from loguru import logger

_scripts_dir = Path(__file__).resolve().parent
_LOAD_ERRORS: dict[str, str] = {}

_LIST_ATTRS = frozenset(
    {"search_wiki", "god_nodes", "communities", "stale_pages", "ensure_entity_stubs"}
)
_BOOL_ATTRS = frozenset({"wiki_exists", "is_code_wiki_tree"})
_STR_ATTRS = frozenset({"get_wiki_subdir", "print_structure"})
_NONE_ATTRS = frozenset({"get_wiki_namespace", "set_wiki_namespace", "reset_wiki_namespace"})


class _MissingModule:
    """Stand-in that keeps the public API callable when a module cannot load."""

    def __init__(self, name: str, error: str) -> None:
        self._name = name
        self._error = error

    def __getattr__(self, attr: str):
        if attr == "WIKI_STRUCTURE":
            return {}
        if attr in _LIST_ATTRS:
            default: object = []
        elif attr in _BOOL_ATTRS:
            default = False
        elif attr in _STR_ATTRS:
            default = ""
        elif attr in _NONE_ATTRS:
            default = None
        else:
            default = {
                "success": False,
                "degraded": True,
                "error": f"llm_wiki module {self._name} unavailable: {self._error}",
            }

        def _unavailable(*_args: object, **_kwargs: object) -> object:
            logger.debug("llm_wiki: degraded call {}.{}", self._name, attr)
            return default

        return _unavailable


def _load_module(name, filename):
    """Dynamically load a module; return a degraded stand-in on failure."""
    try:
        spec = importlib.util.spec_from_file_location(name, str(_scripts_dir / filename))
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {filename}")
        mod = importlib.util.module_from_spec(spec)
        # Register before exec: dataclasses resolve ``cls.__module__`` through
        # sys.modules, which would be None for a spec-loaded module otherwise.
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        logger.debug("llm_wiki: loaded script module {}", name)
        return mod
    except Exception as exc:  # noqa: BLE001 - one optional layer must not kill the skill
        sys.modules.pop(name, None)
        _LOAD_ERRORS[name] = str(exc) or type(exc).__name__
        logger.warning("llm_wiki: module {} unavailable; degraded stub in use: {}", name, exc)
        return _MissingModule(name, _LOAD_ERRORS[name])


# Load each module independently
_core = _load_module("wiki_core", "core.py")
_search = _load_module("wiki_search", "search.py")
_ingest = _load_module("wiki_ingest", "ingest.py")
_graph = _load_module("wiki_graph", "graph.py")
_graph_query = _load_module("wiki_graph_query", "graph_query.py")
_maintenance = _load_module("wiki_maintenance", "maintenance.py")
_entities = _load_module("wiki_entities", "entities.py")
_contradictions = _load_module("wiki_contradictions", "contradictions.py")
_export = _load_module("wiki_export", "export.py")
_enrich = _load_module("wiki_enrich", "enrich.py")

# Export contents from core
get_wiki_path = _core.get_wiki_path
get_wiki_subdir = _core.get_wiki_subdir
get_wiki_namespace = _core.get_wiki_namespace
set_wiki_namespace = _core.set_wiki_namespace
reset_wiki_namespace = _core.reset_wiki_namespace
init_wiki = _core.init_wiki
wiki_exists = _core.wiki_exists
print_structure = _core.print_structure
WIKI_STRUCTURE = _core.WIKI_STRUCTURE
is_code_wiki_tree = _core.is_code_wiki_tree
migrate_legacy_llm_wiki = _core.migrate_legacy_llm_wiki

# Export contents from maintenance
rebuild_index = _maintenance.rebuild_index
rotate_log = _maintenance.rotate_log
check_index_completeness = _maintenance.check_index_completeness
stale_sources = _maintenance.stale_pages
stale_pages = _maintenance.stale_pages

# Export contents from search
search_wiki = _search.search_wiki
lint_wiki = _search.lint_wiki

# Export contents from ingest
save_source = _ingest.save_source
save_binary_source = _ingest.save_binary_source
save_search_result = _ingest.save_search_result

# Export contents from L11/L15/L16 helpers
ensure_entity_stubs = _entities.ensure_entity_stubs
enrich_entity_pages = _enrich.enrich_entity_pages
detect_contradictions = _contradictions.detect_contradictions
export_wiki = _export.export_wiki

# Export contents from the explicit graph layer
build_wiki_graph = _graph.build_wiki_graph
graph_stats = _graph.graph_stats
path = _graph_query.path
god_nodes = _graph_query.god_nodes
explain = _graph_query.explain
communities = _graph_query.communities
query_graph = _graph_query.query

__all__ = [
    "get_wiki_path",
    "get_wiki_subdir",
    "get_wiki_namespace",
    "set_wiki_namespace",
    "reset_wiki_namespace",
    "init_wiki",
    "wiki_exists",
    "print_structure",
    "WIKI_STRUCTURE",
    "is_code_wiki_tree",
    "migrate_legacy_llm_wiki",
    "rebuild_index",
    "rotate_log",
    "check_index_completeness",
    "stale_sources",
    "stale_pages",
    "search_wiki",
    "lint_wiki",
    "save_source",
    "save_binary_source",
    "save_search_result",
    "ensure_entity_stubs",
    "enrich_entity_pages",
    "detect_contradictions",
    "export_wiki",
    "build_wiki_graph",
    "graph_stats",
    "path",
    "god_nodes",
    "explain",
    "communities",
    "query_graph",
]
