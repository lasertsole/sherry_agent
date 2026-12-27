"""Retained library: CodeIntel tools are no longer injected into child agents."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.module, pytest.mark.timeout(60)]

CODE_INTEL_NAMES = {"explore", "callers", "callees", "impact", "path"}
SEMANTIC_NAMES = {"semantic_code_search"}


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
    """Stub every heavy dependency of _build_child_agent; capture the tool list."""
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


def _tool_names(captured: dict) -> set[str]:
    return {tool.name for tool in captured["tools"]}


class TestMainAgentHasNoCodeIntel:
    def test_main_builders_reference_no_code_intel(self) -> None:
        from agent.tools import _MAIN_TOOLS_BUILDERS

        for builder in _MAIN_TOOLS_BUILDERS:
            module = getattr(builder, "__module__", "")
            qualname = getattr(builder, "__qualname__", "")
            assert "code_intel" not in module
            assert "code_intel" not in qualname

    def test_agent_tools_package_does_not_import_code_intel(self) -> None:
        import agent.tools as agent_tools

        assert not hasattr(agent_tools, "build_code_intel_tools")
        source = Path("agent/tools/__init__.py").read_text(encoding="utf-8")
        assert "code_intel" not in source

    def test_agent_tools_package_never_mentions_semantic_search(self) -> None:

        source = Path("agent/tools/__init__.py").read_text(encoding="utf-8")
        assert "semantic_code_search" not in source


class TestNoCodeIntelInjection:
    @pytest.mark.parametrize("role_name", ["executor", "explore"])
    def test_child_does_not_get_code_intel_tools(self, _wiring: dict, role_name: str) -> None:
        _build(
            tools=[_StubTool("read_file"), _StubTool("terminal")],
            tool_allow=["read_file", "terminal"],
            tool_deny=[],
            functional_role=_role(role_name),
            model_tier="auxiliary",
        )
        names = _tool_names(_wiring)
        assert CODE_INTEL_NAMES.isdisjoint(names)
        assert SEMANTIC_NAMES.isdisjoint(names)
        assert "read_file" in names


def _researcher():
    from agent.tools.subagent.types import FunctionalRole

    return FunctionalRole.EXPLORE


def _role(value: str):
    from agent.tools.subagent.types import FunctionalRole

    return FunctionalRole(value)
