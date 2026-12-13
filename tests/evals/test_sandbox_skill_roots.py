"""The eval sandbox must make its own skill tree READABLE, not only writable.

Without this, a skill extracted during one eval run is on disk but absent from
the prompt index and from ``skill_view`` — the reuse arm has nothing to reuse.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]


def _write_skill(auto: Path, name: str) -> None:
    path = auto / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: d\n---\nbody\n", encoding="utf-8")


def test_sandbox_makes_the_skill_tree_readable(tmp_path: Path) -> None:
    import agent.tools.skill_tools.skill_view as skill_view
    import skills.loader as loader

    from evals.sandbox import EvalSandbox

    skills_dir = tmp_path / "eval-skills"
    _write_skill(skills_dir / "auto", "learned-here")

    original_user = loader.USER_SKILLS_DIR
    original_snapshot = loader.read_skills_snapshot
    original_view_user = skill_view.USER_SKILLS_DIR
    sandbox = EvalSandbox(tmp_path / "results", skills_dir=skills_dir)
    try:
        sandbox.apply()

        assert loader.USER_SKILLS_DIR == skills_dir
        assert skill_view.USER_SKILLS_DIR == skills_dir
        assert loader.read_skills_snapshot() is None, "the repo snapshot must not answer"
        names = {entry["name"] for entry in loader.scan_skills(use_cache=False)}
        assert "learned-here" in names
    finally:
        sandbox.restore()

    assert loader.USER_SKILLS_DIR == original_user
    assert loader.read_skills_snapshot is original_snapshot
    assert skill_view.USER_SKILLS_DIR == original_view_user


def test_sandbox_defaults_to_a_per_run_skills_tree(tmp_path: Path) -> None:
    from evals.sandbox import EvalSandbox

    sandbox = EvalSandbox(tmp_path / "results")

    assert sandbox.skills_dir == tmp_path / "results" / "sandbox" / "skills"
    assert sandbox.auto_skills_dir == sandbox.skills_dir / "auto"
