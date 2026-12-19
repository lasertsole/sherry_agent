"""Keep llm_wiki unit tests hermetic: no real embedding backend.

Several tests build the wiki graph, whose embedding backfill would otherwise
spawn the local embedding daemon and wait for a model that CI does not have.
Tests that exercise vector recall explicitly patch ``try_build_embed_model``
with their own deterministic fake, overriding this default.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_embedding_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("models.try_build_embed_model", lambda: None)
