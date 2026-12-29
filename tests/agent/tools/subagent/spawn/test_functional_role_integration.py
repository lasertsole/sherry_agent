"""Functional-role integration — merged modes, legacy mapping, shared prompt/tools."""

import asyncio

import pytest

from agent.tools.subagent.config import get_config
from agent.tools.subagent.registry import clear as clear_registry
from agent.tools.subagent.spawn import core as spawn_core
from agent.tools.subagent.spawn.core import _resolve_functional_role, spawn_subagent_direct
from agent.tools.subagent.types import FunctionalRole

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


@pytest.fixture
def _leaf_depth(monkeypatch):
    monkeypatch.setattr(get_config(), "max_spawn_depth", 1)


@pytest.fixture
def _captured_lane(monkeypatch):
    captured: list[dict] = []

    async def _fake_lane(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(spawn_core, "_execute_subagent_with_lane", _fake_lane)
    clear_registry()
    yield captured
    clear_registry()


async def _spawn(captured: list[dict], **kwargs):
    result = await spawn_subagent_direct(
        task="research the codebase",
        requester_session_key="agent:main:session:test",
        **kwargs,
    )
    await asyncio.sleep(0.01)
    return result


class TestRoleResolution:
    def test_old_role_names_map_to_modes(self):
        assert _resolve_functional_role("general", "x") is FunctionalRole.EXECUTOR
        assert _resolve_functional_role("researcher", "x") is FunctionalRole.EXPLORE
        assert _resolve_functional_role("librarian", "x") is FunctionalRole.EXPLORE
        assert _resolve_functional_role("explore", "x") is FunctionalRole.EXPLORE
        assert _resolve_functional_role("executor", "x") is FunctionalRole.EXECUTOR

    def test_agent_id_old_role_maps(self):
        assert _resolve_functional_role(None, "librarian") is FunctionalRole.EXPLORE

    def test_unknown_hint_falls_back_to_executor(self):
        assert _resolve_functional_role("wizard", "x") is FunctionalRole.EXECUTOR


class TestSpawnModes:
    def test_default_spawn_is_executor_inherit_mode(self, _leaf_depth, _captured_lane):
        result = asyncio.run(_spawn(_captured_lane))
        assert result.status == "accepted"
        run = _captured_lane[-1]["run"]
        assert run.functional_role is FunctionalRole.EXECUTOR
        assert _captured_lane[-1]["model_tier"] == "auxiliary"
        assert run.inherited_tool_allow == []
        assert run.inherited_tool_deny == [
            "sessions_spawn",
            "sessions_yield",
            "subagents_list",
            "sessions_send",
        ]

    def test_legacy_explore_hints_use_shared_prompt_and_tier(self, _leaf_depth, _captured_lane):
        for hint in ("researcher", "librarian", "explore"):
            asyncio.run(_spawn(_captured_lane, functional_role_hint=hint))
            run = _captured_lane[-1]["run"]
            assert run.functional_role is FunctionalRole.EXPLORE
            assert _captured_lane[-1]["model_tier"] == "auxiliary"
            assert run.inherited_tool_allow == []

    def test_executor_and_explore_share_system_prompt(self, _leaf_depth, _captured_lane):
        asyncio.run(_spawn(_captured_lane, functional_role_hint="executor"))
        executor_prompt = _captured_lane[-1]["system_prompt"]
        asyncio.run(_spawn(_captured_lane, functional_role_hint="explore"))
        explore_prompt = _captured_lane[-1]["system_prompt"]
        assert (
            executor_prompt.split("## Session Context")[0]
            == explore_prompt.split("## Session Context")[0]
        )
        assert "## Role Instructions" in executor_prompt
        assert "EXECUTOR specialization" not in executor_prompt

    def test_child_system_prompt_hides_session_identity(self, _leaf_depth, _captured_lane):
        asyncio.run(_spawn(_captured_lane))
        prompt = _captured_lane[-1]["system_prompt"]
        assert "Your session key" not in prompt
        assert "Parent session" not in prompt
        assert "## Session Context" in prompt
        assert "Depth:" in prompt

    def test_task_message_has_no_mode_tag(self, _leaf_depth, _captured_lane):
        asyncio.run(_spawn(_captured_lane, functional_role_hint="explore"))
        user_message = _captured_lane[-1]["user_message"]
        assert user_message.startswith("[Subagent Context]")
        assert "[Mode:" not in user_message
