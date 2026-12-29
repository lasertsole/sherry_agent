"""P1-4: a heartbeat turn binds the browser WS session structurally.

Regression: heartbeat ran ``agent.ainvoke`` with no scope, so none of its logs
(or any tool-side trajectory event) carried a session. It now opens a
``turn_scope`` on ``HEARTBEAT_WS_SESSION_ID`` with ``agent="heartbeat"``.
"""

from __future__ import annotations

from typing import Any

import pytest
from loguru import logger

from server.service.lifecycle import heartbeat as hb

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture()
def captured_records():
    records: list[dict[str, Any]] = []

    def _sink(message):
        records.append(message.record)

    sink_id = logger.add(_sink, level="DEBUG", format="{message}")
    yield records
    logger.remove(sink_id)


async def test_heartbeat_logs_carry_ws_session_and_agent(monkeypatch, captured_records):
    class _FakeAgent:
        async def ainvoke(self, input):  # noqa: A002 - mirror langgraph's kwarg
            logger.info("heartbeat agent inside turn")
            return {"messages": [type("M", (), {"content": "ok"})()]}

    monkeypatch.setattr(hb, "_get_heartbeat_agent", lambda: _FakeAgent())
    # Avoid real workspace/notify side effects.
    monkeypatch.setattr(hb, "ensure_workspace_system_files", lambda: None)
    monkeypatch.setattr(hb, "build_system_prompt", lambda **kwargs: "sys")
    monkeypatch.setattr(hb, "_mark_executed_tasks_completed", lambda task: _AsyncNoop())
    monkeypatch.setattr(hb, "push_heartbeat_updated", lambda: _AsyncNoop())
    monkeypatch.setattr(hb, "push_heartbeat_notification", lambda result: _AsyncNoop())

    result = await hb.process_heartbeat_task("check tasks")

    assert result == "ok"
    hb_lines = [r for r in captured_records if r["message"] == "heartbeat agent inside turn"]
    assert hb_lines, "heartbeat agent log not captured"
    extra = hb_lines[-1]["extra"]
    assert extra["session_id"] == hb.HEARTBEAT_WS_SESSION_ID
    assert extra["agent"] == "heartbeat"
    assert extra["turn_id"]  # fresh per heartbeat


class _AsyncNoop:
    def __await__(self):
        async def _noop():
            return None

        return _noop().__await__()
