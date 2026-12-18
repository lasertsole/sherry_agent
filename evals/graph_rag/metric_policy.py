"""Pure RAGAS metric policy shared by the eval harness and its tests."""

from __future__ import annotations


def embedding_metric_policy(embedding_available: bool) -> tuple[list[str], list[str]]:
    """Return score names to run and embedding-dependent names to skip.

    AnswerRelevancy and ContextPrecision require an embedding model. The two
    LLM-judge metrics remain useful when embedding is unconfigured.
    """
    if embedding_available:
        return [
            "faithfulness",
            "answer_relevancy",
            "context_recall",
            "context_precision",
        ], []
    return ["faithfulness", "context_recall"], ["answer_relevancy", "context_precision"]
