"""Thinking-mode turns must send their reasoning back to the provider.

DeepSeek (and OpenAI-compatible reasoning gateways) return
``additional_kwargs["reasoning_content"]`` on an assistant turn and reject the
next request when that turn is replayed without it:
``400 ... reasoning_content must be passed back``. langchain's message
converter drops unknown additional_kwargs, so both reasoning client classes
inject it into the outgoing payload themselves.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import SecretStr

from models.LLMs.reasoning_openai import (
    ReasoningChatOpenAI,
    ReasoningDeepSeekChat,
    _inject_reasoning_content,
    build_reasoning_aware_chat_model,
)

pytestmark = [pytest.mark.unit]


def _ai(reasoning: str | None) -> AIMessage:
    kwargs = {"reasoning_content": reasoning} if reasoning is not None else {}
    return AIMessage(
        content="",
        tool_calls=[{"name": "read_file", "args": {"path": "a.py"}, "id": "call-1"}],
        additional_kwargs=kwargs,
    )


@pytest.mark.parametrize(
    "model",
    [
        ReasoningDeepSeekChat(
            model="deepseek-chat", api_key=SecretStr("test"), base_url="https://example.invalid/v1"
        ),
        ReasoningChatOpenAI(
            model="glm-4.5", api_key=SecretStr("test"), base_url="https://example.invalid/v1"
        ),
    ],
    ids=["deepseek", "openai-compatible"],
)
def test_the_request_payload_carries_the_assistant_reasoning(model):
    payload = model._get_request_payload([HumanMessage(content="hi"), _ai("why")])

    assistant = payload["messages"][-1]
    assert assistant["role"] == "assistant"
    assert assistant["reasoning_content"] == "why"
    assert assistant["tool_calls"]


def test_no_reasoning_means_no_extra_field():
    model = ReasoningDeepSeekChat(
        model="deepseek-chat", api_key=SecretStr("test"), base_url="https://example.invalid/v1"
    )

    payload = model._get_request_payload([HumanMessage(content="hi"), _ai(None)])

    assert "reasoning_content" not in payload["messages"][-1]


def test_a_system_message_does_not_shift_the_mapping():
    payload: dict = {
        "messages": [
            {"role": "system", "content": "rules"},
            {"role": "assistant", "content": "", "tool_calls": []},
        ]
    }

    class _Model:
        @staticmethod
        def _convert_input(_input):
            class _Input:
                @staticmethod
                def to_messages():
                    return [HumanMessage(content="hi"), _ai("why")]

            return _Input()

    _inject_reasoning_content(_Model(), [], payload)

    assert payload["messages"][0]["role"] == "system"
    assert payload["messages"][1]["reasoning_content"] == "why"


def test_the_factory_routes_deepseek_through_the_replay_client(monkeypatch):
    """Auxiliary/family builders share this helper; DeepSeek must never get
    the plain ChatDeepSeek client (it drops reasoning_content on replay)."""
    from models.LLMs import reasoning_openai

    captured: dict = {}

    class _FakeDeepSeek:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(reasoning_openai, "ReasoningDeepSeekChat", _FakeDeepSeek)

    model = build_reasoning_aware_chat_model(
        {"model_provider": "deepseek", "model": "deepseek-chat", "api_key": "k"},
        provider="deepseek",
    )

    assert isinstance(model, _FakeDeepSeek)
    assert captured["model"] == "deepseek-chat"
    assert "model_provider" not in captured


def test_the_factory_routes_glm_through_the_streaming_reasoning_client(monkeypatch):
    """Auxiliary/family families can run GLM too; vanilla ChatOpenAI drops the
    streamed ``reasoning_content`` delta."""
    from models.LLMs import reasoning_openai

    captured: dict = {}

    class _FakeGlm:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(reasoning_openai, "ReasoningChatOpenAI", _FakeGlm)

    model = build_reasoning_aware_chat_model(
        {"model_provider": "openai", "model": "glm-4.6", "api_key": "k"},
        provider="openai",
    )

    assert isinstance(model, _FakeGlm)
    assert captured["model"] == "glm-4.6"
    assert "model_provider" not in captured


def test_the_factory_reads_the_provider_from_the_config_when_omitted(monkeypatch):
    from models.LLMs import reasoning_openai

    captured: dict = {}

    class _FakeDeepSeek:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(reasoning_openai, "ReasoningDeepSeekChat", _FakeDeepSeek)

    model = build_reasoning_aware_chat_model(
        {"model_provider": "deepseek", "model": "deepseek-reasoner"},
        provider=None,
    )

    assert isinstance(model, _FakeDeepSeek)
    assert captured["model"] == "deepseek-reasoner"


def test_reset_async_client_rebuilds_the_provider_client():
    """A timed-out keep-alive connection must not be reused by the retry."""
    import asyncio

    from models.LLMs.reasoning_normalizer import NormalizingChatModel

    model = NormalizingChatModel(
        inner=ReasoningDeepSeekChat(model="deepseek-chat", api_key=SecretStr("test-key"))
    )
    assert isinstance(model.inner, ReasoningDeepSeekChat)
    old_client = model.inner.root_async_client

    assert asyncio.run(model.reset_async_client()) is True
    assert model.inner.root_async_client is not old_client


def _tool_image_message(
    *,
    tool_call_id: str = "call-img",
    text: str = "desktop screenshot saved: /tmp/shot.png",
    url: str = "data:image/png;base64,AAAA",
) -> ToolMessage:
    content: list[dict] = []
    if text:
        content.append({"type": "text", "text": text})
    content.append({"type": "image_url", "image_url": {"url": url}})
    return ToolMessage(content=content, tool_call_id=tool_call_id, name="desktop")


def _deepseek_model() -> ReasoningDeepSeekChat:
    return ReasoningDeepSeekChat(
        model="deepseek-flash", api_key=SecretStr("test"), base_url="https://example.invalid/v1"
    )


def test_deepseek_lifts_tool_image_into_a_user_message():
    model = _deepseek_model()
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "desktop", "args": {"action": "screenshot"}, "id": "call-img"}],
        additional_kwargs={"reasoning_content": "look at the screen"},
    )

    payload = model._get_request_payload(
        [HumanMessage(content="take a screenshot"), ai, _tool_image_message()]
    )

    messages = payload["messages"]
    assert [item["role"] for item in messages] == ["user", "assistant", "tool", "user"]
    assert messages[1]["reasoning_content"] == "look at the screen"
    tool = messages[2]
    assert tool["content"] == "desktop screenshot saved: /tmp/shot.png"
    assert "base64" not in tool["content"]
    attachment = messages[3]
    assert isinstance(attachment["content"], list)
    assert [block["type"] for block in attachment["content"]] == ["text", "image_url"]
    assert "desktop screenshot saved" in attachment["content"][0]["text"]
    assert attachment["content"][1]["image_url"]["url"] == "data:image/png;base64,AAAA"


def test_deepseek_groups_consecutive_tool_images_after_all_tool_results():
    model = _deepseek_model()
    ai = AIMessage(
        content="",
        tool_calls=[
            {"name": "desktop", "args": {"action": "screenshot"}, "id": "call-img"},
            {"name": "read_file", "args": {"file_path": "notes.md"}, "id": "call-text"},
        ],
    )
    plain = ToolMessage(content="plain tool result", tool_call_id="call-text", name="read_file")

    payload = model._get_request_payload(
        [HumanMessage(content="inspect"), ai, _tool_image_message(), plain]
    )

    messages = payload["messages"]
    assert [item["role"] for item in messages] == [
        "user",
        "assistant",
        "tool",
        "tool",
        "user",
    ]
    assert messages[2]["content"] == "desktop screenshot saved: /tmp/shot.png"
    assert messages[3]["content"] == "plain tool result"
    assert len(messages[-1]["content"]) == 2
    assert messages[-1]["content"][1]["type"] == "image_url"


def test_deepseek_image_only_tool_result_keeps_a_text_placeholder():
    model = _deepseek_model()
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "desktop", "args": {"action": "screenshot"}, "id": "call-img"}],
    )

    payload = model._get_request_payload(
        [HumanMessage(content="inspect"), ai, _tool_image_message(text="")]
    )

    messages = payload["messages"]
    assert messages[2]["role"] == "tool"
    assert messages[2]["content"] == "Tool returned an image."
    assert messages[3]["role"] == "user"
    assert "Image attachment(s) from tool result(s):" in messages[3]["content"][0]["text"]


def test_deepseek_does_not_lift_a_json_string_tool_result():
    model = _deepseek_model()
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "read_file", "args": {}, "id": "call-block"}],
    )
    textual = ToolMessage(
        content='[{"type": "image_url", "image_url": {"url": "https://example.test/a.png"}}]',
        tool_call_id="call-block",
        name="read_file",
    )

    payload = model._get_request_payload([HumanMessage(content="inspect"), ai, textual])

    assert [item["role"] for item in payload["messages"]] == ["user", "assistant", "tool"]
    assert isinstance(payload["messages"][2]["content"], str)
