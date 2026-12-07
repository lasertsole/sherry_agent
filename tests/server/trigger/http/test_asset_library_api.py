"""Asset library and scaffold HTTP contracts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from server.trigger.http import asset_library, skills

pytestmark = [pytest.mark.unit]


class _Request:
    def __init__(self, body: dict | None = None) -> None:
        self._body = body

    def json(self):
        return self._body


def _payload(response) -> dict:
    return json.loads(response.description)


def test_list_route_is_registered_and_returns_manifests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        asset_library, "list_skills", lambda: [{"name": "demo", "version": "1.0.0"}]
    )

    response = asyncio.run(asset_library.list_asset_skills_handler(_Request()))

    assert int(response.status_code) == 200
    assert _payload(response)["skills"][0]["version"] == "1.0.0"


def test_add_conflict_is_409(monkeypatch: pytest.MonkeyPatch) -> None:
    def _conflict(*_args, **_kwargs):
        raise asset_library.SkillConflict("already exists")

    monkeypatch.setattr(asset_library, "add_skill", _conflict)
    monkeypatch.setattr(asset_library, "_source_dir", lambda *_a: Path("."))

    response = asyncio.run(
        asset_library.add_asset_skill_handler(_Request({"name": "demo", "source_type": "auto"}))
    )

    assert int(response.status_code) == 409


def test_copy_to_expert_route_maps_main_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def _copy(name: str, **kwargs):
        seen.update(kwargs)
        return {"name": name}

    monkeypatch.setattr(asset_library, "copy_between_agents", _copy)

    response = asyncio.run(
        asset_library.copy_skill_to_expert_handler(
            _Request(
                {
                    "name": "demo",
                    "expert_id": "researcher",
                    "from_expert_id": "main",
                }
            )
        )
    )

    assert int(response.status_code) == 200
    assert _payload(response)["skill"]["name"] == "demo"
    assert seen["target_expert_id"] == "researcher"
    assert seen["source_expert_id"] is None
    assert seen["target_category"] == "auto"


def test_scaffold_route_maps_service_errors_to_400(monkeypatch: pytest.MonkeyPatch) -> None:
    from server.service.skill_scaffold_service import SkillScaffoldError

    async def _scaffold(*_args):
        raise SkillScaffoldError("description is required")

    monkeypatch.setattr(skills.scaffold, "scaffold_skill", _scaffold)

    response = asyncio.run(skills.scaffold.scaffold_skill_handler(_Request({})))

    assert int(response.status_code) == 400
