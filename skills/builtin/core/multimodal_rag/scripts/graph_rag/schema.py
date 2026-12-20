"""G4/G5 relation and entity schemas for GraphRAG.

Deterministic relations and canonical entity types live here as a single source
of truth, next to the graph code that consumes them (rather than in
config/features, whose dict keys are treated as user-facing configuration).
"""

from __future__ import annotations


# --- G4 relation schema ---------------------------------------------------
# Deterministic relations with special properties live here as a single source
# of truth. Relations absent from this schema are free text: not normalised and
# not given transitive/inverse behaviour. ``keywords`` is never rewritten.
RELATION_SCHEMA: dict[str, dict] = {
    "subsidiary_of": {
        "transitive": True,
        "aliases": (
            "is_subsidiary_of",
            "subsidiary",
            "wholly_owned",
            "子公司",
            "附属公司",
            "子会社",
            "子企業",
            "자회사",
        ),
        "inverse": "has_subsidiary",
    },
    "part_of": {
        "transitive": True,
        "aliases": (
            "belongs_to",
            "component_of",
            "is_part_of",
            "contains",
            "组成部分",
            "属于",
            "包含于",
            "一部",
            "일부",
        ),
        "inverse": "contains",
    },
    "depends_on": {
        "transitive": True,
        "aliases": (
            "depends",
            "requires",
            "dependency",
            "import",
            "依赖",
            "需要",
            "引用",
            "依存",
            "의존",
        ),
    },
    "located_in": {
        "transitive": True,
        "aliases": (
            "in",
            "situated_in",
            "based_in",
            "headquartered_in",
            "位于",
            "在",
            "总部位于",
            "所在",
            "위치",
        ),
    },
    "owned_by": {
        "transitive": True,
        "aliases": (
            "acquired_by",
            "parent_company",
            "被收购",
            "隶属",
            "母公司",
            "所有",
            "소유",
        ),
        "inverse": "owns",
    },
}


def _normalise_relation_token(value: str) -> str:
    return value.strip().lower().replace(" ", "_").replace("-", "_")


def classify_relation_type(rel_type: str) -> str:
    """Map a relation keyword to a canonical schema name, else ``"other"``.

    The original ``keywords`` string is left untouched by callers; this only
    produces the value stored in the new ``relation_type`` field.
    """
    if not rel_type:
        return "other"
    normalised = _normalise_relation_token(rel_type)
    for canonical, props in RELATION_SCHEMA.items():
        if normalised == canonical or normalised in props.get("aliases", ()):
            return canonical
    return "other"


def is_transitive_relation(rel_type: str) -> bool:
    """Look up the schema's transitive flag instead of substring regex."""
    return bool(RELATION_SCHEMA.get(rel_type, {}).get("transitive", False))


def is_canonical_relation(rel_type: str) -> bool:
    """True when ``rel_type`` is a key in RELATION_SCHEMA (i.e. not free text)."""
    return rel_type in RELATION_SCHEMA


# --- G5 entity schema -----------------------------------------------------
ENTITY_SCHEMA: dict[str, dict] = {
    "company": {
        "aliases": (
            "corporation",
            "organization",
            "org",
            "company",
            "公司",
            "企业",
            "株式会社",
            "회사",
        ),
        "properties": ("founded_at", "headquarters", "ceo"),
    },
    "person": {
        "aliases": ("individual", "human", "people", "人物", "个人", "인물"),
        "properties": ("birth_date", "nationality", "occupation"),
    },
    "product": {
        "aliases": (
            "software",
            "tool",
            "service",
            "device",
            "产品",
            "製品",
            "제품",
        ),
        "properties": ("release_date", "manufacturer", "category"),
    },
    "location": {
        "aliases": ("place", "city", "country", "region", "地点", "城市", "国家", "場所", "위치"),
        "properties": ("coordinates", "country", "population"),
    },
}


def classify_entity_type(entity_type: str) -> str:
    """Map an entity type to a canonical schema name, else ``"other"``."""
    if not entity_type:
        return "other"
    normalised = entity_type.strip().lower().replace(" ", "").replace("-", "_")
    for canonical, props in ENTITY_SCHEMA.items():
        if normalised == canonical or normalised in props.get("aliases", ()):
            return canonical
    return "other"


def types_compatible_for_transitive(types: list[str]) -> bool:
    """Type-compatibility gate for transitive expansion.

    All-``other`` passes (unclassified entities are never blocked); a single
    canonical type passes; conflicting canonical types block expansion.
    """
    canonical = [t for t in types if t != "other"]
    if not canonical:
        return True
    return all(t == canonical[0] for t in canonical)
