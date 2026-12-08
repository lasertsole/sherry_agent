"""Central skill repository: versioning, conflict handling and import copies."""

from __future__ import annotations

from pathlib import Path

import pytest

from server.service import asset_library_service as svc

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    root = tmp_path / "asset_library_skills"
    root.mkdir()
    monkeypatch.setattr(svc, "ASSET_LIBRARY_SKILLS_DIR", root)
    monkeypatch.setattr(svc, "asset_library_skill_dir", lambda name: root / name)
    source = tmp_path / "source" / "demo"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: demo\n---\nbody\n", encoding="utf-8")
    return root, source


def test_add_lists_and_gets_a_skill(repo) -> None:
    root, source = repo
    manifest = svc.add_skill("demo", source, source_type="auto", source_expert_id="researcher")

    assert manifest["version"] == "1.0.0"
    assert manifest["source_expert_id"] == "researcher"
    assert svc.list_skills()[0]["name"] == "demo"
    skill = svc.get_skill("demo")
    assert skill is not None
    assert skill["skill_md"].startswith("---")


def test_duplicate_conflicts_then_bumps_patch(repo) -> None:
    root, source = repo
    svc.add_skill("demo", source, source_type="auto", source_expert_id="main")

    with pytest.raises(svc.SkillConflict):
        svc.add_skill("demo", source, source_type="auto", source_expert_id="main")

    updated = svc.add_skill(
        "demo", source, source_type="auto", source_expert_id="main", overwrite=True
    )
    assert updated["version"] == "1.0.1"
    assert [h["action"] for h in updated["version_history"]] == ["created", "updated"]


def test_manual_version_and_import_snapshot(repo, tmp_path: Path) -> None:
    root, source = repo
    svc.add_skill("demo", source, source_type="auto", source_expert_id="main")
    svc.set_version("demo", "2.0.0")
    target = tmp_path / "expert" / "auto"
    target.mkdir(parents=True)

    imported = svc.import_skills(["demo"], target)

    assert imported[0]["version"] == "2.0.0"
    assert (target / "demo" / ".manifest.json").is_file()
    assert (target / "demo" / "SKILL.md").is_file()


def test_invalid_version_is_rejected(repo) -> None:
    root, source = repo
    svc.add_skill("demo", source, source_type="auto", source_expert_id="main")

    with pytest.raises(svc.AssetLibraryError, match="MAJOR.MINOR.PATCH"):
        svc.set_version("demo", "v2")


def test_copy_between_agents_creates_snapshot(tmp_path: Path, monkeypatch) -> None:
    main_auto = tmp_path / "main" / "auto"
    source = main_auto / "demo"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: demo\n---\nbody\n", encoding="utf-8")
    expert_root = tmp_path / "experts" / "researcher" / "auto"
    monkeypatch.setattr(svc, "AUTO_SKILLS_DIR", main_auto)
    monkeypatch.setattr(
        svc, "expert_auto_skills_dir", lambda expert_id: tmp_path / "experts" / expert_id / "auto"
    )

    result = svc.copy_between_agents("demo", target_expert_id="researcher")

    assert result["target_expert_id"] == "researcher"
    assert (expert_root / "demo" / "SKILL.md").is_file()
    with pytest.raises(svc.SkillConflict):
        svc.copy_between_agents("demo", target_expert_id="researcher")
    svc.copy_between_agents("demo", target_expert_id="researcher", overwrite=True)
