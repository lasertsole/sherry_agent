"""Full-access inheritance for subagent tools (``sandbox_operator`` stamp).

The ROOT session's access mode is a user decision. A child spawned from a
full-access session inherits that decision so its terminal / PTC calls can take
the AUTO degrade instead of refusing every command (the measured GIC/Anon
failure: the main agent could run the build, the child could not, and TaskFlow
dispatch was unusable). An ordinary session keeps the fail-closed metadata
contract untouched.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.tools.subagent.spawn import child_agent_factory
from agent.tools.subagent.spawn.inherited_tool_policy import stamp_sandbox_operator
from runtime.session.state_keys import StateKey

pytestmark = [pytest.mark.unit]


def _patch_register(monkeypatch: pytest.MonkeyPatch, *, full_access: set[str]) -> None:
    """Answer the yolo flag for the named main sessions."""

    def _get_state(session_id: str, key: str, default: object = None) -> object:
        if key == StateKey.HITL_SESSION_YOLO:
            return session_id in full_access
        return default

    monkeypatch.setattr("runtime.state_register_mem.get_state", _get_state)


class TestInheritedOperator:
    def test_reads_the_root_main_session_flag(self, monkeypatch: pytest.MonkeyPatch):
        _patch_register(monkeypatch, full_access={"main"})

        assert child_agent_factory.inherited_sandbox_operator("agent:main:subagent:abc") is True
        assert child_agent_factory.inherited_sandbox_operator("agent:other:subagent:abc") is False

    def test_a_bare_main_session_resolves_to_itself(self, monkeypatch: pytest.MonkeyPatch):
        _patch_register(monkeypatch, full_access={"sess-1"})

        assert child_agent_factory.inherited_sandbox_operator("sess-1") is True
        assert child_agent_factory.inherited_sandbox_operator("sess-2") is False

    def test_a_register_failure_fails_closed(self, monkeypatch: pytest.MonkeyPatch):
        def _boom(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("register unavailable")

        monkeypatch.setattr("runtime.state_register_mem.get_state", _boom)

        assert child_agent_factory.inherited_sandbox_operator("agent:main:subagent:abc") is False


class TestStamping:
    def test_stamps_every_tool_when_enabled(self):
        terminal = SimpleNamespace(name="terminal", metadata={"caller_scope": "subagent"})
        bare = SimpleNamespace(name="execute_code", metadata=None)

        stamp_sandbox_operator([terminal, bare], True)

        assert terminal.metadata["sandbox_operator"] is True
        assert terminal.metadata["caller_scope"] == "subagent"
        assert bare.metadata == {"sandbox_operator": True}

    def test_an_ordinary_child_is_left_untouched(self):
        tool = SimpleNamespace(name="terminal", metadata={"caller_scope": "subagent"})

        stamp_sandbox_operator([tool], False)

        assert "sandbox_operator" not in tool.metadata

    def test_a_stale_stamp_on_a_shared_tool_is_cleared(self):
        # Some builders return a module-level singleton; a later ordinary spawn
        # must not inherit an earlier full-access stamp.
        shared = SimpleNamespace(name="todo", metadata={"sandbox_operator": True})

        stamp_sandbox_operator([shared], False)

        assert "sandbox_operator" not in shared.metadata
        assert shared.metadata == {}
