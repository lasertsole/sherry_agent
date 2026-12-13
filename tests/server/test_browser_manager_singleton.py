"""The browser-manager singleton accessors must hit a module-level state slot.

Regression guard for commit 14fe595a, which split the facade into packages and
left ``_manager`` in ``_manager.py`` while moving the accessors into
``_singleton.py``. Every accessor call then raised ``NameError``. The existing
session-clear tests monkeypatch ``get_browser_manager`` away, so they never
exercised the real accessor and missed the bug.

These tests deliberately call the real ``get_browser_manager`` / ``reset_browser_manager``
functions; only the ``BrowserManager`` class is replaced, so no Chromium is launched.
"""

from __future__ import annotations

import pytest

from server.service.browser_manager import _singleton as singleton

pytestmark = [pytest.mark.unit]


class _FakeManager:
    def __init__(self) -> None:
        self.closed: list[str] = []

    async def close_session(self, session_id: str) -> dict:
        self.closed.append(session_id)
        return {"session_id": session_id, "closed": 1}


@pytest.fixture(autouse=True)
def _restore_singleton(monkeypatch):
    """Keep the process singleton isolated and use a fake (no real Chromium)."""
    monkeypatch.setattr(singleton, "BrowserManager", _FakeManager)
    monkeypatch.setattr(singleton, "_manager", None)
    yield
    monkeypatch.setattr(singleton, "_manager", None)


def test_get_browser_manager_does_not_raise_name_error():
    # Before the fix this raised: NameError: name '_manager' is not defined
    manager = singleton.get_browser_manager()
    assert isinstance(manager, _FakeManager)


def test_get_browser_manager_is_a_singleton():
    first = singleton.get_browser_manager()
    second = singleton.get_browser_manager()
    assert first is second


def test_reset_browser_manager_creates_a_new_instance():
    first = singleton.get_browser_manager()
    singleton.reset_browser_manager()
    second = singleton.get_browser_manager()
    assert first is not second
