"""The shared child tool face does not vary skill filtering by mode."""

from __future__ import annotations

import pytest

import agent.tools.subagent.spawn.child_agent_factory as caf
from agent.tools.subagent.types.functional_role import FunctionalRole

pytestmark = [pytest.mark.unit]


@pytest.fixture
def policy_capture(monkeypatch):
    """Stub the tool policy + the role-gated tool families; capture the role."""
    captured: dict[str, object] = {}

    def _policy(tools, allow, deny, blocked_tools=None, *, caller_role=None):
        captured["role"] = caller_role
        return []

    monkeypatch.setattr(caf, "apply_tool_policy", _policy)
    monkeypatch.setattr("agent.tools.build_main_tools", lambda: [])
    monkeypatch.setattr(
        "agent.tools.code_intel.ast_grep.build_ast_grep_tools", lambda session_id: []
    )
    monkeypatch.setattr("agent.tools.code_intel.build_code_intel_tools", lambda session_id: [])
    monkeypatch.setattr("agent.tools.code_intel.lsp.build_lsp_tools", lambda session_id: [])
    return captured


@pytest.mark.parametrize("role", [FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE])
def test_both_modes_pass_no_caller_role(policy_capture, role):
    caf._assemble_child_tools(None, None, None, None, role, "sess")

    assert policy_capture["role"] is None
