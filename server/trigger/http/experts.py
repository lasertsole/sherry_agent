"""Expert registry CRUD routes (expert-team mode, plan §4.1 steps 2/12).

GET    /experts               list every registered expert (+ team_count)
GET    /experts/one?id=…      one expert
POST   /experts               create/upsert an expert definition
PUT    /experts/:name         patch selected fields of one expert
DELETE /experts/:name         remove one expert definition

The registry is a JSON config layer (``APP_HOME/experts/<name>.json``). The
frontend store's mock mode is retired once this surface ships; the CRUD shape
matches the store contract exactly. Agent-layer imports stay FUNCTION-LEVEL:
``server.trigger.http`` is imported from the agent import graph, so a module-
scope import of ``agent.tools.*`` would be circular.
"""

from __future__ import annotations

from loguru import logger

from server.trigger.core import app
from server.trigger.http.helpers import bad_request, not_found, ok, read_body

# Fields the PUT patch endpoint accepts (identity ``name`` is path-bound).
_PATCHABLE = (
    "description",
    "persona_prompt",
    "model",
    "thinking",
    "functional_role",
    "depth",
    "skills",
    "mcp_servers",
    "tools_allow",
    "step_timeout_seconds",
    "goal_max_turns",
    "iteration_budget",
    "max_output_tokens",
    "context_window",
)


def _as_dict(config, counts: dict[str, int]) -> dict:
    """Serialize an ExpertConfig to the store's ExpertWithUsage shape."""
    return {
        "name": config.name,
        "description": config.description,
        "persona_prompt": config.persona_prompt,
        "model": config.model or "",
        "thinking": config.thinking or "",
        "functional_role": config.functional_role or "",
        "depth": config.depth or "",
        "skills": list(config.skills),
        "mcp_servers": list(config.mcp_servers),
        "tools_allow": list(config.tools_allow),
        "step_timeout_seconds": config.step_timeout_seconds or 0,
        "goal_max_turns": config.goal_max_turns or 0,
        "iteration_budget": config.iteration_budget or 0,
        "max_output_tokens": config.max_output_tokens or 0,
        "context_window": config.context_window or 0,
        "team_count": counts.get(config.name, 0),
    }


@app.get("/experts")
async def list_experts_handler(request):
    from agent.tools.expert_registry import list_experts
    from agent.tools.team_registry import team_usage_counts

    counts = team_usage_counts()
    return ok({"experts": [_as_dict(config, counts) for config in list_experts()]})


@app.get("/experts/one")
async def get_expert_handler(request):
    from agent.tools.expert_registry import ExpertRegistryError, load_expert
    from agent.tools.team_registry import team_usage_counts

    name = str(request.query_params.get("id") or "").strip()
    if not name:
        return bad_request("id (expert name) is required")
    try:
        config = load_expert(name)
    except ExpertRegistryError as exc:
        return not_found(str(exc))
    return ok({"expert": _as_dict(config, team_usage_counts())})


@app.post("/experts")
async def create_expert_handler(request):
    from agent.tools.expert_registry import ExpertConfig, ExpertRegistryError, save_expert

    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    name = str(body.get("name") or "").strip()
    persona = str(body.get("persona_prompt") or "").strip()
    if not name:
        return bad_request("name is required")
    if not persona:
        return bad_request("persona_prompt is required")
    config = ExpertConfig(
        name=name,
        description=str(body.get("description") or ""),
        persona_prompt=persona,
        model=(str(body["model"]) if body.get("model") else None),
        thinking=(str(body["thinking"]) if body.get("thinking") else None),
        functional_role=(str(body["functional_role"]) if body.get("functional_role") else None),
        depth=(str(body["depth"]) if body.get("depth") else None),
        skills=[str(s) for s in body.get("skills", []) if isinstance(s, str)],
        mcp_servers=[str(s) for s in body.get("mcp_servers", []) if isinstance(s, str)],
        tools_allow=[str(s) for s in body.get("tools_allow", []) if isinstance(s, str)],
        step_timeout_seconds=body.get("step_timeout_seconds"),
        goal_max_turns=body.get("goal_max_turns"),
        iteration_budget=body.get("iteration_budget"),
        max_output_tokens=body.get("max_output_tokens"),
        context_window=body.get("context_window"),
    )
    try:
        path = save_expert(config)
    except (ExpertRegistryError, ValueError, TypeError) as exc:
        logger.info("expert create rejected: name={} reason={}", name, exc)
        return bad_request(str(exc) or "invalid expert definition")
    return ok({"success": True, "expert": _as_dict(config, {}), "path": str(path)})


@app.put("/experts/:name")
async def update_expert_handler(request, path_params):
    from agent.tools.expert_registry import (
        ExpertConfig,
        ExpertRegistryError,
        load_expert,
        save_expert,
    )

    name = str(path_params.get("name") or "").strip()
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        current = load_expert(name)
    except ExpertRegistryError as exc:
        return not_found(str(exc))
    data = current.__dict__.copy()
    for key in _PATCHABLE:
        if key in body:
            data[key] = body[key]
    if not str(data.get("persona_prompt") or "").strip():
        return bad_request("persona_prompt cannot be empty")
    updated = ExpertConfig(**data)
    try:
        save_expert(updated)
    except (ExpertRegistryError, ValueError, TypeError) as exc:
        logger.info("expert update rejected: name={} reason={}", name, exc)
        return bad_request(str(exc) or "invalid expert definition")
    from agent.tools.team_registry import team_usage_counts

    return ok({"success": True, "expert": _as_dict(updated, team_usage_counts())})


@app.delete("/experts/:name")
async def delete_expert_handler(request, path_params):
    from agent.tools.expert_registry import ExpertRegistryError
    from agent.tools.team_registry import team_usage_counts

    name = str(path_params.get("name") or "").strip()
    counts = team_usage_counts()
    if counts.get(name, 0):
        return bad_request(f"expert {name!r} is referenced by {counts[name]} team(s)")
    try:
        from agent.tools.expert_registry import delete_expert

        delete_expert(name)
    except ExpertRegistryError as exc:
        if "not registered" in str(exc):
            return not_found(str(exc))
        return bad_request(str(exc))
    return ok({"success": True, "name": name})
