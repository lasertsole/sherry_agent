"""A missing model identity must name the configuration, not fail in pydantic.

``init_chat_model(model=None)`` returns a ``_ConfigurableModel``; wrapping it
in ``NormalizingChatModel(inner=...)`` used to surface
"Input should be a valid dictionary or instance of BaseChatModel" — with no
hint that MAIN_LLM_NAME was empty (an empty data directory produced it).
"""

from __future__ import annotations

import pytest

from models.LLMs import main_llm

pytestmark = [pytest.mark.unit]


def test_a_missing_model_identity_names_the_configuration(monkeypatch):
    monkeypatch.setattr(main_llm, "api_name", "")
    monkeypatch.setattr(main_llm, "model_provider", "")

    with pytest.raises(RuntimeError, match="MAIN_LLM_NAME"):
        main_llm._build_inner_chat_model_from({})


def test_an_explicit_model_in_the_config_is_used(monkeypatch):
    monkeypatch.setattr(main_llm, "api_name", "")
    monkeypatch.setattr(main_llm, "model_provider", "")

    # No provider rule applies, so init_chat_model gets the injected identity;
    # the missing API key is the only failure left (a pydantic ValueError),
    # which proves the guard let it through instead of raising the identity one.
    with pytest.raises(Exception) as excinfo:
        main_llm._build_inner_chat_model_from({"model": "gpt-5"})
    assert "MAIN_LLM_NAME" not in str(excinfo.value)
