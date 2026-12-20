"""No-model guard for deterministic eval suites.

The wiki benches exercise real skill scripts but must never construct an LLM or
an embedding backend. Importing this module has no side effects; entering
``no_model_calls()`` makes embed construction degrade to ``None`` and turns any
model-builder call into an immediate, loud failure.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any
from unittest.mock import patch

BLOCKED_BUILDERS: tuple[str, ...] = (
    "build_main_llm",
    "build_main_llm_for_profile",
    "build_auxiliary_llm",
    "build_taskflow_llm",
    "build_compression_llm",
    "build_role_llm",
    "build_ittt_model",
    "build_tti_model",
    "build_vttt_model",
    "build_embed_model",
    "build_code_embed_model",
    "build_reranker_model",
)


class ModelCallBlockedError(RuntimeError):
    """Raised when a deterministic bench tries to construct a model."""


def _blocked(name: str):
    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise ModelCallBlockedError(f"{name} must not be called in a deterministic bench")

    return _raise


@contextmanager
def no_model_calls() -> Iterator[None]:
    """Disable embedding and trap every model builder for the block duration."""
    import models

    with ExitStack() as stack:
        stack.enter_context(patch.object(models, "try_build_embed_model", lambda: None))
        for name in BLOCKED_BUILDERS:
            stack.enter_context(patch.object(models, name, _blocked(name)))
        yield
