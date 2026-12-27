"""Plan-notes tools are injected into every subagent (EXECUTOR and EXPLORE)."""

from __future__ import annotations

from pathlib import Path

import pytest

import agent.tools.subagent.spawn.child_agent_factory as caf
from agent.tools.subagent.types.functional_role import FunctionalRole

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated_app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from config import path as config_path

    monkeypatch.setattr(config_path, "APP_HOME", tmp_path)


@pytest.mark.parametrize("role", [FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE])
def test_both_child_modes_get_notes_tools_bound_to_child_session(role, monkeypatch):
    monkeypatch.setattr("agent.tools.build_main_tools", lambda: [])
    monkeypatch.setattr("agent.tools.code_intel.build_code_intel_tools", lambda session_id: [])
    monkeypatch.setattr("agent.tools.code_intel.lsp.build_lsp_tools", lambda session_id: [])
    monkeypatch.setattr(
        "agent.tools.code_intel.ast_grep.build_ast_grep_tools", lambda session_id: []
    )

    tools = caf._assemble_child_tools(None, None, None, None, role, "child-session")
    by_name = {tool.name: tool for tool in tools}

    assert {"notes", "notes_inspect"} <= set(by_name)
    notes = by_name["notes"]
    inspect = by_name["notes_inspect"]
    assert notes.metadata["scope"] == "subagent"
    assert notes.metadata["concurrent_safe"] is False
    assert notes.metadata["destructive"] is True
    assert inspect.metadata["scope"] == "subagent"
    assert inspect.metadata["concurrent_safe"] is True
    assert inspect.metadata["destructive"] is False

    # The builder-bound session id lets direct invocations work without state.
    assert notes._run(action="write", path="map.md", text="bound").startswith("Written:")
    assert inspect._run(action="read", path="map.md") == "bound"
    from agent.tools.plan_notes.path import plan_notes_dir

    assert (plan_notes_dir("child-session") / "map.md").read_text(encoding="utf-8") == "bound"
