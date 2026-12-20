"""Child context eviction: same middleware, own evicted/ directory + graph e2e.

The child pipeline now registers ``ContextEvictionMiddleware`` with the SAME
configuration as the main chain (the old ``human_eviction=False`` /
``evict_to_file=False`` child mode is gone). Oversized tool results are written
to the child's own ``SESSIONS_DIR/<session_id>/evicted/`` and replaced by the
usual pointer preview, which the session can read back without HITL. The
main-chain fail-open path still falls back to the in-memory clip instead of
letting the raw payload through.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any


from typing import ClassVar

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import AgentState
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver

from agent.middlewares.context_eviction import ContextEvictionMiddleware
from agent.middlewares.context_eviction import core as eviction_core
from pub.func.message.eviction import CLIPPED_PREFIX, hard_clip_tool_result

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def _huge_message(name: str = "big_output") -> ToolMessage:
    return ToolMessage(
        content="line\n" * 10_000,
        name=name,
        tool_call_id="call-1",
    )


class _ScriptedModel(BaseChatModel):
    """One scripted tool call, then a normal answer."""

    calls: ClassVar[int] = 0

    @property
    def _llm_type(self) -> str:
        return "stub-child-eviction-e2e"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        type(self).calls += 1
        if type(self).calls == 1:
            msg = AIMessage(
                content="",
                tool_calls=[{"name": "big_output", "args": {}, "id": "call-1"}],
            )
        else:
            msg = AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


class _HarnessState(AgentState):
    session_id: str


@tool
def big_output() -> str:
    """Return a payload well over the eviction threshold."""
    return "line\n" * 10_000


def test_child_mode_evicts_to_its_own_session_directory(monkeypatch, tmp_path):
    from pub.func.message.eviction import load_evicted

    monkeypatch.setattr("pub.func.message.eviction.SESSIONS_DIR", tmp_path)
    middleware = ContextEvictionMiddleware()

    original = _huge_message()
    result = middleware._maybe_evict(original, "child-1")

    assert as_any(result.content).startswith("[evicted to: ")
    path = as_any(result.content).split("[evicted to: ", 1)[1].split("]", 1)[0]
    assert load_evicted(path) == original.content
    assert (tmp_path / "child-1" / "evicted").is_dir()


def test_main_offload_failure_hard_clips_instead_of_returning_raw(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(eviction_core, "evict_tool_result", _boom)
    middleware = ContextEvictionMiddleware()

    result = middleware._maybe_evict(_huge_message(), "main-1")

    assert as_any(result.content).startswith(CLIPPED_PREFIX)
    assert len(result.content) < len(_huge_message().content)


def test_hard_clip_respects_threshold_excluded_and_multimodal():
    small = ToolMessage(content="ok", name="terminal", tool_call_id="call-small")
    assert hard_clip_tool_result(small) is None
    assert hard_clip_tool_result(_huge_message("read_file")) is None

    multimodal = ToolMessage(
        content=[{"type": "text", "text": "x" * 30_000}, {"type": "image_url", "image_url": {}}],
        name="screenshot",
        tool_call_id="call-2",
    )
    assert hard_clip_tool_result(multimodal) is None


def test_child_mode_keeps_the_read_file_slice():
    middleware = ContextEvictionMiddleware()
    payload = ToolMessage(
        content="x" * 30_000,
        name="read_file",
        tool_call_id="call-3",
    )

    result = middleware._maybe_evict(payload, "child-1")

    assert len(result.content) < len(payload.content)
    assert "read_file with offset and limit" in result.content


def test_message_without_user_origin_is_never_evicted():
    """Human eviction is fail-closed on ``metadata.origin == "user"``.

    Internal/continuation messages without that marker are never offloaded.
    The initial task message now DOES carry origin=user (so compaction labels
    it `[User]`); this test locks the other side — unmarked messages stay put.
    """
    middleware = ContextEvictionMiddleware()
    message = HumanMessage(content="x" * 250_000)

    update = middleware._tag_last_human({"messages": [message], "session_id": "child-1"})

    assert update is None


@pytest.mark.asyncio
async def test_a_real_child_graph_evicts_the_tool_message(monkeypatch, tmp_path):
    monkeypatch.setattr("pub.func.message.eviction.SESSIONS_DIR", tmp_path)
    _ScriptedModel.calls = 0
    graph = create_agent(
        model=_ScriptedModel(),
        state_schema=_HarnessState,
        checkpointer=MemorySaver(),
        tools=[big_output],
        middleware=[ContextEvictionMiddleware()],
    )

    out = await graph.ainvoke(
        as_any({"messages": [HumanMessage(content="run it")], "session_id": "child-e2e"}),
        config={"configurable": {"thread_id": "child-e2e-thread"}},
    )

    tool_messages = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1
    content = tool_messages[0].content
    assert isinstance(content, str)
    assert content.startswith("[evicted to: ")
    assert CLIPPED_PREFIX not in content
    assert len(content) < 100_000
    assert (tmp_path / "child-e2e" / "evicted").is_dir()
