"""Skill HTTP endpoints honour the optional expert_id context."""

from __future__ import annotations

import pytest

from tests.server.conftest import http_response

from server.trigger.http.skills import catalog

pytestmark = [pytest.mark.unit]


class _Request:
    def __init__(self, query: dict | None = None, body: dict | None = None) -> None:
        self.query_params = query or {}
        self._body = body


def _payload(response) -> dict:
    import json

    return json.loads(response.description)


def test_list_skills_passes_expert_id_to_the_scanner(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []

    def _scan(*, use_cache: bool = False, expert_id: str | None = None):
        calls.append(expert_id)
        return [
            {
                "name": "private",
                "description": "d",
                "location": "./skills/auto/private/SKILL.md",
                "active": True,
                "scope": "all",
            }
        ]

    monkeypatch.setattr(catalog, "scan_skills", _scan)

    response = http_response(catalog.list_skills_handler(_Request({"expert_id": "researcher"})))

    assert calls == ["researcher"]
    assert _payload(response)["skills"][0]["name"] == "private"


def test_invalid_expert_id_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    def _scan(**_kwargs):
        raise AssertionError("scanner must not be called for an unsafe expert id")

    monkeypatch.setattr(catalog, "scan_skills", _scan)

    response = http_response(catalog.list_skills_handler(_Request({"expert_id": "../../etc"})))

    assert int(response.status_code) == 400
