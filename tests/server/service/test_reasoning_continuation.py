"""Reasoning-only continuation tests.

Covers the reasoning-only truncation scenario: a thinking model spent the
whole output budget on reasoning with no visible answer — the turn
re-streams with the dedicated ``_REASONING_ONLY_PROMPT`` (max 2 retries)
instead of the standard text-continuation prompt, while every other
truncation scenario keeps its existing behavior.
"""

import asyncio
from typing import Any

import pytest
from langchain_core.messages import AIMessageChunk, ToolMessage

from runtime import state_register_mem
from server.service.stream import messages as m
from pub.types.message import MultiModalMessage

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

SID = "sess-reasononly-1"
_META = {"langgraph_node": "model"}


def _mc(chunk: AIMessageChunk) -> tuple[str, Any]:
    return ("messages", (chunk, dict(_META)))


def _updates(payload: dict[str, Any]) -> tuple[str, Any]:
    return ("updates", payload)


def _tool_call_chunk(call_id: str, name: str = "read_file") -> AIMessageChunk:
    return AIMessageChunk(
        content="",
        tool_calls=[{"name": name, "args": {"path": "demo.ts"}, "id": call_id}],
        response_metadata={"finish_reason": "tool_calls"},
    )


def _tool_result_chunk(call_id: str) -> tuple[str, Any]:
    return _updates({"tools": {"messages": [ToolMessage(content="ok", tool_call_id=call_id)]}})


def _source(chunks):
    async def _gen():
        for c in chunks:
            yield c

    return _gen()


class _RecordingStreamAgent:
    """Serves a fresh chunk list per astream call and records the input."""

    def __init__(self, chunks_per_call):
        self._per_call = list(chunks_per_call)
        self.inputs: list[Any] = []
        self.calls = 0

    def astream(self, *args, **kwargs):
        self.calls += 1
        # HITL resume passes a Command; continuation passes a state dict.
        self.inputs.append(kwargs.get("input") or (args[0] if args else None))
        chunks = self._per_call.pop(0) if self._per_call else []
        return _source(chunks)


def _turn(chunks_per_call) -> tuple[m._GenerateTurn, _RecordingStreamAgent]:
    turn = m._GenerateTurn(SID, MultiModalMessage(text="q"), is_stream=True, origin=None)

    async def _noop_prepare():
        return None

    turn._prepare = _noop_prepare
    agent = _RecordingStreamAgent(chunks_per_call)
    turn._agent = agent
    return turn, agent


async def _collect(agen) -> list[dict]:
    return [f async for f in agen]


@pytest.fixture(autouse=True)
def _clean_session():
    yield
    state_register_mem.clear_session(SID)


class TestDecisionMatrix:
    def _decision_turn(self) -> m._GenerateTurn:
        turn = _turn([])[0]
        return turn

    def test_reasoning_only_truncation_is_reasoning_only(self):
        turn = self._decision_turn()
        turn.meta_finish_reason = "length"
        turn._has_reasoning = True
        turn._has_visible_text = False
        assert turn._should_text_continue() == (True, True)

    def test_text_truncation_is_standard_continuation(self):
        turn = self._decision_turn()
        turn.meta_finish_reason = "length"
        turn._has_reasoning = True
        turn._has_visible_text = True
        assert turn._should_text_continue() == (True, False)

    def test_no_output_falls_back_to_text_continuation(self):
        turn = self._decision_turn()
        turn.meta_finish_reason = "length"
        turn._has_reasoning = False
        turn._has_visible_text = False
        assert turn._should_text_continue() == (True, False)

    def test_tool_call_truncation_never_continues(self):
        turn = self._decision_turn()
        turn.meta_finish_reason = "length"
        turn._has_reasoning = True
        turn._has_tool_calls = True
        assert turn._should_text_continue() == (False, False)

    def test_reasoning_only_cap_two_then_stop(self):
        turn = self._decision_turn()
        turn.meta_finish_reason = "length"
        turn._has_reasoning = True
        turn._reasoning_only_retries = m._MAX_REASONING_ONLY_RETRIES
        assert turn._should_text_continue() == (False, False)

    def test_content_filter_branch_preserved(self):
        turn = self._decision_turn()
        turn.meta_finish_reason = "content_filter"
        assert turn._should_text_continue() == (False, False)
        assert state_register_mem.get_state(SID, "llm_content_filter_blocked", False) is True


