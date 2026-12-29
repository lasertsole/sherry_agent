"""Expert children get private skill tools; ordinary children do not inherit the stamp."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.tools.subagent.spawn.inherited_tool_policy import apply_tool_policy
from agent.tools.subagent.spawn.system_prompt import (
    SubagentPromptContext,
    build_subagent_system_prompt_from_context,
)
from agent.tools.subagent.types.functional_role import FunctionalRole
from agent.tools.subagent.types.capability import SubagentSessionRole

pytestmark = [pytest.mark.unit]


def _tool(name: str, metadata: dict | None = None):
    tool = SimpleNamespace(name=name, metadata=dict(metadata or {}))
    return tool


def test_expert_id_is_stamped_and_unlocks_skill_manage_only() -> None:
    tools = [
        _tool("skill_list", {"scope": "both"}),
        _tool("skill_manage", {"scope": "main_only"}),
        _tool("memory", {"scope": "main_only"}),
    ]

    result = apply_tool_policy(tools, [], [], expert_id="researcher")

    assert [tool.name for tool in result] == ["skill_list", "skill_manage"]
    assert result[0].metadata["expert_id"] == "researcher"
    assert result[1].metadata["expert_id"] == "researcher"


def test_plain_child_clears_a_stale_expert_stamp() -> None:
    tool = _tool("skill_list", {"expert_id": "researcher"})

    apply_tool_policy([tool], [], [])

    assert "expert_id" not in tool.metadata


def test_expert_system_prompt_carries_private_skills_only() -> None:
    prompt = build_subagent_system_prompt_from_context(
        SubagentPromptContext(
            role=SubagentSessionRole.LEAF,
            task="review code",
            functional_role=FunctionalRole.EXECUTOR,
            expert_id="private-expert",
            available_skills="<available_skills><skill>private-skill</skill></available_skills>",
        )
    )

    assert "## Expert Isolation" in prompt
    assert "Expert ID: private-expert" in prompt
    assert "private-skill" in prompt
    assert "Do not inherit the parent agent" in prompt


def test_plain_system_prompt_has_no_expert_isolation_section() -> None:
    prompt = build_subagent_system_prompt_from_context(
        SubagentPromptContext(role=SubagentSessionRole.LEAF, task="review code")
    )

    assert "## Expert Isolation" not in prompt
