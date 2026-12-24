"""Loop-liveness watchdog: daemon thread that probes the asyncio loop.

If the main event loop is frozen (deadlock, GIL starvation, a wedged synchronous
call), every async mechanism stops: the heartbeat timer, the tool ``wait_for``
timeout and poll loops all live on that loop. This watchdog runs on a separate
OS thread and uses ``call_soon_threadsafe`` probes; after
:data:`_LOOP_PROBE_MAX_MISSES` consecutive missed probes it hard-exits the
process so the fleet/desktop supervisor can restart it.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable
from typing import Any

from loguru import logger

#: How long to wait for one call_soon probe to execute on the loop.
_LOOP_PROBE_INTERVAL_S = 30.0

#: Consecutive missed probes before hard exit (3 × 30 s = 90 s tolerance).
_LOOP_PROBE_MAX_MISSES = 3

#: Exit code (EX_TEMPFAIL-style) so a supervisor can distinguish this exit.
_LOOP_EXIT_CODE = 75

_WATCHDOGS: dict[int, tuple[threading.Thread, threading.Event]] = {}
_WATCHDOGS_LOCK = threading.Lock()


def start_loop_liveness_watchdog(
    loop: asyncio.AbstractEventLoop,
    *,
    interval_s: float | None = None,
    max_misses: int | None = None,
    exit_fn: Callable[[int], Any] | None = None,
) -> None:
    """Start a daemon thread probing the asyncio loop's schedulability.

    Schedules ``call_soon`` probes via ``loop.call_soon_threadsafe``; if
    ``_LOOP_PROBE_MAX_MISSES`` consecutive probes do not fire, exits the
    process with code 75 so the supervisor restarts it. Idempotent per loop.
    """
    if loop is None:
        return
    with _WATCHDOGS_LOCK:
        existing = _WATCHDOGS.get(id(loop))
        if existing is not None and existing[0].is_alive():
            logger.debug("loop-liveness: watchdog already running for loop")
            return
        _WATCHDOGS.pop(id(loop), None)

    interval = (
        float(_LOOP_PROBE_INTERVAL_S) if interval_s is None else max(0.001, float(interval_s))
    )
    misses = max(1, int(_LOOP_PROBE_MAX_MISSES)) if max_misses is None else max(1, int(max_misses))
    # Re-check under the lock is unnecessary for the normal single-startup
    # call, but keep the registry insert atomic with the thread start.
    probe_fired = threading.Event()

    def _probe() -> None:
        probe_fired.set()

    def _watcher() -> None:
        missed = 0
        try:
            while not stop_event.is_set():
                if loop.is_closed():
                    break
                probe_fired.clear()
                try:
                    loop.call_soon_threadsafe(_probe)
                except RuntimeError:
                    break
                fired = probe_fired.wait(timeout=interval)
                if stop_event.is_set():
                    break
                if fired:
                    missed = 0
                    if stop_event.wait(timeout=interval):
                        break
                    continue
                missed += 1
                logger.warning(
                    "loop-liveness: probe missed ({}/{})",
                    missed,
                    misses,
                )
                if missed >= misses:
                    logger.error(
                        "loop-liveness: {} consecutive misses — hard exit",
                        missed,
                    )
                    exit_callable = exit_fn if exit_fn is not None else os._exit
                    exit_callable(_LOOP_EXIT_CODE)
                    return
        finally:
            with _WATCHDOGS_LOCK:
                entry = _WATCHDOGS.get(id(loop))
                if entry is not None and entry[0] is threading.current_thread():
                    _WATCHDOGS.pop(id(loop), None)

    stop_event = threading.Event()
    thread = threading.Thread(
        target=_watcher,
        daemon=True,
        name="loop-liveness-watchdog",
    )
    with _WATCHDOGS_LOCK:
        existing = _WATCHDOGS.get(id(loop))
        if existing is not None and existing[0].is_alive():
            return
        _WATCHDOGS[id(loop)] = (thread, stop_event)
    thread.start()


def stop_loop_liveness_watchdog(loop: asyncio.AbstractEventLoop, *, timeout: float = 1.0) -> None:
    """Stop the watchdog thread associated with *loop* (tests/shutdown helper)."""
    with _WATCHDOGS_LOCK:
        entry = _WATCHDOGS.get(id(loop))
    if entry is None:
        return
    thread, stop_event = entry
    stop_event.set()
    if thread is not threading.current_thread():
        thread.join(timeout=timeout)


__all__ = [
    "start_loop_liveness_watchdog",
    "stop_loop_liveness_watchdog",
]
