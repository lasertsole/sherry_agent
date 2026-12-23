"""Started aiosqlite worker threads are stopped at pytest session finish."""

from __future__ import annotations

import asyncio
import threading

import pytest

from tests import conftest

pytestmark = [pytest.mark.unit]


def test_started_aiosqlite_worker_is_stopped_during_sessionfinish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiosqlite

    async def _open() -> aiosqlite.Connection:
        conn = await aiosqlite.connect(":memory:")
        await conn.execute("select 1")
        return conn

    conn = asyncio.run(_open())
    worker = conn._thread
    try:
        assert worker is not None and worker.is_alive()
        assert worker.daemon is False
        monkeypatch.setattr(
            conftest.threading,
            "enumerate",
            lambda: [threading.current_thread(), worker],
        )
        monkeypatch.setattr(conftest, "_close_recorded_aiosqlite_connections", lambda: None)
        monkeypatch.setattr(conftest.faulthandler, "dump_traceback", lambda **_kwargs: None)

        conftest.pytest_sessionfinish(None, 0)  # type: ignore[arg-type]

        worker.join(timeout=3)
        assert not worker.is_alive()
    finally:
        if worker is not None and worker.is_alive():
            conn.stop()
            worker.join(timeout=3)
