"""An expert child writes skills into its own auto/ tree, never the global one."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.tools.skill_tools import skill_manage as sm

pytestmark = [pytest.mark.unit]

_CONTENT = "---\nname: demo\ndescription: demo skill\n---\n\nbody\n"


def _run(tool: sm.SkillManage, action: str = "create") -> dict:
    raw = tool._run(
        action,
        "demo",
        _CONTENT if action == "create" else None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )
    return json.loads(raw)


def test_expert_create_writes_only_into_private_auto_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_auto = tmp_path / "global" / "auto"
    expert_auto = tmp_path / "experts_skills" / "researcher" / "auto"
    monkeypatch.setattr(sm, "AUTO_SKILLS_DIR", global_auto)
    monkeypatch.setattr(sm, "expert_auto_skills_dir", lambda expert_id: expert_auto)

    tool = sm.SkillManage()
    tool.metadata = {**(tool.metadata or {}), "expert_id": "researcher"}
    result = _run(tool)

    assert result["success"] is True
    assert (expert_auto / "demo" / "SKILL.md").is_file()
    assert not (global_auto / "demo").exists()


def test_context_is_reset_between_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    global_auto = tmp_path / "global" / "auto"
    expert_auto = tmp_path / "experts_skills" / "researcher" / "auto"
    monkeypatch.setattr(sm, "AUTO_SKILLS_DIR", global_auto)
    monkeypatch.setattr(sm, "expert_auto_skills_dir", lambda expert_id: expert_auto)

    expert_tool = sm.SkillManage()
    expert_tool.metadata = {**(expert_tool.metadata or {}), "expert_id": "researcher"}
    _run(expert_tool)
    _run(sm.SkillManage())

    assert (global_auto / "demo" / "SKILL.md").is_file()
