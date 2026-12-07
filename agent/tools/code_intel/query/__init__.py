"""Public surface of the code_intel query engine (stable re-exports).

The implementation lives in sibling modules; every consumer keeps importing
``CodeQuery`` and the result models from this package (or from
``agent.tools.code_intel``), so the 2026-12-07 split changed no import path.
"""

from __future__ import annotations

from .cache import _cached_query as _cached_query
from .core import CodeQuery
from .models import (
    CalleeInfo,
    CallerInfo,
    Community,
    ExploreEntry,
    ExploreResult,
    ImpactEntry,
    ImpactResult,
    ImportInfo,
    ImporterInfo,
    InheritInfo,
    NodeDegree,
    PathHop,
    PathResult,
    SymbolMatch,
)
from .scoring import _KIND_PRIORITY as _KIND_PRIORITY
from .scoring import _score as _score
from .scoring import _tokenize as _tokenize

__all__ = [
    "CodeQuery",
    "SymbolMatch",
    "CallerInfo",
    "CalleeInfo",
    "ImportInfo",
    "ImporterInfo",
    "InheritInfo",
    "NodeDegree",
    "PathHop",
    "PathResult",
    "Community",
    "ExploreEntry",
    "ExploreResult",
    "ImpactEntry",
    "ImpactResult",
]
