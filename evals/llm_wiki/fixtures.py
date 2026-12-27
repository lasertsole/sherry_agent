"""Deterministic synthetic corpus for the llm-wiki eval suite.

The fixture is entirely offline: no LLM and no API key are needed. Every source
carries a unique search keyword, a deterministic ``Answer:`` line, and gold
entities; the gold pages/answers are derived from the same records so a run is
reproducible.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

Entity = tuple[str, str]


@dataclass(frozen=True)
class SourceDoc:
    """One raw article/paper plus the gold facts extracted from it."""

    name: str
    category: str
    title: str
    keyword: str
    summary: str
    facts: str
    answer: str
    entities: tuple[Entity, ...]
    tags: tuple[str, ...] = ()

    @property
    def content(self) -> str:
        """Render the raw markdown body written through ``save_source``."""
        entity_lines = "\n".join(f"- {name} ({kind})" for name, kind in self.entities)
        return (
            f"# {self.title}\n\n"
            "A fixture source for the llm-wiki eval.\n\n"
            f"## Overview\n\n"
            f"The {self.keyword} project is studied here. {self.summary}\n\n"
            f"## Entities\n\n{entity_lines}\n\n"
            f"## Facts\n\n{self.facts}\n\n"
            f"The {self.keyword} record is indexed again for retrieval.\n\n"
            f"Answer: {self.answer}\n"
        )


@dataclass(frozen=True)
class QACase:
    """A retrieval probe with gold pages and a deterministic extractive answer."""

    question: str
    keyword: str
    gold_pages: tuple[str, ...]
    gold_answer: str


SOURCES: tuple[SourceDoc, ...] = (
    SourceDoc(
        name="art-zephyr",
        category="articles",
        title="Zephyr Protocol overview",
        keyword="zephyr-protocol",
        summary="Zephyr Protocol was published by Zephyr Labs.",
        facts="Zephyr Protocol was released in 2021 and targets edge devices.",
        answer="Zephyr was released in 2021",
        entities=(("Zephyr Labs", "org"), ("Zephyr Protocol", "concept")),
        tags=("article",),
    ),
    SourceDoc(
        name="art-orion",
        category="articles",
        title="Orion Engine design",
        keyword="orion-engine",
        summary="Orion Engine is maintained by Ada Lovelace.",
        facts="Orion Engine uses Rust and ships a deterministic scheduler.",
        answer="Orion Engine uses Rust",
        entities=(("Orion Engine", "concept"), ("Ada Lovelace", "person")),
        tags=("article",),
    ),
    SourceDoc(
        name="art-kepler",
        category="articles",
        title="Kepler Array field notes",
        keyword="kepler-array",
        summary="Kepler Array is operated by the Kepler Institute.",
        facts="Kepler Array has 12 antennas and observes pulsars.",
        answer="Kepler Array has 12 antennas",
        entities=(("Kepler Institute", "org"), ("Kepler Array", "concept")),
        tags=("article",),
    ),
    SourceDoc(
        name="art-mosaic",
        category="articles",
        title="Mosaic DB internals",
        keyword="mosaic-db",
        summary="Mosaic DB stores vectors for semantic search.",
        facts="Mosaic DB stores vectors and supports HNSW indexes.",
        answer="Mosaic DB stores vectors",
        entities=(("Mosaic DB", "concept"),),
        tags=("article",),
    ),
    SourceDoc(
        name="pap-quantum",
        category="papers",
        title="Quantum Lattice paper",
        keyword="quantum-lattice",
        summary="Quantum Lattice reduces decoder error rates.",
        facts="Quantum Lattice reduces error by 30 percent on noisy qubits.",
        answer="Quantum Lattice reduces error by 30 percent",
        entities=(("Quantum Lattice", "concept"),),
        tags=("paper",),
    ),
    SourceDoc(
        name="pap-tidal",
        category="papers",
        title="Tidal Index paper",
        keyword="tidal-index",
        summary="Tidal Index is a compact approximate search index.",
        facts="Tidal Index uses HNSW graphs with quantized vectors.",
        answer="Tidal Index uses HNSW",
        entities=(("Tidal Index", "concept"),),
        tags=("paper",),
    ),
)

QA_CASES: tuple[QACase, ...] = tuple(
    QACase(
        question=f"What is the key fact about {source.keyword}?",
        keyword=source.keyword,
        gold_pages=(source.name,),
        gold_answer=source.answer,
    )
    for source in SOURCES
)

GOLD_ENTITIES: tuple[Entity, ...] = tuple(
    entity for source in SOURCES for entity in source.entities
)

# Extra pages used to exercise the four lint_findings buckets deterministically.
LINT_TAGS = ("article", "paper", "entity", "concept")
ROGUE_TAG = "unlisted-tag"


def _entities_from(value: object) -> tuple[Entity, ...]:
    """Normalize dataset entity records into ``(name, type)`` pairs."""
    entities: list[Entity] = []
    if not isinstance(value, list):
        return tuple(entities)
    for item in value:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            kind = str(item.get("type") or "unknown").strip()
        elif isinstance(item, list | tuple) and len(item) >= 2:
            name, kind = str(item[0]).strip(), str(item[1]).strip()
        else:
            continue
        if name:
            entities.append((name, kind or "unknown"))
    return tuple(entities)


def _source_from(record: dict) -> SourceDoc:
    """Build a ``SourceDoc`` from one validated dataset record."""
    name = str(record.get("name") or "").strip()
    keyword = str(record.get("keyword") or "").strip()
    answer = str(record.get("answer") or "").strip()
    if not name or not keyword or not answer:
        raise ValueError("dataset source needs name/keyword/answer")
    tags = record.get("tags") or []
    return SourceDoc(
        name=name,
        category=str(record.get("category") or "articles"),
        title=str(record.get("title") or name),
        keyword=keyword,
        summary=str(record.get("summary") or ""),
        facts=str(record.get("facts") or ""),
        answer=answer,
        entities=_entities_from(record.get("entities")),
        tags=tuple(str(tag) for tag in tags) if isinstance(tags, list) else (),
    )


def _qa_from(record: dict, source: SourceDoc) -> QACase:
    """Build a QA case from a dataset record, falling back to its source."""
    gold = record.get("gold_pages") or [source.name]
    gold_pages = tuple(str(page) for page in gold) if isinstance(gold, list) else (source.name,)
    return QACase(
        question=str(record.get("question") or f"What is the key fact about {source.keyword}?"),
        keyword=source.keyword,
        gold_pages=gold_pages,
        gold_answer=str(record.get("gold_answer") or source.answer),
    )


def load_dataset(path: Path) -> tuple[tuple[SourceDoc, ...], tuple[QACase, ...]]:
    """Parse a JSON/JSONL llm-wiki dataset into sources and QA cases."""
    text = path.read_text(encoding="utf-8")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(payload, dict):
        source_records = payload.get("sources") or []
        qa_records = payload.get("qa") or []
    elif isinstance(payload, list):
        source_records = payload
        qa_records = []
    else:
        raise ValueError("dataset must be a JSON object/list or JSONL")
    if not isinstance(source_records, list) or not isinstance(qa_records, list):
        raise ValueError("dataset sources/qa must be lists")

    sources = tuple(
        _source_from(dict(record)) for record in source_records if isinstance(record, dict)
    )
    if not sources:
        raise ValueError("dataset has no usable sources")
    by_name = {source.name: source for source in sources}
    qa_cases: list[QACase] = []
    for record in qa_records:
        if not isinstance(record, dict):
            continue
        name = str(record.get("source") or "").strip()
        source = by_name.get(name)
        if source is not None:
            qa_cases.append(_qa_from(record, source))
    if not qa_cases:
        qa_cases = [
            QACase(
                question=f"What is the key fact about {source.keyword}?",
                keyword=source.keyword,
                gold_pages=(source.name,),
                gold_answer=source.answer,
            )
            for source in sources
        ]
    return sources, tuple(qa_cases)


__all__ = [
    "GOLD_ENTITIES",
    "LINT_TAGS",
    "QA_CASES",
    "ROGUE_TAG",
    "SOURCES",
    "QACase",
    "SourceDoc",
    "load_dataset",
]
