"""Auto-skill deletion and pin endpoints.

Deleting an auto skill is pined-aware: `delete_skill` rejects any skill that
is pinned, and resolves nested `skills/auto/<category>/<skill>/`
paths via `_skill_dir`.

Pinning is curator-aware: pinned skills bypass all automatic transitions and
are rejected by `delete_skill`. The endpoint toggles the `pinned` flag in the
usage record via `pin_skill` / `unpin_skill`, mirroring the delete handler's
name validation and snapshot rebuild.
"""

from server.trigger.core import app
from server.trigger.http.helpers import read_body
import shutil

from loguru import logger
from config import expert_auto_skills_dir
from context_engine.curator.usage import (
    delete_skill,
    pin_skill,
    unpin_skill,
)

from server.trigger.http.skills._shared import (
    _json_response,
    _read_skills_state,
    _rebuild_snapshot,
    _validate_skill_name,
    _write_skills_state,
    resolve_expert_id,
)


def _expert_skill_dir(expert_id: str, name: str):
    """Locate an auto skill inside one expert's private tree."""
    base = expert_auto_skills_dir(expert_id)
    direct = base / name
    if (direct / "SKILL.md").is_file():
        return direct
    for skill_md in base.glob("**/SKILL.md"):
        if skill_md.parent.name == name:
            return skill_md.parent
    return None


@app.post("/skills/delete")
async def delete_auto_skill_handler(request):
    """Delete an auto skill from disk.

    Accepts a JSON body: {"name": string}. The user-facing client MUST show a
    confirmation dialog before invoking this endpoint, since deletion is
    irreversible. Pinned or fixed skills are rejected by `delete_skill`.
    """
    body = read_body(request)
    if body is None:
        return _json_response(400, {"success": False, "message": "Invalid JSON body"})
    try:
        expert_id = resolve_expert_id(body.get("expert_id"))
    except ValueError as exc:
        return _json_response(400, {"success": False, "message": str(exc)})

    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        return _json_response(400, {"success": False, "message": "Missing or invalid 'name'"})
    name = name.strip()

    err = _validate_skill_name(name)
    if err:
        return _json_response(400, {"success": False, "message": err})

    if expert_id:
        skill_dir = _expert_skill_dir(expert_id, name)
        if skill_dir is None:
            return _json_response(404, {"success": False, "message": f"Skill '{name}' not found"})
        shutil.rmtree(skill_dir)
        state = _read_skills_state(expert_id)
        state.pop(name, None)
        _write_skills_state(state, expert_id)
        ok, msg = True, ""
    else:
        ok, msg = delete_skill(name)
    logger.info(f"Auto skill delete: name={name}, expert={expert_id}, ok={ok} msg={msg}")
    if not ok:
        return _json_response(400, {"success": False, "message": msg})

    # Rebuild the main snapshot so the deleted skill disappears from the
    # agent's effective skill prompt. Expert trees are scanned live.
    if expert_id:
        _rebuild_snapshot(expert_id)
    else:
        _rebuild_snapshot()
    return _json_response(200, {"success": True, "name": name})


@app.post("/skills/pin")
async def pin_auto_skill_handler(request):
    """Pin or unpin an auto skill.

    Accepts a JSON body: {"name": string, "pinned": bool}. When `pinned` is
    true the skill is pinned (curator will never merge or remove it); when
    false it is unpinned. The skill must already exist under `skills/auto/`.
    """
    body = read_body(request)
    if body is None:
        return _json_response(400, {"success": False, "message": "Invalid JSON body"})
    try:
        expert_id = resolve_expert_id(body.get("expert_id"))
    except ValueError as exc:
        return _json_response(400, {"success": False, "message": str(exc)})

    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        return _json_response(400, {"success": False, "message": "Missing or invalid 'name'"})
    name = name.strip()

    pinned = body.get("pinned")
    if not isinstance(pinned, bool):
        return _json_response(
            400,
            {"success": False, "message": "Missing or invalid 'pinned' (must be boolean)"},
        )

    err = _validate_skill_name(name)
    if err:
        return _json_response(400, {"success": False, "message": err})

    if expert_id:
        if _expert_skill_dir(expert_id, name) is None:
            return _json_response(404, {"success": False, "message": f"Skill '{name}' not found"})
        state = _read_skills_state(expert_id)
        entry = dict(state.get(name) or {})
        entry["pinned"] = pinned
        state[name] = entry
        _write_skills_state(state, expert_id)
        ok, msg = True, ""
    else:
        ok, msg = pin_skill(name) if pinned else unpin_skill(name)
    logger.info(
        f"Auto skill pin: name={name}, expert={expert_id}, pinned={pinned}, ok={ok} msg={msg}"
    )
    if not ok:
        return _json_response(400, {"success": False, "message": msg})

    # Rebuild the main snapshot so the agent's effective skill prompt reflects
    # the new pinned state. Expert trees are scanned live.
    if expert_id:
        _rebuild_snapshot(expert_id)
    else:
        _rebuild_snapshot()
    return _json_response(200, {"success": True, "name": name, "pinned": pinned})
