"""Keep builtin-skill unit tests hermetic: no real embedding backend.

Several llm_wiki / code_wiki unit tests build the wiki graph or run lint,
whose embedding backfill would otherwise spawn the local embedding daemon and
wait for a model that CI does not have. Tests that exercise vector recall
explicitly patch ``try_build_embed_model`` with their own deterministic fake,
overriding this default. Real e2e tests opt out via the ``llm_e2e`` marker.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_embedding_backend(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("llm_e2e") is not None:
        return
    monkeypatch.setattr("models.try_build_embed_model", lambda: None)
