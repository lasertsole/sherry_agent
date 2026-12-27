"""Sweeper integration tests for the board queue hook."""

from __future__ import annotations

import asyncio

import pytest

from agent.tools.subagent.registry import sweeper

pytestmark = [pytest.mark.unit]


def test_sweep_board_queue_invokes_existing_dispatcher(monkeypatch):
    calls: list[str] = []

    async def fake_process() -> dict[str, int]:
        calls.append("process")
        return {"boards": 1, "dispatched": 2}

    monkeypatch.setattr("agent.tools.board.dispatcher.process_board_queue", fake_process)
    asyncio.run(sweeper.sweep_board_queue())
    assert calls == ["process"]


def test_sweep_board_queue_is_best_effort(monkeypatch):
    calls: list[str] = []

    async def broken() -> dict[str, int]:
        calls.append("broken")
        raise RuntimeError("board unavailable")

    monkeypatch.setattr("agent.tools.board.dispatcher.process_board_queue", broken)
    asyncio.run(sweeper.sweep_board_queue())
    assert calls == ["broken"]
