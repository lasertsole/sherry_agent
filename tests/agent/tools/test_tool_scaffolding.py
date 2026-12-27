"""Tests for tool scaffolding protection (required-tool enforcement).

Mirrors ``tests/agent/middlewares/test_scaffolding.py``. The
``TestActualChainCompliance`` block is the real drift guard: it feeds the
*actual* tool lists built by ``build_main_tools()`` and
``_assemble_child_tools()`` through the validator, so removing a safety-critical
tool from either chain turns this file red.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest

from agent.tools.subagent.spawn.child_agent_factory import _assemble_child_tools
from agent.tools.subagent.types.functional_role import FunctionalRole
from agent.tools.tool_scaffolding import (
    CHILD_REQUIRED_TOOLS,
    MAIN_REQUIRED_TOOLS,
    REQUIRED_TOOL_SPECS,
    ToolScaffoldingViolationError,
    validate_required_tools,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_CONTEXT_WINDOW = 131_072


def _tools(*names: str) -> list[SimpleNamespace]:
    return [SimpleNamespace(name=name) for name in names]


@pytest.fixture
def _real_agent_modules():
    """Temporarily lift subagent-suite ``sys.modules`` stubs for real-chain guards.

    ``tests/agent/tools/subagent/conftest.py`` stubs ``agent.core`` and
    ``agent.tools`` at collection time; those stand-ins are needed by its own
    hermetic tests but hide the real tool builders from this drift guard.
    """
    saved: dict[str, Any] = {}
    for name in ("agent.core", "agent.tools"):
        if name in sys.modules:
            saved[name] = sys.modules.pop(name)
    agent_pkg = sys.modules.get("agent")
    saved_attrs = (
        {
            name.rsplit(".", 1)[-1]: getattr(agent_pkg, name.rsplit(".", 1)[-1], None)
            for name in saved
        }
        if agent_pkg is not None
        else {}
    )
    try:
        import agent.core as real_core
        import agent.tools as real_tools

        yield real_core, real_tools
    finally:
        sys.modules.update(saved)
        if agent_pkg is not None:
            for short, mod in saved_attrs.items():
                setattr(agent_pkg, short, mod)


class TestValidateRequiredTools:
    """Validator semantics: empty list, missing required, extra allowed."""

    def test_empty_list_raises(self):
        with pytest.raises(ToolScaffoldingViolationError, match="empty"):
            validate_required_tools([], chain="main", required=MAIN_REQUIRED_TOOLS)

    def test_missing_required_raises_with_rationale(self):
        tools = _tools(*sorted(MAIN_REQUIRED_TOOLS - {"taskflow"}))
        with pytest.raises(ToolScaffoldingViolationError, match="taskflow") as exc:
            validate_required_tools(tools, chain="main", required=MAIN_REQUIRED_TOOLS)
        assert "task orchestration engine" in str(exc.value)
        assert "REQUIRED_TOOL_SPECS" in str(exc.value)

    def test_all_present_passes(self):
        tools = _tools(*sorted(MAIN_REQUIRED_TOOLS))
        assert validate_required_tools(tools, chain="main", required=MAIN_REQUIRED_TOOLS) is None

    def test_extra_tools_do_not_fail(self):
        tools = _tools(*sorted(MAIN_REQUIRED_TOOLS), "extra_tool", "another_tool")
        assert validate_required_tools(tools, chain="main", required=MAIN_REQUIRED_TOOLS) is None

    def test_child_required_is_subset_of_main_required(self):
        assert CHILD_REQUIRED_TOOLS <= MAIN_REQUIRED_TOOLS


class TestSpecTable:
    """Import-time spec-table invariants and derived-set parity."""

    def test_names_unique_and_rationale_present(self):
        names = [spec.name for spec in REQUIRED_TOOL_SPECS]
        assert len(names) == len(set(names))
        for spec in REQUIRED_TOOL_SPECS:
            if spec.required_in:
                assert spec.rationale.strip()

    def test_derived_sets_match_spec_table(self):
        assert MAIN_REQUIRED_TOOLS == frozenset(
            spec.name for spec in REQUIRED_TOOL_SPECS if "main" in spec.required_in
        )
        assert CHILD_REQUIRED_TOOLS == frozenset(
            spec.name for spec in REQUIRED_TOOL_SPECS if "child" in spec.required_in
        )

    def test_main_only_tools_excluded_from_child_required(self, _real_agent_modules):
        _, real_tools = _real_agent_modules
        main_only: set[str] = set()
        for tool in real_tools.build_main_tools():
            metadata = getattr(tool, "metadata", None)
            if isinstance(metadata, dict) and metadata.get("scope") == "main_only":
                main_only.add(tool.name)
        assert not (CHILD_REQUIRED_TOOLS & main_only)
        assert "taskflow" not in CHILD_REQUIRED_TOOLS


class TestActualChainCompliance:
    """Real-chain drift guard: the assembled tool lists must pass validation."""

    def test_main_tool_list_passes(self, _real_agent_modules):
        _, real_tools = _real_agent_modules
        tools = real_tools.build_main_tools()
        validate_required_tools(tools, chain="main", required=MAIN_REQUIRED_TOOLS)
        assert MAIN_REQUIRED_TOOLS <= {getattr(t, "name", str(t)) for t in tools}

    @pytest.mark.parametrize("role", [FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE])
    def test_child_tool_list_passes(self, role: FunctionalRole, _real_agent_modules):
        _, real_tools = _real_agent_modules
        tools = _assemble_child_tools(real_tools.build_main_tools(), None, None, None, role, "")
        validate_required_tools(tools, chain="subagent", required=CHILD_REQUIRED_TOOLS)
        assert CHILD_REQUIRED_TOOLS <= {getattr(t, "name", str(t)) for t in tools}

    def test_dropping_a_required_main_tool_is_detected(self, _real_agent_modules):
        _, real_tools = _real_agent_modules
        tools = [t for t in real_tools.build_main_tools() if getattr(t, "name", "") != "taskflow"]
        with pytest.raises(ToolScaffoldingViolationError, match="taskflow"):
            validate_required_tools(tools, chain="main", required=MAIN_REQUIRED_TOOLS)

    def test_dropping_a_required_child_tool_is_detected(self, _real_agent_modules):
        _, real_tools = _real_agent_modules
        tools = _assemble_child_tools(
            real_tools.build_main_tools(), None, None, None, FunctionalRole.EXPLORE, ""
        )
        tools = [t for t in tools if getattr(t, "name", "") != "read_file"]
        with pytest.raises(ToolScaffoldingViolationError, match="read_file"):
            validate_required_tools(tools, chain="subagent", required=CHILD_REQUIRED_TOOLS)


@pytest.mark.asyncio
async def test_build_graph_validates_tools_before_create_agent(monkeypatch, _real_agent_modules):
    """The main graph must fail the build, not call create_agent, when a
    required tool is missing."""
    agent_core, _ = _real_agent_modules

    class _Checkpointer:
        async def setup(self) -> None:
            return None

    async def _checkpointer():
        return _Checkpointer()

    monkeypatch.setattr(agent_core, "build_async_sqlite_checkpointer", _checkpointer)
    monkeypatch.setattr(agent_core, "build_main_llm", lambda: object())
    monkeypatch.setattr(agent_core, "build_auxiliary_llm", lambda: object())
    monkeypatch.setattr(agent_core, "build_compression_llm", lambda: object())
    monkeypatch.setattr(agent_core, "build_fallback_chain", lambda: object())
    monkeypatch.setattr(
        agent_core,
        "get_agent_tools",
        lambda: _tools(*sorted(MAIN_REQUIRED_TOOLS - {"memory"})),
    )

    create_agent_calls: list[dict[str, Any]] = []

    def _create_agent(**kwargs: Any) -> object:
        create_agent_calls.append(kwargs)
        return object()

    monkeypatch.setattr(agent_core, "create_agent", _create_agent)

    with pytest.raises(ToolScaffoldingViolationError, match="memory"):
        await agent_core._build_graph(
            temperature=0.8,
            main_llm_context_window=_CONTEXT_WINDOW,
            compression_trigger_ratio=0.8,
        )
    assert create_agent_calls == []


@pytest.mark.asyncio
async def test_child_spawn_validates_tools_before_create_agent(monkeypatch):
    """A child spawn must abort before create_agent when a required tool is
    silently dropped from its assembled tool face."""
    import agent.checkpointer
    import langchain.agents as lc_agents
    from agent.tools.subagent.spawn import child_agent_factory as caf
    from agent.tools.subagent.spawn.core import _build_child_middlewares

    class _Checkpointer:
        async def setup(self) -> None:
            return None

    async def _checkpointer():
        return _Checkpointer()

    monkeypatch.setattr(caf, "_assert_child_token_floor", lambda: None)
    monkeypatch.setattr(
        caf,
        "_assemble_child_tools",
        lambda *args, **kwargs: _tools(*sorted(CHILD_REQUIRED_TOOLS - {"read_file"}), "extra"),
    )
    monkeypatch.setattr(caf, "_select_child_llm", lambda *args, **kwargs: object())
    monkeypatch.setattr(agent.checkpointer, "build_async_sqlite_checkpointer", _checkpointer)
    monkeypatch.setattr(
        caf,
        "_build_child_middlewares",
        lambda **kwargs: _build_child_middlewares(
            auxiliary_llm=None,
            main_llm_context_window=_CONTEXT_WINDOW,
            functional_role=FunctionalRole.EXECUTOR,
            session_id="",
        ),
    )
    create_agent_calls: list[dict[str, Any]] = []

    def _create_agent(**kwargs: Any) -> object:
        create_agent_calls.append(kwargs)
        return object()

    monkeypatch.setattr(lc_agents, "create_agent", _create_agent)

    with pytest.raises(ToolScaffoldingViolationError, match="read_file"):
        await caf._build_child_agent(
            system_prompt="test", tools=None, tool_allow=None, tool_deny=None
        )
    assert create_agent_calls == []
