"""Skill catalog endpoints: list skills and read a skill's files."""

from server.trigger.core import app
from loguru import logger
from skills.loader import scan_skills, parse_frontmatter
from context_engine.curator.usage import is_pinned

from server.trigger.http.skills._shared import (
    _build_skill_file_tree,
    _get_category,
    _read_skills_state,
    resolve_expert_id,
)


def _requested_expert_id(request) -> str | None:
    params = getattr(request, "query_params", None) or {}
    return resolve_expert_id(params.get("expert_id", None))


@app.get("/skills")
async def list_skills_handler(request):
    try:
        expert_id = _requested_expert_id(request)
    except ValueError as exc:
        return {"error": str(exc)}, {}, 400
    skills = scan_skills(use_cache=False, expert_id=expert_id)
    expert_state = _read_skills_state(expert_id) if expert_id else {}
    result = []
    for s in skills:
        result.append(
            {
                "name": s["name"],
                "description": s["description"],
                "location": s["location"],
                "category": _get_category(s["location"]),
                # Enabled state: uploaded third-party skills default inactive;
                # the composer's `$` picker only lists active skills.
                "active": bool(s.get("active", True)),
                # Visibility scope from the SKILL.md frontmatter (default "all").
                "scope": s.get("scope", "all"),
                # Pin/fix state is a main-agent ledger; expert views have no
                # global pin controls.
                "pinned": (
                    is_pinned(s["name"])
                    if not expert_id
                    else bool(expert_state.get(s["name"], {}).get("pinned", False))
                ),
            }
        )
    result.sort(key=lambda x: (x["category"], x["name"]))
    logger.debug(f"Listed skills: count={len(result)}")
    return {"skills": result}


@app.get("/skills/*skill_path")
async def read_skill_handler(request, path_params):
    from config import APP_HOME, ROOT_DIR, expert_skills_dir

    try:
        expert_id = _requested_expert_id(request)
    except ValueError as exc:
        return {"error": str(exc)}, {}, 400

    skill_path = path_params["skill_path"]
    full_path = None
    if skill_path.startswith("skills/pip/"):
        # Virtual location of a skill shipped inside an installed pip package:
        # map ./skills/pip/<app>/… back to site-packages/cli_anything/<app>/skills/…
        # (read-only; the app segment is a single literal, never a path).
        from skills.loader import pip_skill_dirs

        parts = skill_path.split("/")
        app = parts[2] if len(parts) > 2 else ""
        rest = "/".join(parts[3:]) or "SKILL.md"
        skill_dir = next((d for d in pip_skill_dirs() if d.parent.name == app), None)
        if skill_dir is not None and app not in (".", ".."):
            candidate = (skill_dir / rest).resolve()
            root = skill_dir.resolve()
            if candidate.is_file() and candidate.is_relative_to(root):
                full_path = candidate
    # Path-traversal guard: resolve and confine to the app roots before touching
    # the filesystem — `skill_path` is a URL wildcard, so a raw join would allow
    # `../../.env`. Both roots count (a packaged build keeps builtin skills in
    # the read-only ROOT_DIR and user skills under APP_HOME). An expert's
    # logical `skills/auto|plugins/...` path is mapped back to its private tree.
    candidates = [APP_HOME / skill_path, ROOT_DIR / skill_path]
    roots = (APP_HOME.resolve(), ROOT_DIR.resolve())
    if expert_id:
        expert_root = expert_skills_dir(expert_id)
        if skill_path.startswith("skills/auto/") or skill_path.startswith("skills/plugins/"):
            candidates.insert(0, expert_root / skill_path[len("skills/") :])
        roots = (*roots, expert_root.resolve())
    if full_path is None:
        for candidate in candidates:
            resolved = candidate.resolve()
            if not resolved.is_file() or not any(resolved.is_relative_to(root) for root in roots):
                continue
            full_path = resolved
            break
    if full_path is None:
        logger.warning(f"Skill file not found: {skill_path}")
        return {"error": "Skill file not found"}, {}, 404

    content = full_path.read_text(encoding="utf-8")
    meta = parse_frontmatter(content)
    category = _get_category(f"./{skill_path}")
    files = _build_skill_file_tree(full_path.parent)

    logger.debug(f"Read skill: path={skill_path}, name={meta.get('name', '')}, files={len(files)}")
    return {
        "name": str(meta.get("name", full_path.parent.name)),
        "description": str(meta.get("description", "")),
        "content": content,
        "category": category,
        "location": f"./{skill_path}",
        "files": files,
    }
