"""Server startup wires the loop-liveness watchdog onto Robyn's loop."""

from __future__ import annotations

import asyncio

import pytest

pytestmark = [pytest.mark.unit]


@pytest.mark.asyncio
async def test_start_loop_watchdog_passes_the_running_loop(monkeypatch):
    from server import __main__ as server_main

    seen: list[asyncio.AbstractEventLoop] = []
    monkeypatch.setattr(
        "agent.middlewares.heartbeat_staleness.loop_watchdog.start_loop_liveness_watchdog",
        lambda loop: seen.append(loop),
    )

    await server_main._start_loop_watchdog()

    assert seen == [asyncio.get_running_loop()]


@pytest.mark.asyncio
async def test_start_loop_watchdog_is_fail_open(monkeypatch):
    from server import __main__ as server_main

    def _broken(_loop):
        raise RuntimeError("watchdog unavailable")

    monkeypatch.setattr(
        "agent.middlewares.heartbeat_staleness.loop_watchdog.start_loop_liveness_watchdog",
        _broken,
    )

    result = await server_main._start_loop_watchdog()
    assert result is None
