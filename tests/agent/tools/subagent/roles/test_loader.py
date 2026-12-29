"""Functional-role definition loader — shared dual-mode definition, overrides, fail-open."""

from pathlib import Path

import pytest

from agent.tools.subagent.roles import loader
from agent.tools.subagent.roles.loader import (
    get_roles_dir,
    invalidate_role_cache,
    load_all_role_definitions,
    load_role_definition,
)
from agent.tools.subagent.types import FunctionalRole

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _reset_role_cache():
    invalidate_role_cache()
    yield
    invalidate_role_cache()


def _write_override(tmp_path: Path, role: str, body: str) -> None:
    path = tmp_path / "subagent_roles" / role
    path.mkdir(parents=True)
    (path / "AGENTS.md").write_text(body, encoding="utf-8")


class TestBuiltinDefinitions:
    def test_roles_dir_is_tracked_package_path(self):
        assert get_roles_dir().is_dir()
        assert get_roles_dir().name == "definitions"

    def test_all_roles_load(self):
        defs = load_all_role_definitions()
        assert set(defs) == set(FunctionalRole)
        assert len(defs) == 2

    def test_both_modes_share_one_definition(self):
        executor = load_role_definition(FunctionalRole.EXECUTOR)
        explore = load_role_definition(FunctionalRole.EXPLORE)
        assert executor is not None and explore is not None
        assert executor.description == "Subagent worker with dual-mode capability"
        assert executor.model_tier == "auxiliary"
        assert executor.tools is None  # inherit: full shared tool face
        assert explore.prompt_body == executor.prompt_body
        assert "EXECUTOR mode" in executor.prompt_body
        assert "EXPLORE mode" in executor.prompt_body


class TestFailOpen:
    def test_missing_definition_returns_none(self, monkeypatch, tmp_path):
        monkeypatch.setattr(loader, "WORKSPACE_DIR", tmp_path)
        monkeypatch.setattr(loader, "_DEFINITIONS_DIR", tmp_path / "absent")
        assert load_role_definition(FunctionalRole.EXECUTOR) is None

    def test_file_without_frontmatter_returns_none(self, monkeypatch, tmp_path):
        _write_override(tmp_path, "explore", "no frontmatter at all")
        monkeypatch.setattr(loader, "WORKSPACE_DIR", tmp_path)
        assert load_role_definition(FunctionalRole.EXPLORE) is None

    def test_malformed_tools_returns_none(self, monkeypatch, tmp_path):
        _write_override(
            tmp_path,
            "executor",
            "---\nname: executor\ndescription: x\nmodel_tier: auxiliary\ntools: 123\n---\nbody\n",
        )
        monkeypatch.setattr(loader, "WORKSPACE_DIR", tmp_path)
        assert load_role_definition(FunctionalRole.EXECUTOR) is None


class TestWorkspaceOverride:
    def test_override_wins_over_package_default(self, monkeypatch, tmp_path):
        _write_override(
            tmp_path,
            "explore",
            "---\nname: explore\ndescription: Custom override\n"
            "model_tier: main\ntools:\n  - read_file\n---\nCUSTOM BODY\n",
        )
        monkeypatch.setattr(loader, "WORKSPACE_DIR", tmp_path)
        definition = load_role_definition(FunctionalRole.EXPLORE)
        assert definition is not None
        assert definition.description == "Custom override"
        assert definition.model_tier == "main"
        assert definition.tools == ["read_file"]
        assert definition.prompt_body == "CUSTOM BODY"


class TestCache:
    def test_load_all_is_cached(self):
        first = load_all_role_definitions()
        assert load_all_role_definitions() is first

    def test_invalidate_reloads_override(self, monkeypatch, tmp_path):
        first = load_all_role_definitions()
        _write_override(
            tmp_path,
            "executor",
            "---\nname: executor\ndescription: Overridden executor\n"
            "model_tier: auxiliary\ntools: inherit\n---\nBODY\n",
        )
        monkeypatch.setattr(loader, "WORKSPACE_DIR", tmp_path)
        assert load_all_role_definitions() is first

        invalidate_role_cache()
        refreshed = load_all_role_definitions()
        assert refreshed[FunctionalRole.EXECUTOR].description == "Overridden executor"


class TestRoleBodiesDoNotOwnTheDepthRole:
    def test_no_body_hardcodes_a_depth_role(self):
        body = (get_roles_dir() / "executor" / "AGENTS.md").read_text(encoding="utf-8")
        assert "LEAF" not in body
        assert "ORCHESTRATOR" not in body
        assert "Do NOT spawn" not in body
