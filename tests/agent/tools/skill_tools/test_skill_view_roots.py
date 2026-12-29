"""``skill_view`` must search the writable skills tree too.

A packaged build keeps learned/uploads under ``USER_SKILLS_DIR`` (APP_HOME);
searching only the shipped ``SKILLS_DIR`` made those skills unreadable even
though the loader indexed them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import agent.tools.skill_tools.skill_view as skill_view

pytestmark = [pytest.mark.unit]


def test_skill_view_reads_a_skill_from_the_user_root(tmp_path: Path, monkeypatch) -> None:
    shipped = tmp_path / "shipped"
    user = tmp_path / "user"
    (shipped / "builtin").mkdir(parents=True)
    skill_md = user / "auto" / "learned-skill" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text(
        "---\nname: learned-skill\ndescription: learned elsewhere\n---\nLEARNED BODY\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(skill_view, "SKILLS_DIR", shipped)
    monkeypatch.setattr(skill_view, "USER_SKILLS_DIR", user)

    raw = skill_view.SkillView().invoke({"name": "learned-skill"})

    payload = json.loads(raw)
    assert payload.get("success") is True, payload
    assert "LEARNED BODY" in json.dumps(payload)


def test_skill_view_roots_are_deduplicated_in_a_checkout(tmp_path: Path, monkeypatch) -> None:
    same = tmp_path / "skills"
    skill_md = same / "auto" / "one" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("---\nname: one\ndescription: d\n---\nbody\n", encoding="utf-8")
    monkeypatch.setattr(skill_view, "SKILLS_DIR", same)
    monkeypatch.setattr(skill_view, "USER_SKILLS_DIR", same)

    payload = json.loads(skill_view.SkillView().invoke({"name": "one"}))

    assert payload.get("success") is True, payload
