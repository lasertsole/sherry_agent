"""Expert-team registry + team-session routes (Mode 2, plan §4.1 step 12).

GET    /teams                       list every registered team
GET    /teams/one?id=…              one team
GET    /teams/host-context?id=…     resolved host persona + member configs
POST   /teams                       create/upsert a team (expert-name refs)
PUT    /teams/:name                 patch selected fields of one team
DELETE /teams/:name                 remove one team
POST   /teams/session               bind a session to a team (opt-in host persona)
GET    /teams/session?session_id=…  a session's team binding
DELETE /teams/session               unbind (back to plain Mode 1)

Agent-layer imports are FUNCTION-LEVEL (``server.trigger.http`` is imported
from the agent import graph; a module-scope ``agent.tools`` import is circular).
"""

from __future__ import annotations

import asyncio

from loguru import logger

from server.trigger.core import app
from server.trigger.http.helpers import bad_request, not_found, ok, read_body

_PATCHABLE = ("description", "host", "members", "reusable")


def _as_dict(team) -> dict:
    return {
        "name": team.name,
        "description": team.description,
        "host": team.host,
        "members": list(team.members),
        "reusable": bool(team.reusable),
    }


@app.get("/teams")
async def list_teams_handler(request):  # noqa: ARG001 - no query params
    from agent.tools.team_registry import list_teams

    return ok({"teams": [_as_dict(team) for team in list_teams()]})


@app.get("/teams/one")
async def get_team_handler(request):
    from agent.tools.team_registry import TeamRegistryError, load_team

    name = str(request.query_params.get("id") or "").strip()
    if not name:
        return bad_request("id (team name) is required")
    try:
        return ok({"team": _as_dict(load_team(name))})
    except TeamRegistryError as exc:
        return not_found(str(exc))


@app.get("/teams/host-context")
async def get_host_context_handler(request):
    from agent.tools.team_registry import TeamRegistryError, team_host_context

    name = str(request.query_params.get("id") or "").strip()
    if not name:
        return bad_request("id (team name) is required")
    try:
        return ok({"context": await asyncio.to_thread(team_host_context, name)})
    except TeamRegistryError as exc:
        return not_found(str(exc))


@app.post("/teams")
async def create_team_handler(request):
    from agent.tools.team_registry import TeamConfig, TeamRegistryError, save_team

    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    name = str(body.get("name") or "").strip()
    if not name:
        return bad_request("name is required")
    config = TeamConfig(
        name=name,
        description=str(body.get("description") or ""),
        host=str(body.get("host") or "coordinator"),
        members=body.get("members") or [],
        reusable=bool(body.get("reusable", True)),
    )
    try:
        path = save_team(config)
    except (TeamRegistryError, ValueError, TypeError) as exc:
        logger.info("team create rejected: name={} reason={}", name, exc)
        return bad_request(str(exc) or "invalid team definition")
    return ok({"success": True, "team": _as_dict(config), "path": str(path)})


@app.put("/teams/:name")
async def update_team_handler(request, path_params):
    from agent.tools.team_registry import TeamConfig, TeamRegistryError, load_team, save_team

    name = str(path_params.get("name") or "").strip()
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        current = load_team(name)
    except TeamRegistryError as exc:
        return not_found(str(exc))
    data = current.__dict__.copy()
    for key in _PATCHABLE:
        if key in body:
            data[key] = body[key]
    updated = TeamConfig(**data)
    try:
        save_team(updated)
    except (TeamRegistryError, ValueError, TypeError) as exc:
        logger.info("team update rejected: name={} reason={}", name, exc)
        return bad_request(str(exc) or "invalid team definition")
    return ok({"success": True, "team": _as_dict(updated)})


@app.delete("/teams/:name")
async def delete_team_handler(request, path_params):
    from agent.tools.team_registry import TeamRegistryError, delete_team

    name = str(path_params.get("name") or "").strip()
    try:
        delete_team(name)
    except TeamRegistryError as exc:
        if "not registered" in str(exc):
            return not_found(str(exc))
        return bad_request(str(exc))
    return ok({"success": True, "name": name})


@app.post("/teams/session")
async def bind_team_session_handler(request):
    from server.service.team_session_service import bind_team_session

    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    session_id = str(body.get("session_id") or "").strip()
    team_name = str(body.get("team") or "").strip()
    if not session_id or not team_name:
        return bad_request("session_id and team are required")
    try:
        result = await asyncio.to_thread(bind_team_session, session_id, team_name)
    except ValueError as exc:
        return bad_request(str(exc) or "invalid session_id")
    except Exception as exc:  # TeamRegistryError and friends -> public-safe detail
        from server.trigger.http.helpers import failure_detail

        return bad_request(failure_detail(exc))
    return ok({"success": True, **result})


@app.get("/teams/session")
async def get_team_session_handler(request):
    from server.service.team_session_service import get_team_session

    session_id = str(request.query_params.get("session_id") or "").strip()
    if not session_id:
        return bad_request("session_id is required")
    try:
        return ok({"success": True, **await asyncio.to_thread(get_team_session, session_id)})
    except ValueError as exc:
        return bad_request(str(exc) or "invalid session_id")


@app.delete("/teams/session")
async def unbind_team_session_handler(request):
    from server.service.team_session_service import unbind_team_session

    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    session_id = str(body.get("session_id") or "").strip()
    if not session_id:
        return bad_request("session_id is required")
    try:
        return ok({"success": True, **await asyncio.to_thread(unbind_team_session, session_id)})
    except ValueError as exc:
        return bad_request(str(exc) or "invalid session_id")