class TestReasoningOnlyContinuationFlow:
    def test_reasoning_only_stream_reprompts_with_dedicated_prompt(self):
        first = [
            _mc(AIMessageChunk(content="", additional_kwargs={"reasoning_content": "thinking"})),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "length"})),
        ]
        second = [
            _mc(AIMessageChunk(content="final answer")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "stop"})),
        ]
        turn, agent = _turn([first, second])
        frames = asyncio.run(_collect(turn.run()))

        assert agent.calls == 2
        sent = agent.inputs[1]["messages"][0].content
        assert sent == m._REASONING_ONLY_PROMPT
        assert sent != m._CONTINUATION_PROMPT
        texts = "".join(f["content"] for f in frames if f.get("type") == "text")
        assert "final answer" in texts

    def test_reasoning_only_cap_stops_the_loop(self):
        thinking_round = [
            _mc(AIMessageChunk(content="", additional_kwargs={"reasoning_content": "thinking"})),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "length"})),
        ]
        turn, agent = _turn([thinking_round] * 5)
        asyncio.run(_collect(turn.run()))

        # initial stream + 2 reasoning-only retries, then the cap stops it
        assert agent.calls == 3
        assert turn._reasoning_only_retries == 2

    def test_text_truncation_still_uses_standard_prompt(self):
        first = [
            _mc(AIMessageChunk(content="half answer")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "length"})),
        ]
        second = [
            _mc(AIMessageChunk(content=" continued")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "stop"})),
        ]
        turn, agent = _turn([first, second])
        asyncio.run(_collect(turn.run()))

        assert agent.calls == 2
        sent = agent.inputs[1]["messages"][0].content
        assert sent == m._CONTINUATION_PROMPT

    def test_tool_result_then_text_truncation_uses_standard_prompt(self):
        """A tool call earlier in the stream must not poison a later text cutoff."""
        first = [
            _mc(_tool_call_chunk("call-1")),
            _tool_result_chunk("call-1"),
            _mc(AIMessageChunk(content="half plan")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "length"})),
        ]
        second = [
            _mc(AIMessageChunk(content=" continued")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "stop"})),
        ]
        turn, agent = _turn([first, second])
        frames = asyncio.run(_collect(turn.run()))

        assert agent.calls == 2
        sent = agent.inputs[1]["messages"][0].content
        assert sent == m._CONTINUATION_PROMPT
        texts = "".join(f["content"] for f in frames if f.get("type") == "text")
        assert "continued" in texts


# ---------------------------------------------------------------------------
# HITL-resume turns must continue a truncated plan too.
# Regression: a resumed model call spent 12288 output tokens on a long plan
# with no tool calls, hit finish_reason=length, and the turn simply ended —
# no code was written because _ResumeTurn lacked the continuation mixin.
# ---------------------------------------------------------------------------


class TestResumeTurnContinuation:
    SID = "sess-resume-continuation-1"

    def _resume_turn(self, chunks_per_call):
        turn = m._ResumeTurn(self.SID, decision="approve")
        turn._config = {"configurable": {"thread_id": self.SID}}

        async def _noop_prepare():
            return None

        turn._prepare = _noop_prepare
        agent = _RecordingStreamAgent(chunks_per_call)
        turn._agent = agent
        return turn, agent

    @pytest.fixture(autouse=True)
    def _clean(self):
        yield
        state_register_mem.clear_session(self.SID)

    def test_decision_matrix_on_resume_turn(self):
        turn, _ = self._resume_turn([])
        turn.meta_finish_reason = "length"
        assert turn._should_text_continue() == (True, False)
        turn._has_tool_calls = True
        assert turn._should_text_continue() == (False, False)

    def test_truncated_resume_restreams_with_continuation_prompt(self):
        truncated = [
            _mc(AIMessageChunk(content="I will implement the plan...")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "length"})),
        ]
        finished = [
            _mc(AIMessageChunk(content=" done")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "stop"})),
        ]
        turn, agent = self._resume_turn([truncated, finished])
        frames = asyncio.run(_collect(turn.run()))

        assert agent.calls == 2
        # First call still resumes the HITL interrupt; second uses a continuation prompt.
        assert isinstance(agent.inputs[0], object) and agent.inputs[0] is not None
        second = agent.inputs[1]
        assert second["session_id"] == self.SID
        assert second["messages"][0].content == m._CONTINUATION_PROMPT
        assert second["messages"][0].metadata["provenance"] == "continuation"
        texts = "".join(f["content"] for f in frames if f.get("type") == "text")
        assert "done" in texts

    def test_tool_then_text_truncation_still_continues_after_resume(self):
        """Regression: HITL resume reads files, then truncates a text-only plan."""
        truncated = [
            _mc(_tool_call_chunk("call-resume")),
            _tool_result_chunk("call-resume"),
            _mc(AIMessageChunk(content="I will implement the repeat signs...")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "length"})),
        ]
        finished = [
            _mc(AIMessageChunk(content=" done")),
            _mc(AIMessageChunk(content="", response_metadata={"finish_reason": "stop"})),
        ]
        turn, agent = self._resume_turn([truncated, finished])
        frames = asyncio.run(_collect(turn.run()))

        assert agent.calls == 2
        second = agent.inputs[1]
        assert second["session_id"] == self.SID
        assert second["messages"][0].content == m._CONTINUATION_PROMPT
        assert second["messages"][0].metadata["provenance"] == "continuation"
        texts = "".join(f["content"] for f in frames if f.get("type") == "text")
        assert "done" in texts

    def test_hitl_denial_clears_tool_call_flag(self):
        """A rejected tool call must also close the tool-call model segment."""
        turn, _ = self._resume_turn([])
        turn._has_tool_calls = True
        denial = ToolMessage(content="denied", tool_call_id="call-denied", status="error")
        frames = turn._messages_frames(denial, {"langgraph_node": "HumanInTheLoop.after_model"})

        assert any(f.get("type") == "tool_result" for f in frames)
        assert turn._has_tool_calls is False
