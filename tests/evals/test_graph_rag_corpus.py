"""Unit tests for the synthetic graph-RAG corpus and gold annotations."""

from __future__ import annotations

from collections import Counter

import pytest

from evals.graph_rag.corpus import CORPUS, QA_PAIRS, bridge_entities

pytestmark = [pytest.mark.unit]

CATEGORIES = {"single_hop", "multi_hop", "definition", "factual"}


def test_corpus_has_at_least_fifty_documents() -> None:
    assert len(CORPUS) >= 50


def test_original_fixtures_preserved() -> None:
    assert "Mira Chen" in CORPUS["zenith.txt"]
    assert "GraspNet" in CORPUS["deeppath.txt"]
    assert "Atlas-9" in CORPUS["atlas9.txt"]


def test_qa_at_least_ten() -> None:
    assert len(QA_PAIRS) >= 10


def test_every_qa_has_gold_passages() -> None:
    for item in QA_PAIRS:
        assert item.gold_passages, f"no gold passages for {item.question!r}"
        assert item.gold_entities, f"no gold entities for {item.question!r}"
        assert item.reference.strip(), f"empty reference for {item.question!r}"


def test_gold_passages_exist_in_corpus() -> None:
    for item in QA_PAIRS:
        for passage in item.gold_passages:
            assert passage in CORPUS, f"{passage!r} is not in CORPUS ({item.question!r})"


def test_categories_covered() -> None:
    assert CATEGORIES <= {item.category for item in QA_PAIRS}
    assert set(Counter(item.category for item in QA_PAIRS)) <= CATEGORIES


def test_gold_entities_appear_in_gold_passages() -> None:
    for item in QA_PAIRS:
        gold_text = " ".join(CORPUS[name].lower() for name in item.gold_passages)
        for entity in item.gold_entities:
            assert entity.lower() in gold_text, f"{entity!r} missing for {item.question!r}"


def test_bridge_entities_unified() -> None:
    multi_hop = [item for item in QA_PAIRS if item.category == "multi_hop"]
    assert multi_hop
    for item in multi_hop:
        assert bridge_entities(item) == item.gold_entities
        assert item.hops >= 2
    for item in QA_PAIRS:
        if item.category != "multi_hop":
            assert bridge_entities(item) == []


def test_same_name_distractors_present() -> None:
    for name in ("titan_software.txt", "kepler_press.txt", "atlas_metals.txt", "nova_media.txt"):
        assert name in CORPUS


def test_cross_topic_bridge_items() -> None:
    questions = " ".join(item.question.lower() for item in QA_PAIRS)
    assert "fenwick holdings" in questions
    assert "nova aerospace" in questions
