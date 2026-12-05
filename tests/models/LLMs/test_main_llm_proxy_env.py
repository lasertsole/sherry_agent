"""The opt-in proxy transport switches (``MAIN_LLM_STREAMING`` / headers).

Some OpenAI-compatible gateways (e.g. InferHub) reject a non-streaming request
and/or require an identifying header. Both switches must reach the PRISTINE
client config — so every per-session thinking variant inherits them — and must
NOT leak onto a profile that names another provider or base URL.
"""

from __future__ import annotations

import importlib

import pytest

from models.LLMs import main_llm

pytestmark = [pytest.mark.unit]

_ENV_KEYS = ("MAIN_LLM_STREAMING", "MAIN_LLM_DEFAULT_HEADERS")
_HEADERS = {"x-zcode-agent": "glm"}


def _reload(monkeypatch, **values):
    """Reload the module with ONLY the given proxy env values set."""
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return importlib.reload(main_llm)


@pytest.fixture
def reload_clean(monkeypatch):
    """Reload on demand and restore the no-env module afterwards."""
    yield lambda **values: _reload(monkeypatch, **values)
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    importlib.reload(main_llm)


class TestPristineConfig:
    def test_defaults_add_nothing(self, reload_clean):
        module = reload_clean()

        assert "streaming" not in module.model_config
        assert "default_headers" not in module.model_config
        assert "streaming" not in module._pristine_config

    @pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes"])
    def test_truthy_streaming_switch_reaches_the_config(self, reload_clean, value):
        module = reload_clean(MAIN_LLM_STREAMING=value)

        assert module.model_config["streaming"] is True
        assert module._pristine_config["streaming"] is True

    def test_falsey_streaming_switch_stays_absent(self, reload_clean):
        module = reload_clean(MAIN_LLM_STREAMING="false")

        assert "streaming" not in module.model_config

    def test_default_headers_parse(self, reload_clean):
        module = reload_clean(MAIN_LLM_DEFAULT_HEADERS='{"x-zcode-agent":"glm"}')

        assert module.model_config["default_headers"] == _HEADERS
        assert module._pristine_config["default_headers"] == _HEADERS

    @pytest.mark.parametrize(
        "raw",
        [
            "not-json",
            "[1, 2]",
            '{"x-zcode-agent": 7}',
            '"x-zcode-agent"',
        ],
    )
    def test_malformed_headers_are_ignored(self, reload_clean, raw):
        module = reload_clean(MAIN_LLM_DEFAULT_HEADERS=raw)

        assert "default_headers" not in module.model_config


class TestVariantsInheritTheExtras:
    def test_a_thinking_variant_keeps_stream_and_headers(self, reload_clean):
        module = reload_clean(
            MAIN_LLM_STREAMING="true",
            MAIN_LLM_DEFAULT_HEADERS='{"x-zcode-agent":"glm"}',
        )

        variant = module._variant_client_config(enabled=False)

        assert variant["streaming"] is True
        assert variant["default_headers"] == _HEADERS


class TestProfilePath:
    def test_a_profile_inheriting_the_env_gateway_gets_the_extras(self, reload_clean):
        module = reload_clean(
            MAIN_LLM_STREAMING="true",
            MAIN_LLM_DEFAULT_HEADERS='{"x-zcode-agent":"glm"}',
        )

        config = module._profile_client_config(provider=None, model="some-model")

        assert config["streaming"] is True
        assert config["default_headers"] == _HEADERS

    def test_a_profile_for_another_provider_keeps_its_own_defaults(self, reload_clean):
        module = reload_clean(
            MAIN_LLM_STREAMING="true",
            MAIN_LLM_DEFAULT_HEADERS='{"x-zcode-agent":"glm"}',
        )

        config = module._profile_client_config(
            provider="anthropic",
            model="claude-x",
            base_url="https://api.anthropic.com",
        )

        assert "streaming" not in config
        assert "default_headers" not in config


class TestClientClassSelection:
    """Forced streaming needs the aggregating class; the default dispatch stays."""

    def test_streaming_switch_selects_the_aggregating_class(self, reload_clean, monkeypatch):
        module = reload_clean(MAIN_LLM_STREAMING="true")
        seen: dict = {}

        class _FakeReasoning:
            def __init__(self, **kwargs):
                seen.update(kwargs)

        monkeypatch.setattr(module, "ReasoningChatOpenAI", _FakeReasoning)

        module._build_inner_chat_model_from(
            {"model_provider": "openai", "model": "kimi-k2"},
            provider="openai",
            model_name="kimi-k2",
        )

        assert seen["model"] == "kimi-k2"

    def test_without_the_switch_a_non_glm_model_keeps_init_chat_model(
        self, reload_clean, monkeypatch
    ):
        module = reload_clean()
        seen: dict = {}

        def _fake_init(**kwargs):
            seen.update(kwargs)
            return object()

        monkeypatch.setattr(module, "init_chat_model", _fake_init)

        module._build_inner_chat_model_from(
            {"model_provider": "openai", "model": "kimi-k2"},
            provider="openai",
            model_name="kimi-k2",
        )

        assert seen["model"] == "kimi-k2"
