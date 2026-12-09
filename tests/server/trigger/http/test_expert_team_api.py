"""The expert/team HTTP surface + team-session binding service."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from runtime import StateKey, state_register_db, state_register_mem
from server.trigger.http import experts as experts_http
from server.trigger.http import teams as teams_http

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def registries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    experts = tmp_path / "experts"
    experts.mkdir()
    teams = tmp_path / "teams"
    teams.mkdir()
    monkeypatch.setattr("agent.tools.expert_registry.EXPERTS_DIR", experts)
    monkeypatch.setattr("agent.tools.team_registry.TEAMS_DIR", teams)
    (experts / "fe.json").write_text(
        json.dumps({"persona_prompt": "Frontend.", "skills": ["code_wiki"]}), encoding="utf-8"
    )
    (experts / "be.json").write_text(json.dumps({"persona_prompt": "Backend."}), encoding="utf-8")
    return experts, teams


def _payload(response) -> dict:
    return json.loads(response.description)


def _request(body=None, query=None):
    class _Request:
        def __init__(self):
            self.query_params = query or {}
            self._body = body

        def json(self):
            if self._body is None:
                raise ValueError("no body")
            return self._body

    return _Request()


# ── experts API ──────────────────────────────────────────────────────────────


async def test_experts_list_includes_team_count(registries):
    await teams_http.create_team_handler(_request({"name": "web", "members": ["fe", "be"]}))
    response = await experts_http.list_experts_handler(_request())
    experts = {item["name"]: item for item in _payload(response)["experts"]}
    assert experts["fe"]["team_count"] == 1
    assert experts["fe"]["persona_prompt"] == "Frontend."
    assert "mcp_servers" in experts["fe"]


async def test_experts_create_and_patch(registries):
    created = await experts_http.create_expert_handler(
        _request({"name": "qa", "persona_prompt": "QA.", "skills": ["tests"]})
    )
    assert _payload(created)["success"] is True

    patched = await experts_http.update_expert_handler(
        _request({"thinking": "high"}), {"name": "qa"}
    )
    assert _payload(patched)["expert"]["thinking"] == "high"
    assert _payload(patched)["expert"]["persona_prompt"] == "QA."


async def test_experts_create_rejects_missing_persona(registries):
    response = await experts_http.create_expert_handler(_request({"name": "x"}))
    assert response.status_code == 400
    assert "persona_prompt" in _payload(response)["message"]


async def test_expert_delete_blocked_when_referenced(registries):
    await teams_http.create_team_handler(_request({"name": "web", "members": ["fe"]}))
    response = await experts_http.delete_expert_handler(_request(), {"name": "fe"})
    assert response.status_code == 400
    assert "referenced" in _payload(response)["message"]


async def test_expert_delete_ok_when_unreferenced(registries):
    response = await experts_http.delete_expert_handler(_request(), {"name": "be"})
    assert _payload(response)["success"] is True


# ── teams API ────────────────────────────────────────────────────────────────


async def test_teams_crud_and_host_context(registries):
    created = await teams_http.create_team_handler(
        _request({"name": "web", "members": ["fe", "be"], "host": "coordinator"})
    )
    assert _payload(created)["team"]["members"] == ["fe", "be"]

    listed = await teams_http.list_teams_handler(_request())
    assert [t["name"] for t in _payload(listed)["teams"]] == ["web"]

    ctx = await teams_http.get_host_context_handler(_request(query={"id": "web"}))
    context = _payload(ctx)["context"]
    assert "coordinate" in context["host_prompt"].lower()
    assert {m["name"] for m in context["members"]} == {"fe", "be"}

    patched = await teams_http.update_team_handler(_request({"members": ["fe"]}), {"name": "web"})
    assert _payload(patched)["team"]["members"] == ["fe"]

    deleted = await teams_http.delete_team_handler(_request(), {"name": "web"})
    assert _payload(deleted)["success"] is True


async def test_teams_unknown_host_context_404(registries):
    response = await teams_http.get_host_context_handler(_request(query={"id": "ghost"}))
    assert response.status_code == 404


# ── team session binding ─────────────────────────────────────────────────────


async def test_team_session_bind_get_unbind(registries):
    from server.service.session.team_binding import (
        bind_team_session,
        get_team_session,
        unbind_team_session,
    )

    sid = "team-session-test"
    for register in (state_register_mem, state_register_db):
        register.clear_session(sid)
    try:
        await teams_http.create_team_handler(_request({"name": "web", "members": ["fe"]}))
        bound = bind_team_session(sid, "web")
        assert bound["team"] == "web"
        assert state_register_mem.get_state(sid, StateKey.TEAM_ID) == "web"
        assert "coordinate" in state_register_mem.get_state(sid, StateKey.TEAM_HOST_PROMPT).lower()

        view = get_team_session(sid)
        assert view["bound"] is True
        assert [m["name"] for m in view["members"]] == ["fe"]

        unbind_team_session(sid)
        assert get_team_session(sid)["bound"] is False
        assert state_register_mem.get_state(sid, StateKey.TEAM_HOST_PROMPT, None) is None
    finally:
        for register in (state_register_mem, state_register_db):
            register.clear_session(sid)


async def test_bind_rejects_unsafe_session_id(registries):
    from server.service.session.team_binding import bind_team_session

    with pytest.raises(ValueError, match="invalid session_id"):
        bind_team_session("../escape", "web")


async def test_bind_team_session_route(registries):
    await teams_http.create_team_handler(_request({"name": "web", "members": ["fe"]}))
    sid = "team-route-test"
    for register in (state_register_mem, state_register_db):
        register.clear_session(sid)
    try:
        response = await teams_http.bind_team_session_handler(
            _request({"session_id": sid, "team": "web"})
        )
        assert _payload(response)["success"] is True
        view = await teams_http.get_team_session_handler(_request(query={"session_id": sid}))
        assert _payload(view)["bound"] is True
    finally:
        for register in (state_register_mem, state_register_db):
            register.clear_session(sid)
