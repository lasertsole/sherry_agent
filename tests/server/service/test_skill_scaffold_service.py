"""Skill wizard generates a valid, editable skeleton without requiring an LLM."""

from __future__ import annotations

from pathlib import Path

import pytest

from server.service.skills import scaffold as svc

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def skill_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    global_auto = tmp_path / "skills" / "auto"
    expert_auto = tmp_path / "experts_skills" / "researcher" / "auto"
    monkeypatch.setattr(svc, "AUTO_SKILLS_DIR", global_auto)
    monkeypatch.setattr(svc, "expert_auto_skills_dir", lambda expert_id: expert_auto)
    return global_auto, expert_auto


@pytest.mark.asyncio
async def test_fallback_skeleton_is_complete(skill_roots) -> None:
    global_auto, _ = skill_roots

    result = await svc.scaffold_skill("code review helper", llm="off")

    content = (global_auto / result["name"] / "SKILL.md").read_text(encoding="utf-8")
    assert result["name"] == "code-review-helper"
    for section in ("## Overview", "## Use Cases", "## Caveats", "## Example"):
        assert section in content
    assert "scope: all" in content
    assert (global_auto / result["name"] / "references" / "README.md").is_file()
    assert (global_auto / result["name"] / "scripts" / "README.md").is_file()


@pytest.mark.asyncio
async def test_expert_scaffold_uses_private_tree(skill_roots) -> None:
    global_auto, expert_auto = skill_roots

    result = await svc.scaffold_skill(
        "review python code", name="py-review", expert_id="researcher", llm="off"
    )

    assert (expert_auto / "py-review" / "SKILL.md").is_file()
    assert not (global_auto / "py-review").exists()
    assert result["expert_id"] == "researcher"


@pytest.mark.asyncio
async def test_empty_description_and_duplicate_are_rejected(skill_roots) -> None:
    with pytest.raises(svc.SkillScaffoldError, match="description"):
        await svc.scaffold_skill("", llm="off")

    await svc.scaffold_skill("demo helper", name="demo", llm="off")
    with pytest.raises(svc.SkillScaffoldError, match="already exists"):
        await svc.scaffold_skill("demo helper", name="demo", llm="off")
