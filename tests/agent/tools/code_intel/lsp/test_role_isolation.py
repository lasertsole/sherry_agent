"""Agent-facing LSP/CodeIntel tools are no longer injected into child agents."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.module, pytest.mark.timeout(60)]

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
CODE_INTEL_NAMES = {"explore", "callers", "callees", "impact"}
AST_GREP_NAMES = {"ast_grep_search", "ast_grep_rewrite"}


from tests.agent.conftest import stub_required_child_tools


class _StubTool:
    def __init__(self, name: str, metadata: dict | None = None) -> None:
        self.name = name
        self.metadata = metadata or {}


class _StubCheckpointer:
    async def setup(self) -> None:
        return None


@pytest.fixture()
def _wiring(monkeypatch: pytest.MonkeyPatch) -> dict:
    captured: dict = {}

    def _fake_create_agent(**kwargs):
        captured["tools"] = kwargs.get("tools", [])
        return SimpleNamespace(name="child-graph")

    async def _fake_checkpointer(*args, **kwargs):
        return _StubCheckpointer()

    monkeypatch.setattr("langchain.agents.create_agent", _fake_create_agent)
    monkeypatch.setattr("agent.checkpointer.build_async_sqlite_checkpointer", _fake_checkpointer)
    monkeypatch.setattr("agent.tools.build_main_tools", stub_required_child_tools)
    monkeypatch.setenv("MAIN_LLM_MAX_TOKEN", "200000")
    monkeypatch.setenv("AUXILIARY_LLM_MAX_TOKEN", "200000")
    monkeypatch.setattr("models.LLMs.main_llm.max_tokens", 65_536)
    monkeypatch.setattr("models.build_main_llm", lambda *a, **k: SimpleNamespace(kind="main"))
    monkeypatch.setattr("models.build_auxiliary_llm", lambda *a, **k: SimpleNamespace(kind="aux"))
    return captured


def _build(**kwargs) -> None:
    from agent.tools.subagent.spawn.core import _build_child_agent

    asyncio.run(_build_child_agent(system_prompt="child", **kwargs))


class TestMainAgentHasNoLsp:
    def test_main_builders_reference_no_lsp(self) -> None:
        from agent.tools import _MAIN_TOOLS_BUILDERS

        for builder in _MAIN_TOOLS_BUILDERS:
            module = getattr(builder, "__module__", "")
            qualname = getattr(builder, "__qualname__", "")
            assert "code_intel.lsp" not in module
            assert "build_lsp_tools" not in qualname

    def test_agent_tools_package_does_not_expose_lsp(self) -> None:
        import agent.tools as agent_tools

        assert not hasattr(agent_tools, "build_lsp_tools")
        source = Path("agent/tools/__init__.py").read_text(encoding="utf-8")
        assert "build_lsp_tools" not in source


class TestNoInjectedCodeIntel:
    @pytest.mark.parametrize("role_name", ["executor", "explore"])
    def test_child_does_not_get_lsp_code_intel_or_ast_grep(
        self, _wiring: dict, role_name: str
    ) -> None:
        _build(
            tools=[_StubTool("read_file"), _StubTool("terminal")],
            tool_allow=["read_file", "terminal"],
            tool_deny=[],
            functional_role=role_name,
            model_tier="auxiliary",
        )
        names = {tool.name for tool in _wiring["tools"]}
        assert names.isdisjoint(LSP_NAMES)
        assert names.isdisjoint(CODE_INTEL_NAMES)
        assert names.isdisjoint(AST_GREP_NAMES)
        assert "execute_code" in names
