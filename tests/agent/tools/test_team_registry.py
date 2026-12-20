"""The expert-team registry: persisted team definitions that reference experts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.tools.team_registry import (
    TeamConfig,
    TeamRegistryError,
    delete_team,
    list_teams,
    load_team,
    save_team,
    team_host_context,
    team_usage_counts,
)

pytestmark = [pytest.mark.unit]


@pytest.fixture
def teams_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "teams"
    monkeypatch.setattr("agent.tools.team_registry.TEAMS_DIR", target)
    return target


@pytest.fixture
def experts_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "experts"
    monkeypatch.setattr("agent.tools.expert_registry.EXPERTS_DIR", target)
    return target


def test_save_and_load_round_trip(teams_dir: Path):
    config = TeamConfig(
        name="web-team",
        description="Build the web app",
        host="coordinator",
        members=["frontend", "backend"],
    )

    path = save_team(config)

    assert path == teams_dir / "web-team.json"
    loaded = load_team("web-team")
    assert loaded.members == ["frontend", "backend"]
    assert loaded.host == "coordinator"
    assert loaded.reusable is True


def test_load_missing_team_raises(teams_dir: Path):
    with pytest.raises(TeamRegistryError, match="not registered"):
        load_team("nobody")


def test_malformed_definition_raises(teams_dir: Path):
    teams_dir.mkdir(parents=True)
    (teams_dir / "bad.json").write_text("{oops", encoding="utf-8")
    with pytest.raises(TeamRegistryError, match="malformed"):
        load_team("bad")


def test_invalid_names_refused(teams_dir: Path):
    for name in ("", "../escape", "a/b", "with space", "x" * 65):
        with pytest.raises(TeamRegistryError):
            save_team(TeamConfig(name=name))


def test_members_validated_and_deduplicated(teams_dir: Path):
    path = save_team(TeamConfig(name="duplicates", members=["fe", "fe", "be"]))
    assert json.loads(path.read_text())["members"] == ["fe", "be"]

    with pytest.raises(TeamRegistryError, match="expert-name string"):
        save_team(TeamConfig(name="bad-members", members=[42]))  # type: ignore[list-item]


def test_delete_team(teams_dir: Path):
    save_team(TeamConfig(name="temp"))
    delete_team("temp")
    assert not (teams_dir / "temp.json").exists()
    with pytest.raises(TeamRegistryError, match="not registered"):
        delete_team("temp")


def test_list_skips_malformed(teams_dir: Path):
    save_team(TeamConfig(name="good"))
    teams_dir.joinpath("broken.json").write_text("not json", encoding="utf-8")
    assert [team.name for team in list_teams()] == ["good"]


def test_unknown_keys_ignored_on_load(teams_dir: Path):
    teams_dir.mkdir(parents=True)
    (teams_dir / "future.json").write_text(
        json.dumps({"members": ["a"], "brand_new_field": 1}), encoding="utf-8"
    )
    assert load_team("future").members == ["a"]


def test_team_usage_counts(teams_dir: Path):
    save_team(TeamConfig(name="t1", members=["fe", "be"]))
    save_team(TeamConfig(name="t2", members=["fe", "db"]))
    assert team_usage_counts() == {"fe": 2, "be": 1, "db": 1}


def test_host_context_resolves_members_and_reports_missing(teams_dir: Path, experts_dir: Path):
    from agent.tools.expert_registry import ExpertConfig, save_expert

    save_expert(ExpertConfig(name="fe", persona_prompt="Frontend.", skills=["code_wiki"]))
    save_team(TeamConfig(name="t", host="coordinator", members=["fe", "ghost"]))

    context = team_host_context("t")

    assert context["team"] == "t"
    assert "coordinate" in context["host_prompt"].lower()
    assert context["members"][0]["name"] == "fe"
    assert context["members"][0]["persona_prompt"] == "Frontend."
    assert context["missing"] == ["ghost"]


def test_host_context_custom_host_prompt(teams_dir: Path):
    save_team(TeamConfig(name="t", host="You are a strict coordinator."))
    assert team_host_context("t")["host_prompt"] == "You are a strict coordinator."


def test_default_host_prompt_is_coordination_only():
    from agent.tools.team_registry import DEFAULT_HOST_PROMPT

    lowered = DEFAULT_HOST_PROMPT.lower()
    assert "wait_all" in lowered
    assert "do not" in lowered or "do NOT" in DEFAULT_HOST_PROMPT
    assert "no terminal" in lowered
    assert "no writing code" in lowered
