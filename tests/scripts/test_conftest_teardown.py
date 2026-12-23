"""Guards for the suite-wide pytest teardown hooks in tests/conftest.py."""

from __future__ import annotations

import threading

import pytest

from tests import conftest

pytestmark = [pytest.mark.unit]


def test_sessionfinish_marks_survivors_daemon_without_overriding_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A leaked non-daemon thread must not hang the exit or force the status."""
    survivor = threading.Thread(target=lambda: None, name="leaked-worker", daemon=False)
    monkeypatch.setattr(
        conftest.threading, "enumerate", lambda: [threading.current_thread(), survivor]
    )
    monkeypatch.setattr(conftest, "_close_recorded_aiosqlite_connections", lambda: None)
    monkeypatch.setattr(conftest.faulthandler, "dump_traceback", lambda **_kwargs: None)

    def _forbidden_exit(_code: int) -> None:
        raise AssertionError("pytest_sessionfinish must not call os._exit")

    monkeypatch.setattr("os._exit", _forbidden_exit)

    conftest.pytest_sessionfinish(None, 1)  # type: ignore[arg-type]
    assert survivor.daemon is True


def test_aiosqlite_connection_sweep_is_opt_in_not_autouse() -> None:
    """Autouse aiosqlite.close masked real production connection leaks (T13)."""
    fixture = conftest._close_aiosqlite_connections_at_teardown
    marker = getattr(fixture, "_fixture_function_marker", None) or getattr(
        fixture, "_pytestfixturefunction", None
    )
    assert marker is not None
    assert marker.autouse is False
