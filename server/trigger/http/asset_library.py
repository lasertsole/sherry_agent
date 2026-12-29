"""Asset library skill repository endpoints."""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from config import (
    USER_SKILLS_DIR,
    expert_auto_skills_dir,
    expert_plugin_skills_dir,
    validate_expert_id,
)
from server.trigger.core import app
from server.trigger.http.helpers import bad_request, not_found, ok, read_body, to_text_response
from server.service.asset_library_service import (
    AssetLibraryError,
    SkillConflict,
    add_skill,
    copy_between_agents,
    delete_skill,
    get_skill,
    import_skills,
    list_skills,
    set_version,
)


def _expert_id(raw: object) -> str | None:
    """Normalize 'main'/empty to None; validate every other expert id."""
    value = str(raw or "").strip()
    if not value or value == "main":
        return None
    return validate_expert_id(value)


def _category(raw: object, *, default: str = "auto") -> str:
    value = str(raw or default).strip()
    if value == "third_party":
        return "plugins"
    if value == "auto":
        return "auto"
    raise AssetLibraryError("category must be 'auto' or 'third_party'")


def _source_dir(expert_id: str | None, category: str, name: str) -> Path:
    if expert_id:
        base = (
            expert_auto_skills_dir(expert_id)
            if category == "auto"
            else expert_plugin_skills_dir(expert_id)
        )
    else:
        base = USER_SKILLS_DIR / category
    return base / validate_expert_id(name)


def _target_dir(expert_id: str | None, category: str) -> Path:
    if expert_id:
        return (
            expert_auto_skills_dir(expert_id)
            if category == "auto"
            else expert_plugin_skills_dir(expert_id)
        )
    return USER_SKILLS_DIR / category


@app.get("/asset-library/skills")
async def list_asset_skills_handler(request):
    return ok({"skills": list_skills()})


@app.get("/asset-library/skills/<name>")
async def get_asset_skill_handler(request, path_params):
    skill = get_skill(str(path_params.get("name") or ""))
    if skill is None:
        return not_found("skill is not in the asset library")
    return ok({"skill": skill})


@app.post("/asset-library/skills")
async def add_asset_skill_handler(request):
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        name = str(body.get("name") or "").strip()
        if not name:
            raise AssetLibraryError("name is required")
        source_type = str(body.get("source_type") or "auto").strip()
        category = _category(source_type)
        expert_id = _expert_id(body.get("source_expert_id"))
        overwrite = bool(body.get("overwrite", False))
        manifest = add_skill(
            name,
            _source_dir(expert_id, category, name),
            source_type=source_type,
            source_expert_id=expert_id,
            overwrite=overwrite,
        )
    except SkillConflict as exc:
        return to_text_response(409, {"success": False, "message": str(exc)})
    except (AssetLibraryError, ValueError) as exc:
        logger.info("asset library add rejected: {}", exc)
        return bad_request(str(exc))
    return ok({"success": True, "skill": manifest})


@app.post("/asset-library/skills/import")
async def import_asset_skills_handler(request):
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        names = body.get("names")
        if not isinstance(names, list) or not names:
            raise AssetLibraryError("names must be a non-empty list")
        expert_id = _expert_id(body.get("target_expert_id"))
        category = _category(body.get("target_category"), default="auto")
        target = _target_dir(expert_id, category)
        target.mkdir(parents=True, exist_ok=True)
        imported = import_skills(
            [str(name) for name in names], target, overwrite=bool(body.get("overwrite", False))
        )
    except SkillConflict as exc:
        return to_text_response(409, {"success": False, "message": str(exc)})
    except (AssetLibraryError, ValueError) as exc:
        logger.info("asset library import rejected: {}", exc)
        return bad_request(str(exc))
    return ok({"success": True, "skills": imported})


@app.post("/skills/copy-to-expert")
async def copy_skill_to_expert_handler(request):
    """Copy one skill between agent trees (main <-> expert, expert <-> expert)."""
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        name = str(body.get("name") or "").strip()
        if not name:
            raise AssetLibraryError("name is required")
        copied = copy_between_agents(
            name,
            target_expert_id=_expert_id(body.get("expert_id")),
            target_category=_category(body.get("target_category"), default="auto"),
            source_expert_id=_expert_id(body.get("from_expert_id")),
            source_category=_category(body.get("source_category"), default="auto"),
            overwrite=bool(body.get("overwrite", False)),
        )
    except SkillConflict as exc:
        return to_text_response(409, {"success": False, "message": str(exc)})
    except (AssetLibraryError, ValueError) as exc:
        logger.info("skill copy-to-expert rejected: {}", exc)
        return bad_request(str(exc))
    return ok({"success": True, "skill": copied})


@app.put("/asset-library/skills/<name>/version")
async def update_asset_skill_version_handler(request, path_params):
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        manifest = set_version(str(path_params.get("name") or ""), str(body.get("version") or ""))
    except (AssetLibraryError, ValueError) as exc:
        return bad_request(str(exc))
    return ok({"success": True, "skill": manifest})


@app.delete("/asset-library/skills/<name>")
async def delete_asset_skill_handler(request, path_params):
    removed = delete_skill(str(path_params.get("name") or ""))
    if not removed:
        return not_found("skill is not in the asset library")
    return ok({"success": True})
