"""Pip-provided skills: CLI-Anything ships SKILL.md inside site-packages.

Discovery is read-only (nothing is copied into the repo); the loader presents a
virtual ``./skills/pip/<app>/`` location, and skill_view reads the real file.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import skills.loader as loader
from agent.tools.skill_tools import skill_view as view_mod

pytestmark = [pytest.mark.unit]


def _write_skill(path: Path, name: str, body: str = "body") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} CLI\n---\n\n{body}\n",
        encoding="utf-8",
    )


def _pip_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    site_dir = tmp_path / "site-packages"
    skill_dir = site_dir / "cli_anything" / "demo" / "skills"
    _write_skill(skill_dir, "demo-skill")
    monkeypatch.setattr("site.getsitepackages", lambda: [str(site_dir)])
    monkeypatch.setattr("site.getusersitepackages", lambda: str(tmp_path / "no-user-site"))
    # The suite-wide autouse fixture disables pip discovery; opt back in by
    # answering the scan with this fake site.
    monkeypatch.setattr(loader, "pip_skill_dirs", lambda: (skill_dir,))
    return site_dir


def _empty_skills_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tree = tmp_path / "skills"
    (tree / "builtin").mkdir(parents=True)
    monkeypatch.setattr(loader, "SKILLS_DIR", tree)
    monkeypatch.setattr(loader, "USER_SKILLS_DIR", tree)
    return tree


def test_a_pip_skill_is_discovered_active_and_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pip_site(tmp_path, monkeypatch)
    _empty_skills_tree(tmp_path, monkeypatch)

    by_name = {skill["name"]: skill for skill in loader.scan_skills(use_cache=False)}

    skill = by_name["demo-skill"]
    assert skill["location"] == "./skills/pip/demo/SKILL.md"
    assert skill["source"] == "pip"
    assert skill["active"] is True


def test_pip_skill_dirs_scans_site_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SHERRY_PIP_SKILLS", raising=False)
    site_dir = tmp_path / "site-packages"
    skill_dir = site_dir / "cli_anything" / "demo" / "skills"
    _write_skill(skill_dir, "demo-skill")
    monkeypatch.setattr("site.getsitepackages", lambda: [str(site_dir)])
    monkeypatch.setattr("site.getusersitepackages", lambda: str(tmp_path / "no-user-site"))

    assert loader.pip_skill_dirs() == (skill_dir,)


def test_the_env_switch_disables_pip_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHERRY_PIP_SKILLS", "0")
    site_dir = tmp_path / "site-packages"
    _write_skill(site_dir / "cli_anything" / "demo" / "skills", "demo-skill")
    monkeypatch.setattr("site.getsitepackages", lambda: [str(site_dir)])
    monkeypatch.setattr("site.getusersitepackages", lambda: str(tmp_path / "no-user-site"))

    assert loader.pip_skill_dirs() == ()


def test_no_cli_anything_package_adds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SHERRY_PIP_SKILLS", raising=False)
    site_dir = tmp_path / "site-packages"
    site_dir.mkdir()
    monkeypatch.setattr("site.getsitepackages", lambda: [str(site_dir)])
    monkeypatch.setattr("site.getusersitepackages", lambda: str(tmp_path / "no-user-site"))
    _empty_skills_tree(tmp_path, monkeypatch)

    assert loader.scan_skills(use_cache=False) == []


def test_a_repo_skill_wins_a_same_named_pip_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pip_site(tmp_path, monkeypatch)
    tree = _empty_skills_tree(tmp_path, monkeypatch)
    _write_skill(tree / "builtin" / "demo", "demo-skill", body="builtin body")

    matches = [s for s in loader.scan_skills(use_cache=False) if s["name"] == "demo-skill"]

    assert len(matches) == 1
    assert matches[0]["source"] == "builtin"


def test_skill_view_reads_the_site_packages_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site_dir = _pip_site(tmp_path, monkeypatch)
    tree = _empty_skills_tree(tmp_path, monkeypatch)
    skill_dir = site_dir / "cli_anything" / "demo" / "skills"
    monkeypatch.setattr(view_mod, "SKILLS_DIR", tree)
    monkeypatch.setattr(view_mod, "USER_SKILLS_DIR", tree)
    monkeypatch.setattr(view_mod, "pip_skill_dirs", lambda: (skill_dir,))

    result = json.loads(asyncio.run(view_mod.build_skill_view_tool()._arun(name="demo-skill")))

    assert result["success"] is True
    assert "body" in result["content"]
    assert result["name"] == "demo-skill"
    assert result["path"] == "skills/pip/demo/SKILL.md"


def test_http_read_maps_the_virtual_pip_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from server.trigger.http.skills import catalog

    site_dir = _pip_site(tmp_path, monkeypatch)
    skill_dir = site_dir / "cli_anything" / "demo" / "skills"
    monkeypatch.setattr(loader, "pip_skill_dirs", lambda: (skill_dir,))

    response = asyncio.run(
        catalog.read_skill_handler(
            SimpleNamespace(query_params={}),
            {"skill_path": "skills/pip/demo/SKILL.md"},
        )
    )
    # Robyn's decorator wraps the dict return into a Response; `.description`
    # carries the JSON body.
    payload = json.loads(response.description)

    assert payload["name"] == "demo-skill"
    assert payload["category"] == "third_party"
    assert "body" in payload["content"]
