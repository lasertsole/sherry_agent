"""T2 idle-microcompact standalone entry — the time trigger must be reachable.

Before this entry existed the idle resolver was dead code: every T1/T2/T3
entry points only checked token pressure, so an idle-but-small context never ran
microcompact. The entry runs it LOCALLY (no LLM summary, no boundary), with
only old compactable tool results becoming markers — the system prompt and
recent messages stay byte-identical for the prefix cache.

Locked invariants:
- idle past the threshold + no token pressure -> old tool results cleared;
- not idle / no completion timestamp / disabled config -> no-op;
- token pressure still routes to the full compaction, never stacks with idle;
- the gated anti-thrash path ALSO clears (idle cleanup is not a compaction);
- no LLM call, no summary boundary — only the messages field is overridden.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent.middlewares.summarization.core import Summarization
from agent.middlewares.summarization.state_aliases import _LAST_ASSISTANT_COMPLETED_KEY
from runtime import state_register_mem
from tests.agent.middlewares._typing import as_any, as_state
from tests.agent.middlewares.test_microcompact import CLEARED_MARKER, _TOOLS, _conversation

pytestmark = [pytest.mark.unit]


class _NeverCallModel:
    """Any invoke/ainvoke means an illegal LLM call from the idle path."""

    def invoke(self, *args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("idle microcompact must not call the LLM")

    async def ainvoke(self, *args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("idle microcompact must not call the LLM")


def _request(messages: list, session_id: str, tools: dict | None = None) -> ModelRequest:
    # ``tools`` maps a tool NAME to its compactable metadata dict. ``_TOOLS``
    # holds SimpleNamespace(metadata={...}) values from the sibling test module;
    # unwrap them so the tool face matches the real ``BaseTool.metadata`` dict.
    source = tools or _TOOLS
    req_tools = []
    for name, meta in source.items():
        metadata = getattr(meta, "metadata", meta)
        req_tools.append(SimpleNamespace(name=name, metadata=metadata))
    return ModelRequest(
        model=as_any(_NeverCallModel)(),
        messages=list(messages),
        tools=as_any(req_tools),
        state=as_state({"session_id": session_id, "messages": list(messages)}),
    )


def _mw() -> Summarization:
    # A huge trigger so _check_trigger / token routing never fires on our small
    # conversations; only the idle entry under test can clear anything.
    return Summarization(
        model=as_any(_NeverCallModel)(),
        trigger=[("tokens", 10**9)],
        main_llm_context_window=200_000,
    )


def _stamp_idle(session_id: str, minutes_ago: int = 61) -> None:
    state_register_mem.set_state(
        session_id, _LAST_ASSISTANT_COMPLETED_KEY, time.time() - minutes_ago * 60
    )


def _cleared_indices(messages: list) -> list[int]:
    return [
        i
        for i, m in enumerate(messages)
        if isinstance(m, ToolMessage) and m.content == CLEARED_MARKER
    ]


class TestIdleMicrocompactEntry:
    def test_idle_microcompact_triggers(self):
        """idle > 60min + no token pressure -> old tool results cleared."""
        sid = "idle-entry-triggers"
        _stamp_idle(sid)
        messages = _conversation(count=6)
        mw = _mw()
        req = _request(messages, sid)

        out = mw._idle_microcompact(req, sid)

        assert out is not req  # override produced a fresh request
        assert _cleared_indices(out.messages)
        assert not _cleared_indices(messages)  # original list untouched

    def test_idle_microcompact_skipped_when_not_idle(self):
        """idle < 60min -> no-op, request object unchanged."""
        sid = "idle-entry-not-idle"
        _stamp_idle(sid, minutes_ago=30)
        mw = _mw()
        req = _request(_conversation(count=6), sid)

        assert mw._idle_microcompact(req, sid) is req

    def test_idle_microcompact_skipped_on_first_turn(self):
        """no completion timestamp (first turn) -> never triggers."""
        sid = "idle-entry-first-turn"
        state_register_mem.delete_state(sid, _LAST_ASSISTANT_COMPLETED_KEY)
        mw = _mw()
        req = _request(_conversation(count=6), sid)

        assert mw._idle_microcompact(req, sid) is req

    def test_idle_microcompact_no_llm_call(self):
        """A _NeverCallModel valid for the whole test proves no LLM is invoked."""
        sid = "idle-entry-no-llm"
        _stamp_idle(sid)
        mw = _mw()
        out = mw._idle_microcompact(_request(_conversation(count=6), sid), sid)
        assert _cleared_indices(out.messages)

    def test_idle_microcompact_prefix_cache_preserved(self):
        """system prompt + the most-recent tool results stay byte-identical."""
        sid = "idle-entry-cache"
        _stamp_idle(sid)
        messages = _conversation(count=6)
        mw = _mw()
        req = _request(messages, sid)
        out = mw._idle_microcompact(req, sid)

        # No non-message fields were touched.
        assert out.system_message == req.system_message
        # microcompact keeps the LAST _KEEP_RECENT *messages* (not tools) byte-identical.
        # With count=6 the conversation is [human, (ai, tool) x 6] = 13 messages;
        # keep-from index is 13 - 5 = 8, so only tool indices 1..3 are eligible.
        keep_from = len(messages) - 5
        for i in range(keep_from, len(messages)):
            assert out.messages[i].content == messages[i].content
        # Only messages before the keep window were cleared.
        cleared = _cleared_indices(out.messages)
        assert cleared and all(i < keep_from for i in cleared)

    def test_idle_microcompact_skipped_when_disabled(self, monkeypatch):
        """threshold=0 disables the time branch -> no-op."""
        sid = "idle-entry-disabled"
        _stamp_idle(sid)
        monkeypatch.setattr(
            "agent.middlewares.summarization.microcompact._IDLE_THRESHOLD_SECONDS", 0
        )
        mw = _mw()
        req = _request(_conversation(count=6), sid)

        assert mw._idle_microcompact(req, sid) is req

    def test_idle_microcompact_skips_non_compactable_and_media(self):
        """only compactable, non-media, uncleared tool results become markers."""
        sid = "idle-entry-compactable"
        _stamp_idle(sid)
        # Pad with filler so both target tools sit BEFORE the last-5 keep window.
        messages = [
            HumanMessage(content="start"),
            ToolMessage(content="x" * 40_000, name="memory", tool_call_id="m0"),
            ToolMessage(content="x" * 40_000, name="terminal", tool_call_id="t0"),
            *[AIMessage(content=f"filler {i}") for i in range(6)],
        ]
        mw = _mw()
        out = mw._idle_microcompact(_request(messages, sid), sid)

        assert out.messages[1].content == "x" * 40_000  # memory: compactable=False
        assert out.messages[2].content == CLEARED_MARKER  # terminal: compactable=True


class TestIdleMicrocompactDispatchIntegration:
    def test_t2_dispatch_runs_idle_when_token_pressure_high_is_absent(self):
        """The real T2 entry (sync) clears old results on an idle session."""
        sid = "idle-dispatch-sync"
        _stamp_idle(sid)
        mw = _mw()
        req = _request(_conversation(count=6), sid)

        out = mw._before_call_dispatch(req, sid)

        assert _cleared_indices(out.messages)

    @pytest.mark.asyncio
    async def test_t2_dispatch_async_runs_idle(self):
        """Async twin clears too — sync/async parity."""
        sid = "idle-dispatch-async"
        _stamp_idle(sid)
        mw = _mw()
        req = _request(_conversation(count=6), sid)

        out = await mw._abefore_call_dispatch(req, sid)

        assert _cleared_indices(out.messages)

    def test_token_pressure_routes_to_full_compaction_not_idle(self, monkeypatch):
        """When token pressure fires, the full route returns before idle runs."""
        sid = "idle-dispatch-token"
        _stamp_idle(sid)
        mw = _mw()
        req = _request(_conversation(count=6), sid)
        called = {}

        def _fake_route(request, route, session_id, *, trigger):  # noqa: ANN001
            called["route"] = (route, trigger)
            return request

        monkeypatch.setattr(mw, "_dispatch_overflow_route", _fake_route)
        monkeypatch.setattr(
            mw,
            "_decide_overflow_route",
            lambda messages, session_id: "microcompact_only",
        )

        out = mw._before_call_dispatch(req, sid)

        assert called["route"][1] == "T2"
        assert not _cleared_indices(out.messages)  # idle did not stack

    def test_gated_path_still_runs_idle(self, monkeypatch):
        """Anti-thrash gate suppresses compaction, NOT the local idle cleanup."""
        sid = "idle-gated-sync"
        _stamp_idle(sid)
        mw = _mw()
        req = _request(_conversation(count=6), sid)
        monkeypatch.setattr(mw, "_plan_model_call", lambda request, session_id: mw._CALL_GATED)
        monkeypatch.setattr(
            mw, "_refresh_system_prompt_if_needed", lambda request, session_id: request
        )
        seen = {}

        def _fake_execute(request, handler, session_id):
            seen["messages"] = list(request.messages)
            return object()

        monkeypatch.setattr(mw, "_execute_with_recovery", _fake_execute)
        monkeypatch.setattr(mw, "_monitor_degradation", lambda response, session_id: None)
        monkeypatch.setattr(
            mw, "_post_response_check", lambda request, response, session_id: response
        )

        mw.wrap_model_call(req, lambda request: object())

        assert _cleared_indices(seen["messages"])

    @pytest.mark.asyncio
    async def test_gated_path_async_still_runs_idle(self, monkeypatch):
        sid = "idle-gated-async"
        _stamp_idle(sid)
        mw = _mw()
        req = _request(_conversation(count=6), sid)
        monkeypatch.setattr(mw, "_plan_model_call", lambda request, session_id: mw._CALL_GATED)
        monkeypatch.setattr(
            mw, "_refresh_system_prompt_if_needed", lambda request, session_id: request
        )
        seen = {}

        async def _fake_execute(request, handler, session_id):
            seen["messages"] = list(request.messages)
            return object()

        async def _fake_post(request, response, session_id):
            return response

        monkeypatch.setattr(mw, "_aexecute_with_recovery", _fake_execute)
        monkeypatch.setattr(mw, "_monitor_degradation", lambda response, session_id: None)
        monkeypatch.setattr(mw, "_apost_response_check", _fake_post)

        await mw.awrap_model_call(req, lambda request: object())

        assert _cleared_indices(seen["messages"])
