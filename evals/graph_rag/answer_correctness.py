"""Deterministic answer-correctness metrics and an optional auxiliary judge.

``em`` and ``f1`` are pure, token-level functions over a prediction and a
reference answer; they need no model and are stable enough for a ratchet.
``llm_correctness`` is advisory: it asks an optional judge callable to grade a
prediction as ``correct`` / ``partial`` / ``wrong`` and fails open to ``None``
when no judge is configured or the judge raises.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable

Judge = Callable[[str], str]
VERDICTS = ("correct", "partial", "wrong")
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def normalize_text(text: str) -> str:
    """Lowercase, strip punctuation, and collapse whitespace for matching."""
    return " ".join(_TOKEN_RE.findall((text or "").lower()))


def em(prediction: str, reference: str) -> float:
    """Return 1.0 when the normalized prediction equals the reference."""
    return float(normalize_text(prediction) == normalize_text(reference))


def f1(prediction: str, reference: str) -> float:
    """Return token-level F1 between prediction and reference (0.0 when empty)."""
    predicted = normalize_text(prediction).split()
    expected = normalize_text(reference).split()
    if not predicted or not expected:
        return 0.0
    overlap = sum((Counter(predicted) & Counter(expected)).values())
    if not overlap:
        return 0.0
    precision = overlap / len(predicted)
    recall = overlap / len(expected)
    return 2 * precision * recall / (precision + recall)


def build_judge_prompt(prediction: str, reference: str) -> str:
    """Build the grading prompt for an optional auxiliary LLM judge."""
    return (
        "Grade the prediction against the reference answer. "
        "Reply with exactly one of: correct, partial, wrong.\n"
        f"Reference: {reference}\n"
        f"Prediction: {prediction}\n"
        "Verdict:"
    )


def llm_correctness(prediction: str, reference: str, judge: Judge | None = None) -> str | None:
    """Grade with an optional judge, returning correct/partial/wrong or None.

    Missing judges, blank replies, and judge exceptions all fail open to
    ``None`` so this advisory signal never breaks an eval run.
    """
    if judge is None:
        return None
    try:
        verdict = str(judge(build_judge_prompt(prediction, reference))).strip().lower()
    except Exception:
        return None
    return verdict if verdict in VERDICTS else None


__all__ = ["VERDICTS", "build_judge_prompt", "em", "f1", "llm_correctness", "normalize_text"]
