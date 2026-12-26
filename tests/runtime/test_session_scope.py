"""Tests for the shared session-scoped state holder (design audit D9)."""

from __future__ import annotations

import pytest

from runtime.session.core import clear_all_register_sessions
from runtime.session.scope import (
    SessionScope,
    clear_session_scopes,
    get_session_scope,
    registered_session_scopes,
    set_session_scope,
)

pytestmark = [pytest.mark.unit]


@pytest.fixture
def isolated_scopes():
    """Track every temporary scope created by a test and unregister it after."""
    created: list[str] = []

    def make(name: str) -> SessionScope[dict[str, int]]:
        created.append(name)
        set_session_scope(name, None)
        return SessionScope(name)

    yield make
    for name in created:
        set_session_scope(name, None)


class TestSessionScopeDictCompatibility:
    """Existing ``{session_id: state}`` call sites must keep working unchanged."""

    def test_dict_operations(self, isolated_scopes):
        scope = isolated_scopes("test.dict_ops")
        scope.setdefault("s1", {})["turn"] = 3
        assert scope["s1"] == {"turn": 3}
        assert scope.get("missing") is None
        assert scope.pop("s1") == {"turn": 3}
        assert "s1" not in scope

    def test_registration_and_lookup(self, isolated_scopes):
        scope = isolated_scopes("test.lookup")
        assert get_session_scope("test.lookup") is scope
        assert "test.lookup" in registered_session_scopes()

    def test_set_session_scope_replaces_and_unregisters(self, isolated_scopes):
        first = isolated_scopes("test.replace")
        replacement = SessionScope("test.replace")
        assert get_session_scope("test.replace") is replacement
        assert replacement is not first
        set_session_scope("test.replace", None)
        assert get_session_scope("test.replace") is None

    def test_guarded_lock_and_clear_session(self, isolated_scopes):
        scope = isolated_scopes("test.guarded")
        scope["s1"] = {"turn": 1}
        scope["s2"] = {"turn": 2}
        with scope.guarded():
            assert scope.clear_session("s1") is True
        assert scope.clear_session("s1") is False
        assert scope == {"s2": {"turn": 2}}


class TestClearSessionScopes:
    """One sweep must tear down every registered holder for a single session."""

    def test_atomic_across_holders(self, isolated_scopes):
        a = isolated_scopes("test.sweep.a")
        b = isolated_scopes("test.sweep.b")
        a.update({"s1": {"n": 1}, "s2": {"n": 2}})
        b.update({"s1": {"n": 3}, "s2": {"n": 4}})

        result = clear_session_scopes("s1")

        assert result["test.sweep.a"] is True
        assert result["test.sweep.b"] is True
        assert a == {"s2": {"n": 2}}
        assert b == {"s2": {"n": 4}}

    def test_fail_open_on_broken_holder(self, isolated_scopes):
        good = isolated_scopes("test.fail_open.good")
        bad = isolated_scopes("test.fail_open.bad")
        bad["s1"] = {"n": 1}

        class BrokenScope(SessionScope):
            def clear_session(self, session_id: str) -> bool:
                raise RuntimeError("broken holder")

        broken = BrokenScope("test.fail_open.bad")
        assert broken is not bad
        good["s1"] = {"n": 2}

        result = clear_session_scopes("s1")
        assert result["test.fail_open.bad"] is False
        assert result["test.fail_open.good"] is True
        assert good == {}

    def test_clear_all_register_sessions_includes_scopes(self, isolated_scopes):
        scope = isolated_scopes("test.clear_all")
        scope.update({"s1": {"n": 1}, "s2": {"n": 2}})

        clear_all_register_sessions("s1")

        assert scope == {"s2": {"n": 2}}
