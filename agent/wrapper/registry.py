"""Ordered, pluggable wrapper chain for the compiled agent graph.

``agent.core.built_agent`` compiles the LangGraph graph and then wraps it
with stream-level guards (repetition detection, context-window budget). This
module owns that chain as a mutable registry so callers and tests can insert,
remove, or replace wrappers without editing ``built_agent``.

The registry is ordered innermost-first: the first factory receives the raw
compiled graph, the next receives that wrapper, and so on. The defaults
reproduce the historical hardcoded chain in ``agent/core.py``:

1. ``RepetitionGuardWrapper(phantom_stream_guard=True)``
2. ``ContextLimitGuardWrapper(context_window=main_llm_max_tokens)``
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from langgraph.graph.state import CompiledStateGraph

from models.LLMs.main_llm import max_tokens as main_llm_max_tokens
from .context_limit import ContextLimitGuardWrapper
from .repetition_guard import RepetitionGuardWrapper

# One wrapper step: receives the current graph, returns a wrapped graph.
GraphWrapperFactory = Callable[[CompiledStateGraph], CompiledStateGraph]


def _default_repetition_guard(inner: CompiledStateGraph) -> CompiledStateGraph:
    """Innermost default: stream-level repetition interception."""
    # The wrappers are transparent proxies: they forward every attribute to the
    # inner graph (``__getattr__``) and re-implement ``astream`` / ``ainvoke``,
    # so they ARE the graph for every caller. ``cast`` records that at the one
    # boundary where a proxy is handed back as the compiled graph.
    return cast("CompiledStateGraph", RepetitionGuardWrapper(inner, phantom_stream_guard=True))


def _default_context_limit(inner: CompiledStateGraph) -> CompiledStateGraph:
    """Outermost default: context-window guard over the repetition guard."""
    return cast(
        "CompiledStateGraph",
        ContextLimitGuardWrapper(inner, context_window=main_llm_max_tokens),
    )


_DEFAULT_GRAPH_WRAPPER_FACTORIES: tuple[GraphWrapperFactory, ...] = (
    _default_repetition_guard,
    _default_context_limit,
)


class GraphWrapperRegistry:
    """Ordered factory chain with immutable snapshots (no shared mutable list).

    Each mutation publishes a fresh ``tuple``, so a caller iterating a snapshot
    while another thread registers a wrapper never observes a torn list. The
    module-level functions delegate to an injectable instance, letting tests
    isolate the chain without mutating process-global state.
    """

    def __init__(
        self, defaults: tuple[GraphWrapperFactory, ...] = _DEFAULT_GRAPH_WRAPPER_FACTORIES
    ) -> None:
        self._defaults = defaults
        self._factories = defaults

    @property
    def factories(self) -> tuple[GraphWrapperFactory, ...]:
        """Current ordered factory chain (innermost first)."""
        return self._factories

    def register(self, factory: GraphWrapperFactory, position: int | None = None) -> None:
        """Register ``factory`` (append when ``position`` is ``None``).

        An integer follows ``list.insert`` semantics (``0`` = innermost, wrapping
        the raw compiled graph directly).
        """
        if position is None:
            self._factories = (*self._factories, factory)
            return
        factories = list(self._factories)
        factories.insert(position, factory)
        self._factories = tuple(factories)

    def unregister(self, factory: GraphWrapperFactory) -> None:
        """Remove the first identity match; a non-registered factory is a no-op."""
        factories = list(self._factories)
        for index, registered in enumerate(factories):
            if registered is factory:
                del factories[index]
                self._factories = tuple(factories)
                return

    def apply(self, inner: CompiledStateGraph) -> CompiledStateGraph:
        """Wrap ``inner`` with every registered factory, innermost first."""
        wrapped = inner
        for factory in self._factories:
            wrapped = factory(wrapped)
        return wrapped

    def reset(self) -> None:
        """Restore the default factories (test isolation / explicit opt-out)."""
        self._factories = self._defaults


_default_registry = GraphWrapperRegistry(_DEFAULT_GRAPH_WRAPPER_FACTORIES)


def get_graph_wrapper_registry() -> GraphWrapperRegistry:
    """Return the active registry (injectable via :func:`set_graph_wrapper_registry`)."""
    return _default_registry


def set_graph_wrapper_registry(registry: GraphWrapperRegistry | None) -> None:
    """Inject an isolated registry, or restore the default one when ``None``."""
    global _default_registry
    _default_registry = registry if registry is not None else GraphWrapperRegistry()


def register_graph_wrapper(factory: GraphWrapperFactory, position: int | None = None) -> None:
    """Register ``factory`` in the active chain (see :meth:`GraphWrapperRegistry.register`)."""
    get_graph_wrapper_registry().register(factory, position)


def unregister_graph_wrapper(factory: GraphWrapperFactory) -> None:
    """Remove ``factory`` by identity; a non-registered factory is a no-op."""
    get_graph_wrapper_registry().unregister(factory)


def apply_graph_wrappers(inner: CompiledStateGraph) -> CompiledStateGraph:
    """Wrap ``inner`` with every registered factory, innermost first."""
    return get_graph_wrapper_registry().apply(inner)


def reset_graph_wrappers() -> None:
    """Restore the default factories (test isolation / explicit opt-out)."""
    get_graph_wrapper_registry().reset()


__all__ = [
    "GraphWrapperFactory",
    "GraphWrapperRegistry",
    "_DEFAULT_GRAPH_WRAPPER_FACTORIES",
    "_default_context_limit",
    "_default_repetition_guard",
    "apply_graph_wrappers",
    "get_graph_wrapper_registry",
    "register_graph_wrapper",
    "reset_graph_wrappers",
    "set_graph_wrapper_registry",
    "unregister_graph_wrapper",
]
