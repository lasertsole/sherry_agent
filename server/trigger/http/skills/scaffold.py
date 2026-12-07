"""Skill creation wizard endpoint."""

from __future__ import annotations

from loguru import logger

from server.trigger.core import app
from server.trigger.http.helpers import bad_request, ok, read_body
from server.service.skill_scaffold_service import SkillScaffoldError, scaffold_skill


@app.post("/skills/scaffold")
async def scaffold_skill_handler(request):
    """Generate a SKILL.md skeleton from a user description."""
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        result = await scaffold_skill(
            str(body.get("description") or ""),
            body.get("name"),
            body.get("expert_id"),
        )
    except (SkillScaffoldError, ValueError) as exc:
        logger.info("skill scaffold rejected: {}", exc)
        return bad_request(str(exc))
    return ok(result)
