"""Process singleton accessors and the interpreter-exit teardown."""

from __future__ import annotations

import os
import signal
import threading
import time

from ._manager import BrowserManager

_MANAGER_LOCK = threading.Lock()

#: Process-wide singleton state. This variable lives next to its accessors so
#: ``global _manager`` in the functions below resolves to this module. It used
#: to sit in ``_manager.py`` while the accessors moved here, which made every
#: accessor call raise ``NameError`` (regression from commit 14fe595a).
_manager: BrowserManager | None = None


def get_browser_manager() -> BrowserManager:
    """The process-wide manager (created on first use; lazy launch on first op).

    Double-checked under a module lock: two threads racing the first call must
    share one manager — one Chromium, one page registry.
    """
    global _manager
    if _manager is None:
        with _MANAGER_LOCK:
            if _manager is None:
                _manager = BrowserManager()
    return _manager


def reset_browser_manager() -> None:
    """Drop the singleton (tests / process teardown)."""
    global _manager
    _manager = None


def shutdown_browser_blocking(timeout_s: float = 3.0) -> None:
    """Best-effort teardown for interpreter exit (atexit).

    The async :meth:`BrowserManager.shutdown` needs the server's event loop; at
    exit that loop is gone, so this signals the Chromium child directly — the
    exact PID this process spawned, never a pattern match.
    """
    manager = _manager
    if manager is None or manager._pid is None:
        return
    pid = manager._pid
    manager._pid = None
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
