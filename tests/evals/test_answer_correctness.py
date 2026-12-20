"""Unit tests for deterministic answer correctness and the advisory judge."""

from __future__ import annotations

import pytest

from evals.graph_rag.answer_correctness import em, f1, llm_correctness, normalize_text

pytestmark = [pytest.mark.unit]


def test_normalize_text_strips_punctuation() -> None:
    assert normalize_text("Hello, World!") == "hello world"


def test_em_exact() -> None:
    assert em("Hello, world!", "hello world") == 1.0
    assert em("hello", "hello world") == 0.0


def test_f1_partial() -> None:
    assert f1("the cat sat", "the cat") == pytest.approx(0.8)
    assert f1("cat", "cat") == 1.0
    assert f1("dog", "cat") == 0.0


def test_f1_empty() -> None:
    assert f1("", "cat") == 0.0
    assert f1("cat", "") == 0.0


def test_llm_correctness_stubbed() -> None:
    assert llm_correctness("yes", "yes", lambda _prompt: "Correct") == "correct"
    assert llm_correctness("yes", "no", lambda _prompt: "wrong") == "wrong"
    assert llm_correctness("yes", "no", lambda _prompt: "maybe") is None


def test_llm_correctness_fails_open() -> None:
    def raising_judge(_prompt: str) -> str:
        raise RuntimeError("no API key")

    assert llm_correctness("yes", "yes", None) is None
    assert llm_correctness("yes", "yes", raising_judge) is None
