"""Tool-level hard timeout and safe cancellation for HeartbeatStaleness."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from agent.middlewares.heartbeat_staleness.core import (
    _STATE_KEY_KILLED,
    _STATE_KEY_SKIP,
    _STATE_KEY_STALE,
    _STATE_KEY_TOOL,
    HeartbeatStaleness,
)
from runtime import state_register_mem
from tests.agent.middlewares._typing import as_any, as_runtime

pytestmark = [pytest.mark.unit, pytest.mark.asyncio, pytest.mark.timeout(30)]

PLAIN_TOOL = SimpleNamespace(metadata={})
SKIP_TOOL = SimpleNamespace(metadata={"skip_heartbeat": True})


def _req(sess: str, name: str = "terminal", tool: object = PLAIN_TOOL) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": name, "args": {}, "id": "c1"},
        tool=as_any(tool),
        state={"session_id": sess},
        runtime=as_any(as_runtime(as_runtime))(None),
    )


def _fast_mw() -> HeartbeatStaleness:
    # 0.001 × 1 min = 0.06 s timeout.
    return HeartbeatStaleness(heartbeat_interval_minutes=1, stale_cycles_in_tool=0.001)


async def test_tool_timeout_error_returns_error_message_and_clears_state():
    mw = _fast_mw()
    sess = "hb-hard-timeout"
    started = asyncio.Event()
    finished = asyncio.Event()

    async def handler(_request: ToolCallRequest) -> ToolMessage:
        started.set()
        await asyncio.sleep(0.25)
        finished.set()
        return ToolMessage(content="late", tool_call_id="c1", name="terminal")

    out = await mw.awrap_tool_call(_req(sess), handler)

    assert started.is_set()
    assert isinstance(out, ToolMessage)
    assert out.status == "error"
    assert "timed out" in out.content.lower()
    assert out.tool_call_id == "c1"
    assert out.name == "terminal"
    assert state_register_mem.get_state(sess, _STATE_KEY_TOOL, "missing") is None
    assert state_register_mem.get_state(sess, _STATE_KEY_SKIP, False) is False
    assert state_register_mem.get_state(sess, _STATE_KEY_KILLED, False) is False
    assert state_register_mem.get_state(sess, _STATE_KEY_STALE, -1) == 0
    await asyncio.wait_for(finished.wait(), timeout=2.0)


async def test_skip_no_timeout_bypasses_tool_timeout():
    mw = _fast_mw()
    sess = "hb-hard-skip"

    async def handler(_request: ToolCallRequest) -> ToolMessage:
        await asyncio.sleep(0.15)
        return ToolMessage(content="question answered", tool_call_id="c1", name="question")

    out = await mw.awrap_tool_call(_req(sess, name="question", tool=SKIP_TOOL), handler)

    assert isinstance(out, ToolMessage)
    assert out.status != "error"
    assert out.content == "question answered"
    assert state_register_mem.get_state(sess, _STATE_KEY_SKIP, False) is False


async def test_timeout_clears_killed_flag_set_during_tool():
    mw = _fast_mw()
    sess = "hb-hard-clears-killed"
    finished = asyncio.Event()

    async def handler(_request: ToolCallRequest) -> ToolMessage:
        # Simulate a heartbeat tick racing with the tool timeout.
        state_register_mem.set_state(sess, _STATE_KEY_KILLED, True)
        state_register_mem.set_state(sess, _STATE_KEY_STALE, 20)
        await asyncio.sleep(0.25)
        finished.set()
        return ToolMessage(content="late", tool_call_id="c1", name="terminal")

    out = await mw.awrap_tool_call(_req(sess), handler)

    assert isinstance(out, ToolMessage) and out.status == "error"
    assert state_register_mem.get_state(sess, _STATE_KEY_KILLED, True) is False
    assert state_register_mem.get_state(sess, _STATE_KEY_TOOL, "missing") is None
    assert state_register_mem.get_state(sess, _STATE_KEY_SKIP, True) is False
    assert state_register_mem.get_state(sess, _STATE_KEY_STALE, -1) == 0
    await asyncio.wait_for(finished.wait(), timeout=2.0)


async def test_abandon_not_cancel_leaves_timeout_task_running():
    mw = _fast_mw()
    sess = "hb-hard-abandon"
    cancelled = asyncio.Event()
    finished = asyncio.Event()
    release = asyncio.Event()

    async def handler(_request: ToolCallRequest) -> ToolMessage:
        try:
            await release.wait()
            finished.set()
            return ToolMessage(content="late", tool_call_id="c1", name="terminal")
        except asyncio.CancelledError:
            cancelled.set()
            raise

    out = await mw.awrap_tool_call(_req(sess), handler)

    assert isinstance(out, ToolMessage) and out.status == "error"
    await asyncio.sleep(0.03)
    assert not cancelled.is_set(), "timeout must abandon, not cancel, the tool task"
    release.set()
    await asyncio.wait_for(finished.wait(), timeout=2.0)
    assert not cancelled.is_set()


async def test_outer_cancellation_cancels_tool_task():
    mw = HeartbeatStaleness(heartbeat_interval_minutes=1, stale_cycles_in_tool=100)
    sess = "hb-hard-cancel"
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(_request: ToolCallRequest) -> ToolMessage:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return ToolMessage(content="unexpected", tool_call_id="c1", name="terminal")

    outer = asyncio.create_task(mw.awrap_tool_call(_req(sess), handler))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
    await asyncio.wait_for(cancelled.wait(), timeout=1.0)
