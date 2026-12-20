"""P0-1: a channel turn opens a turn_scope (log extra + trajectory ledger).

Regression: channel turns ran with no ``turn_scope``, so the frame projector
and ledger recorder both early-returned on the empty contextvar — channel
turns had no ledger timeline and their logs had no session_id/turn_id.

Drives ``_ChannelTurnExecutor._drive_turn`` with a fake ``async_generate_multi``
that emits one frame, and asserts the scope is active during consumption and a
``turn_start`` row lands on the ledger.
"""

from __future__ import annotations

from typing import Any

import pytest
from loguru import logger

from runtime import hooks
from runtime.session.turn_scope import current_turn_id
from server.service.stream import trajectory as ts
from server.trigger.channels import core as channel_core
from server.service.stream.input_queue import TurnInput

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture()
def ledger(monkeypatch, tmp_path):
    """A tmp trajectory store wired through the hook, with TRAJECTORY enabled."""
    store = ts.TrajectoryStore(tmp_path / "traj.db")
    monkeypatch.setattr(ts, "get_trajectory_store", lambda: store)
    monkeypatch.setitem(ts.TRAJECTORY, "enabled", True)
    hooks.register(hooks.RECORD_TRAJECTORY_EVENT, ts.record_event)
    ts.reset_trajectory_store()
    yield store
    ts.reset_trajectory_store()


async def test_channel_turn_binds_scope_and_records_turn_start(monkeypatch, ledger):
    captured: list[dict[str, Any]] = []
    seen_turn_ids: list[str] = []

    def _sink(message):
        captured.append(message.record)

    async def fake_generate_multi(*, session_id, messages, is_stream, origin):
        # Inside the stream consumption — the scope must be active here.
        seen_turn_ids.append(current_turn_id.get())
        logger.info("channel turn inside scope")
        yield {"content": "reply"}

    async def fake_send_reply(target, reply, *, message_id=None):
        logger.info("channel reply inside scope")

    monkeypatch.setattr(channel_core, "async_generate_multi", fake_generate_multi)
    monkeypatch.setattr(channel_core, "_send_reply", fake_send_reply)

    session_id = "ch-session-1"
    batch = [TurnInput(message="hi", source="user", message_id="m1")]
    reply_target = '{"channel": "qq", "chat_id": "u1", "message_id": "m1"}'

    sink_id = logger.add(_sink, level="DEBUG", format="{message}")
    try:
        await channel_core._ChannelTurnExecutor()._drive_turn(session_id, batch, reply_target)
        await __import__("asyncio").sleep(0.3)  # let ledger tasks flush
    finally:
        logger.remove(sink_id)

    # a. contextvar active and non-empty during consumption
    assert seen_turn_ids and seen_turn_ids[0], "turn scope not active during channel consumption"

    # b. every log line inside the scope carries the session
    scoped = [r for r in captured if "inside scope" in r["message"]]
    assert len(scoped) >= 2
    for r in scoped:
        assert r["extra"].get("session_id") == session_id
        assert r["extra"].get("turn_id") == seen_turn_ids[0]

    # c+d. ledger has a turn_start row with source="channel"
    events = await ledger.read(session_id)
    starts = [e for e in events if e["kind"] == "turn_start"]
    assert starts, "no turn_start row in the ledger for the channel turn"
    assert all(e["turn_id"] == seen_turn_ids[0] for e in events)
    payload = starts[0]["payload"]
    assert payload.get("source") == "channel"
