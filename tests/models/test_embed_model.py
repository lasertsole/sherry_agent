"""Safe embedding factory: degrade on config errors, keep strict factory strict."""

from __future__ import annotations

import pytest

from models.embed_model.text import core

pytestmark = [pytest.mark.unit]


class _StubBackend:
    def __init__(self, exc: Exception | None = None) -> None:
        self.exc = exc

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.exc is not None:
            raise self.exc
        return [[1.0] for _ in texts]


def _raise_runtime() -> core.CustomEmbedding:
    raise RuntimeError("missing config")


def _raise_import() -> core.CustomEmbedding:
    raise ImportError("optional llama_cpp missing")


def test_build_embed_model_stays_strict(monkeypatch):
    monkeypatch.setattr(core, "setup_embed_model", _raise_runtime)

    with pytest.raises(RuntimeError, match="missing config"):
        core.build_embed_model()


def test_try_build_returns_none_when_unconfigured(monkeypatch):
    monkeypatch.setattr(core, "build_embed_model", _raise_runtime)

    assert core.try_build_embed_model() is None
    assert core.last_embed_error() == "missing config"


def test_try_build_returns_none_on_import_error(monkeypatch):
    monkeypatch.setattr(core, "build_embed_model", _raise_import)

    assert core.try_build_embed_model() is None
    assert core.last_embed_error() == "optional llama_cpp missing"


def test_last_embed_error_cleared_on_success(monkeypatch):
    monkeypatch.setattr(core, "_last_embed_error", "stale reason")
    model = core.CustomEmbedding(backend=_StubBackend())
    monkeypatch.setattr(core, "build_embed_model", lambda: model)

    assert core.try_build_embed_model() is model
    assert core.last_embed_error() is None


def test_try_build_does_not_swallow_local_download_error(monkeypatch):
    download_error = RuntimeError("GGUF download failed")
    model = core.CustomEmbedding(backend=_StubBackend(download_error))
    monkeypatch.setattr(core, "build_embed_model", lambda: model)

    assert core.try_build_embed_model() is model
    with pytest.raises(RuntimeError, match="GGUF download failed"):
        model.embed_documents(["first use"])
