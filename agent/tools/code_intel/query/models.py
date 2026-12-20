"""Result models for the code_intel query engine."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class SymbolMatch:
    """A matched symbol row."""

    id: int
    name: str
    kind: str
    file_path: str
    line_start: int
    line_end: int
    score: float = 0.0
    doc_string: str | None = None


@dataclass(slots=True)
class CallerInfo:
    """One caller of a symbol."""

    name: str
    kind: str
    file_path: str
    line_start: int
    call_line: int
    confidence: str = "EXTRACTED"


@dataclass(slots=True)
class CalleeInfo:
    """One call emitted by a symbol."""

    name: str
    target_file: str | None
    target_line: int | None
    call_line: int
    resolved: bool
    confidence: str = ""


@dataclass(slots=True)
class ImportInfo:
    """One import edge (outgoing from a symbol/module, or a module-scope import)."""

    name: str
    target_file: str | None
    target_line: int | None
    line: int
    resolved: bool
    confidence: str = ""


@dataclass(slots=True)
class ImporterInfo:
    """One importer of a symbol (a module-scope importer carries ``kind="module"``)."""

    name: str
    kind: str
    file_path: str
    line: int
    resolved: bool
    confidence: str = ""


@dataclass(slots=True)
class InheritInfo:
    """One inheritance/mixin edge; ``name`` is the counterpart symbol."""

    name: str
    target_file: str | None
    target_line: int | None
    edge_type: str
    inherit_type: str
    line: int
    resolved: bool
    confidence: str = ""


@dataclass(slots=True)
class NodeDegree:
    """A symbol ranked by total resolved-graph degree."""

    symbol: SymbolMatch
    degree: int
    in_degree: int
    out_degree: int


@dataclass(slots=True)
class PathHop:
    """One node on a path; ``edge_type`` is the edge that led INTO it."""

    symbol: SymbolMatch
    edge_type: str
    edge_confidence: str


@dataclass(slots=True)
class PathResult:
    """Result of :meth:`CodeQuery.path`."""

    root_a: str
    root_b: str
    hops: list[PathHop] = field(default_factory=list)
    found: bool = False
    truncated: bool = False


@dataclass(slots=True)
class Community:
    """One Louvain / connected-component cluster of the symbol graph."""

    community_id: int
    size: int
    symbols: list[str] = field(default_factory=list)
    top_nodes: list[str] = field(default_factory=list)
    engine: str = "networkx"


@dataclass(slots=True)
class ExploreEntry:
    """Source + immediate call paths for one matched symbol."""

    symbol: SymbolMatch
    source: str
    callers: list[str] = field(default_factory=list)
    callees: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ExploreResult:
    """Result of :meth:`CodeQuery.explore`."""

    query: str
    entries: list[ExploreEntry] = field(default_factory=list)
    truncated: bool = False
    suggestion: str | None = None
    #: True when the symbol index had no match and ripgrep content search was
    #: used as a last-resort fallback (hits are reported in ``suggestion``).
    degraded: bool = False

    @property
    def found(self) -> bool:
        """True when at least one symbol matched."""
        return bool(self.entries)


@dataclass(slots=True)
class ImpactEntry:
    """One transitive caller in the blast radius."""

    symbol: SymbolMatch
    depth: int
    via: str


@dataclass(slots=True)
class ImpactResult:
    """Result of :meth:`CodeQuery.impact`."""

    root_symbol: str
    entries: list[ImpactEntry] = field(default_factory=list)
    max_depth: int = 0
    truncated: bool = False


def _confidence(resolved: object) -> str:
    """Map the stored 0/1 resolver flag onto the graphify confidence vocabulary."""
    return "EXTRACTED" if bool(resolved) else "INFERRED"
