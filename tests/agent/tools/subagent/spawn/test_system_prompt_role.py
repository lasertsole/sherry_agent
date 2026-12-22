"""Shared system prompt: EXECUTOR/EXPLORE share one byte-identical prompt prefix."""

import pytest

from agent.tools.subagent.spawn.system_prompt import build_subagent_system_prompt
from agent.tools.subagent.types import FunctionalRole, SubagentSessionRole

pytestmark = [pytest.mark.unit]


class TestSharedRolePrompt:
    def test_executor_and_explore_prompts_are_identical(self):
        executor = build_subagent_system_prompt(
            SubagentSessionRole.LEAF,
            "Do X",
            functional_role=FunctionalRole.EXECUTOR,
            role_description="Subagent worker with dual-mode capability",
            role_prompt_body="BODY",
        )
        explore = build_subagent_system_prompt(
            SubagentSessionRole.LEAF,
            "Do X",
            functional_role=FunctionalRole.EXPLORE,
            role_description="Subagent worker with dual-mode capability",
            role_prompt_body="BODY",
        )
        assert executor == explore
        assert "EXECUTOR specialization" not in executor
        assert "EXPLORE specialization" not in executor

    def test_role_prompt_body_injected_under_role_instructions(self):
        prompt = build_subagent_system_prompt(
            SubagentSessionRole.LEAF,
            "Do X",
            functional_role=FunctionalRole.EXECUTOR,
            role_description="Shared worker",
            role_prompt_body="DUAL-MODE-BODY-MARKER",
        )
        assert "## Role Instructions" in prompt
        assert "DUAL-MODE-BODY-MARKER" in prompt


class TestTaskTrackingGuidance:
    @pytest.mark.parametrize("role", [FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE])
    def test_both_modes_get_task_tracking(self, role):
        prompt = build_subagent_system_prompt(
            SubagentSessionRole.LEAF, "Do X", functional_role=role
        )
        assert "## Task Tracking" in prompt
        assert "ALWAYS use the `todo` tool to create a checklist" in prompt
        assert "not optional for multi-step tasks" in prompt
        assert "In EXPLORE mode, use todos" in prompt

    def test_guidance_sits_in_the_static_prefix(self):
        prompt = build_subagent_system_prompt(SubagentSessionRole.LEAF, "Do X")
        assert prompt.index("## Task Tracking") < prompt.index("## Rules")
        assert "## Your Task" not in prompt
        assert "Do X" not in prompt

    def test_guidance_can_be_suppressed_for_a_tool_denied_child(self):
        prompt = build_subagent_system_prompt(SubagentSessionRole.LEAF, "Do X", has_todo_tool=False)
        assert "## Task Tracking" not in prompt


class TestSharedSpawnGuidance:
    @pytest.mark.parametrize("role", [FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE])
    def test_orchestrator_gets_shared_spawn_guidance(self, role):
        prompt = build_subagent_system_prompt(
            SubagentSessionRole.ORCHESTRATOR,
            "Do X",
            functional_role=role,
            can_spawn=True,
        )
        assert "ORCHESTRATOR" in prompt
        assert "## Sub-Agent Spawning" in prompt
        assert "in EXECUTOR mode you may spawn executor / explore" in prompt
        assert "in EXPLORE mode you may spawn explore only" in prompt
        assert "CANNOT spawn" not in prompt

    def test_leaf_has_no_spawn_section(self):
        prompt = build_subagent_system_prompt(
            SubagentSessionRole.LEAF,
            "Do X",
            functional_role=FunctionalRole.EXPLORE,
            can_spawn=False,
        )
        assert "CANNOT spawn" in prompt
        assert "## Sub-Agent Spawning" not in prompt
