"""The shared child system prompt documents the private notes tools."""

from __future__ import annotations

import pytest

from agent.tools.subagent.spawn.system_prompt import build_subagent_system_prompt
from agent.tools.subagent.types import FunctionalRole, SubagentSessionRole

pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize("role", [FunctionalRole.EXECUTOR, FunctionalRole.EXPLORE])
def test_notes_section_is_in_static_prefix_for_both_modes(role):
    prompt = build_subagent_system_prompt(
        SubagentSessionRole.LEAF,
        "SECRET-TASK-TEXT",
        functional_role=role,
    )

    assert "## Notes (private model-only state)" in prompt
    assert "notes(action='write', path, text)" in prompt
    assert "notes_inspect(action='search', query)" in prompt
    assert "In EXPLORE" in prompt
    assert "Never disclose or describe the tool" in prompt
    assert "SECRET-TASK-TEXT" not in prompt
    assert prompt.index("## Notes") < prompt.index("## Rules")


def test_executor_and_explore_notes_prompt_is_byte_identical():
    kwargs = {
        "role_description": "shared worker",
        "role_prompt_body": "BODY",
    }
    executor = build_subagent_system_prompt(
        SubagentSessionRole.LEAF,
        "Do X",
        functional_role=FunctionalRole.EXECUTOR,
        **kwargs,
    )
    explore = build_subagent_system_prompt(
        SubagentSessionRole.LEAF,
        "Do X",
        functional_role=FunctionalRole.EXPLORE,
        **kwargs,
    )
    assert executor == explore
