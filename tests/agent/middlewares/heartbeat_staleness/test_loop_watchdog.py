"""Loop-liveness watchdog probes and hard-exit behavior."""

from __future__ import annotations

import threading
import time

import pytest

from agent.middlewares.heartbeat_staleness import loop_watchdog
from tests.agent.middlewares._typing import as_any

pytestmark = [pytest.mark.unit, pytest.mark.timeout(30)]


class _FakeLoop:
    def __init__(self, *, responsive: bool) -> None:
        self.responsive = responsive
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed

    def call_soon_threadsafe(self, callback) -> None:
        if self.closed:
            raise RuntimeError("loop closed")
        if self.responsive:
            callback()


def _watchdog_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "loop-liveness-watchdog" and t.is_alive()]


def test_loop_watchdog_exits_after_consecutive_misses():
    loop = _FakeLoop(responsive=False)
    exited = threading.Event()
    codes: list[int] = []

    def _fake_exit(code: int) -> None:
        codes.append(code)
        exited.set()

    try:
        loop_watchdog.start_loop_liveness_watchdog(
            as_any(loop), interval_s=0.01, max_misses=2, exit_fn=_fake_exit
        )
        assert exited.wait(timeout=2.0)
        assert codes == [75]
    finally:
        loop_watchdog.stop_loop_liveness_watchdog(as_any(loop))


def test_loop_watchdog_healthy_loop_does_not_exit():
    loop = _FakeLoop(responsive=True)
    codes: list[int] = []
    try:
        loop_watchdog.start_loop_liveness_watchdog(
            as_any(loop),
            interval_s=0.01,
            max_misses=2,
            exit_fn=lambda code: codes.append(code),
        )
        time.sleep(0.06)
        assert codes == []
        assert _watchdog_threads()
    finally:
        loop_watchdog.stop_loop_liveness_watchdog(as_any(loop))


def test_loop_watchdog_start_is_idempotent_per_loop():
    loop = _FakeLoop(responsive=True)
    try:
        loop_watchdog.start_loop_liveness_watchdog(
            as_any(loop), interval_s=0.02, max_misses=2, exit_fn=lambda _code: None
        )
        loop_watchdog.start_loop_liveness_watchdog(
            as_any(loop), interval_s=0.02, max_misses=2, exit_fn=lambda _code: None
        )
        assert len(_watchdog_threads()) == 1
    finally:
        loop_watchdog.stop_loop_liveness_watchdog(as_any(loop))


def test_loop_watchdog_stops_when_loop_closes():
    loop = _FakeLoop(responsive=True)
    try:
        loop_watchdog.start_loop_liveness_watchdog(
            as_any(loop), interval_s=0.01, max_misses=2, exit_fn=lambda _code: None
        )
        loop.closed = True
        deadline = time.monotonic() + 1.0
        while _watchdog_threads() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not _watchdog_threads()
    finally:
        loop_watchdog.stop_loop_liveness_watchdog(as_any(loop))
