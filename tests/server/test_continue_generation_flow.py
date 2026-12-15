"""P2-8: resume/continue turns emit a ``turn_start`` ledger row.

Before this fix only the queue path recorded ``turn_start``; resume/continue
(WS `_run_stream`) and auto-turn had a ``turn_end`` but no head, so a ledger
timeline started mid-turn. ``_run_stream`` now emits ``turn_start`` with the
stream kind as ``source`` inside the turn scope.
"""

from __future__ import annotations

from typing import Any

import pytest

from server.trigger.ws import messages as ws_messages

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _FakeDriver:
    instances: list[_FakeDriver] = []

    def __init__(self, session_id, websocket, claim_row_id, stream_kind, turn_id):
        self.turn_id = turn_id
        self.stream_kind = stream_kind
        _FakeDriver.instances.append(self)

    async def drive(self, source):
        return None


async def test_run_stream_records_turn_start_with_stream_kind_as_source(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_turn_start(session_id, *, source, message_ids):
        calls.append({"session_id": session_id, "source": source, "message_ids": message_ids})

    monkeypatch.setattr(ws_messages, "turn_start_event", fake_turn_start)
    monkeypatch.setattr(ws_messages, "_AgentWsStreamDriver", _FakeDriver)
    _FakeDriver.instances = []

    async def source():
        yield {"content": "x"}

    await ws_messages._run_stream(
        websocket=object(),  # type: ignore[arg-type]
        session_id="sess-1",
        source=source(),
        stream_kind="continue",
    )

    assert len(calls) == 1
    assert calls[0]["source"] == "continue"
    assert calls[0]["message_ids"] == []
    assert calls[0]["session_id"] == "sess-1"
    assert _FakeDriver.instances[0].turn_id, "driver got the fresh turn id"


async def test_run_stream_resume_source(monkeypatch):
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        ws_messages,
        "turn_start_event",
        lambda sid, *, source, message_ids: calls.append({"source": source}),
    )
    monkeypatch.setattr(ws_messages, "_AgentWsStreamDriver", _FakeDriver)

    async def source():
        if False:
            yield {}

    await ws_messages._run_stream(object(), "s", source(), "resume")  # type: ignore[arg-type]

    assert calls == [{"source": "resume"}]
