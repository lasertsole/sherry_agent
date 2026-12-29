"""Forced streaming (``MAIN_LLM_STREAMING``) must not break ``ainvoke``.

``streaming=True`` makes the OpenAI SDK return SSE even for a ``generate()``
call; the stock client then crashes on the raw stream. ``ReasoningChatOpenAI``
aggregates it itself, so a gateway that REQUIRES streaming still serves the
non-streaming call sites (subagents, judges, compaction, tests).
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGenerationChunk
from pydantic import SecretStr

from models.LLMs.reasoning_openai import ReasoningChatOpenAI

pytestmark = [pytest.mark.unit]


class _FakeStreamingModel(ReasoningChatOpenAI):
    """The real class with the transport replaced by a scripted stream."""

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        yield ChatGenerationChunk(message=AIMessageChunk(content="he"))
        yield ChatGenerationChunk(message=AIMessageChunk(content="llo"))

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        for chunk in self._stream(messages, stop=stop, run_manager=run_manager, **kwargs):
            yield chunk


class _FakeToolStreamingModel(_FakeStreamingModel):
    """Two partial tool-argument chunks, as an OpenAI-compatible gateway sends."""

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="",
                tool_call_chunks=[
                    {"name": "do_work", "args": '{"path": ', "id": "call-1", "index": 0}
                ],
            )
        )
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="",
                tool_call_chunks=[{"name": None, "args": '"a.py"}', "id": "call-1", "index": 0}],
            )
        )


def _store(streaming: bool) -> _FakeStreamingModel:
    return _FakeStreamingModel(model="gpt-4o", api_key=SecretStr("test"), streaming=streaming)


def test_forced_streaming_generate_aggregates_the_text():
    result = _store(True)._generate([HumanMessage("hi")])

    message = result.generations[0].message
    assert message.content == "hello"
    assert message.type == "ai"


def test_forced_streaming_generate_reassembles_tool_calls():
    model = _FakeToolStreamingModel(model="gpt-4o", api_key=SecretStr("test"), streaming=True)

    result = model._generate([HumanMessage("hi")])

    message = result.generations[0].message
    assert isinstance(message, AIMessage)
    assert message.tool_calls == [
        {"name": "do_work", "args": {"path": "a.py"}, "id": "call-1", "type": "tool_call"}
    ]


@pytest.mark.asyncio
async def test_forced_streaming_agenerate_aggregates_the_text():
    result = await _store(True)._agenerate([HumanMessage("hi")])

    assert result.generations[0].message.content == "hello"


def test_streaming_off_keeps_the_provider_path(monkeypatch):
    """The switch is strictly opt-in: no stream is touched when it is off."""
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_openai.chat_models.base import BaseChatOpenAI

    marker = ChatResult(generations=[ChatGeneration(message=AIMessage(content="direct"))])
    monkeypatch.setattr(BaseChatOpenAI, "_generate", lambda self, *args, **kwargs: marker)

    assert _store(False)._generate([HumanMessage("hi")]) is marker
