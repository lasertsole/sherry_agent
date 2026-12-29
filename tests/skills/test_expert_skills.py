"""Expert-private skill trees: shared builtin + isolated auto/plugins."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import skills.loader as loader_mod
from skills.loader import scan_skills

pytestmark = [pytest.mark.unit]


def _skill(root: Path, rel: str, name: str) -> None:
    path = root / rel / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {name}\ndescription: {name} description\n---\n\n{name} body\n",
        encoding="utf-8",
    )


@pytest.fixture()
def skill_trees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    skills_dir = tmp_path / "skills"
    user_dir = tmp_path / "user_skills"
    expert_root = tmp_path / "experts_skills" / "researcher"
    _skill(skills_dir, "builtin/shared", "shared")
    _skill(user_dir, "auto/main_only_learned", "main_learned")
    _skill(expert_root, "auto/expert_learned", "expert_learned")
    _skill(expert_root, "plugins/expert_plugin", "expert_plugin")
    state_file = tmp_path / "expert_state.json"
    state_file.write_text(json.dumps({"expert_plugin": {"active": True}}), encoding="utf-8")
    monkeypatch.setattr(loader_mod, "SKILLS_DIR", skills_dir)
    monkeypatch.setattr(loader_mod, "USER_SKILLS_DIR", user_dir)
    monkeypatch.setattr(loader_mod, "SKILLS_SNAPSHOT_FILE", tmp_path / "no_snapshot.json")
    monkeypatch.setattr(loader_mod, "SKILLS_STATE_FILE", tmp_path / "no_state.json")
    monkeypatch.setattr(loader_mod, "expert_skills_dir", lambda expert_id: expert_root)
    monkeypatch.setattr(loader_mod, "expert_skills_state_file", lambda expert_id: state_file)
    return skills_dir, user_dir, expert_root


def test_expert_sees_shared_builtin_and_private_skills_only(skill_trees):
    names = {s["name"] for s in scan_skills(use_cache=False, expert_id="researcher")}

    assert names == {"shared", "expert_learned", "expert_plugin"}
    assert "main_learned" not in names


def test_expert_locations_keep_the_logical_skills_shape(skill_trees):
    by_name = {s["name"]: s for s in scan_skills(use_cache=False, expert_id="researcher")}

    assert by_name["expert_learned"]["location"] == "./skills/auto/expert_learned/SKILL.md"
    assert by_name["expert_plugin"]["location"] == "./skills/plugins/expert_plugin/SKILL.md"
    assert by_name["expert_plugin"]["active"] is True


def test_main_scan_is_unchanged(skill_trees):
    names = {s["name"] for s in scan_skills(use_cache=False)}

    assert names == {"shared", "main_learned"}


def test_unknown_expert_id_is_rejected() -> None:
    from config import validate_expert_id

    with pytest.raises(ValueError, match="invalid expert id"):
        validate_expert_id("../../etc")
    with pytest.raises(ValueError, match="invalid expert id"):
        validate_expert_id("")
