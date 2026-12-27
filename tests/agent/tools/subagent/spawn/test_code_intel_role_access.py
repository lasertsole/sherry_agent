"""Shared tool face: both runtime modes receive PTC + private notes.

CodeIntel/LSP/ast-grep/semantic tools are no longer injected into child agents;
`search_files` (ripgrep) is the shared code retrieval surface. Mode differences
for PTC are enforced at runtime by SubagentToolRoleGate.
"""

from __future__ import annotations

import pytest

import agent.tools as agent_tools
from agent.tools.subagent.spawn.child_agent_factory import _assemble_child_tools
from agent.tools.subagent.types import SPAWN_ALLOWED_CHILD_ROLES, FunctionalRole

pytestmark = [pytest.mark.unit]

CODE_INTEL_NAMES = {"explore", "callers", "callees", "impact", "path"}
LSP_NAMES = {
    "lsp_goto_definition",
    "lsp_find_references",
    "lsp_workspace_symbol",
    "lsp_call_hierarchy",
    "lsp_hover",
    "lsp_rename",
    "lsp_diagnostics",
    "lsp_format",
    "lsp_status",
}


def _tool_names(role: FunctionalRole, monkeypatch) -> set[str]:
    monkeypatch.setattr(agent_tools, "build_main_tools", lambda: [])
    tools = _assemble_child_tools(None, None, None, None, role, "s1")
    return {tool.name for tool in tools}


@pytest.mark.parametrize("role", [FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE])
def test_both_modes_share_rg_and_notes_without_code_intel(role, monkeypatch):
    names = _tool_names(role, monkeypatch)
    assert CODE_INTEL_NAMES.isdisjoint(names)
    assert LSP_NAMES.isdisjoint(names)
    assert {"ast_grep_search", "ast_grep_rewrite"}.isdisjoint(names)
    assert "execute_code" in names
    assert {"notes", "notes_inspect"} <= names


def test_role_spawn_allow_list():
    assert SPAWN_ALLOWED_CHILD_ROLES[FunctionalRole.EXECUTOR] == {
        FunctionalRole.EXECUTOR,
        FunctionalRole.EXPLORE,
    }
    assert SPAWN_ALLOWED_CHILD_ROLES[FunctionalRole.EXPLORE] == {FunctionalRole.EXPLORE}
