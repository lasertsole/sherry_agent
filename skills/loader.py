"""Skills loader and snapshot builder."""

import json
import yaml
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape
from loguru import logger
from config import (
    SKILLS_DIR,
    SKILLS_SNAPSHOT_FILE,
    SKILLS_STATE_FILE,
    SKILL_DISCOVERY_ROOTS,
    USER_SKILLS_DIR,
    ASSET_LIBRARY_SKILLS_DIR,
    expert_skills_dir,
    expert_skills_state_file,
    is_allowed_skill_path,
)
from pub.func.message.token_truncation import truncate_by_tokens


def _xml_text(value: Any) -> str:
    """Escape a value for the ``<available_skills>`` prompt block.

    ``name`` and ``description`` come from SKILL.md frontmatter, which is
    untrusted for third-party (uploaded / clawhub) skills: without escaping, a
    description containing ``</description></skill>`` closes the tags and lets
    the skill inject arbitrary instructions into the system prompt.

    @param value Raw frontmatter value (usually a string).
    @returns The escaped text, safe to embed between XML tags.
    """
    return _xml_escape(str(value if value is not None else ""))


def parse_frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    return yaml.safe_load(parts[1]) or {}


def _read_skills_state(state_file: Path | None = None) -> dict[str, dict[str, bool]]:
    """Read a skills state file defensively.

    Returns a mapping of skill name -> {"active": bool}. Missing or malformed
    files degrade to an empty dict. An expert passes its own state file so an
    uploaded skill's active flag never leaks between agents.
    """
    path = state_file or SKILLS_STATE_FILE
    try:
        if not path.exists():
            return {}
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        result: dict[str, dict[str, bool]] = {}
        for key, value in data.items():
            if isinstance(value, dict) and isinstance(value.get("active"), bool):
                result[str(key)] = {"active": value["active"]}
        return result
    except (OSError, json.JSONDecodeError):
        return {}


def _is_third_party(location: str) -> bool:
    """Return True for installed (plugins/) and pip-provided skills."""
    return Path(location).parts[:2] in (("skills", "plugins"), ("skills", "pip"))


def pip_skill_dirs() -> tuple[Path, ...]:
    """Skill directories shipped inside installed ``cli_anything`` packages.

    ``pip install cli-anything-<app>`` puts the skill at
    ``site-packages/cli_anything/<app>/skills/SKILL.md``. These are scanned as
    read-only pip skills (never copied into the repo). A frozen build has no
    pip site-packages, so the tuple is empty there — the feature is for source
    runs / venvs. ``SHERRY_PIP_SKILLS=0`` disables the scan (operators who do
    not want installed packages injecting prompt text; tests set it).
    """
    import os
    import site as _site

    if os.environ.get("SHERRY_PIP_SKILLS", "1").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
    ):
        return ()

    bases: list[str] = []
    try:
        bases.extend(_site.getsitepackages())
    except Exception:  # noqa: BLE001, S110 - a broken site module means no pip skills
        pass
    try:
        bases.append(_site.getusersitepackages())
    except Exception:  # noqa: BLE001, S110 - same
        pass
    dirs: list[Path] = []
    for base in bases:
        root = Path(base)
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("cli_anything/*/skills/SKILL.md")):
            if skill_md.is_file():
                dirs.append(skill_md.parent)
    return tuple(dict.fromkeys(dirs))


def _skill_source(location: str) -> str:
    """The on-disk category of a skill location (builtin/auto/plugins/pip)."""
    parts = location.strip("./").split("/")
    return parts[1] if len(parts) > 1 and parts[0] == "skills" else "other"


def read_skills_snapshot() -> list[dict[str, str]] | None:
    """Read the cached skills snapshot written by build_skills_snapshot().

    Returns None when the snapshot file does not exist. Lives on the loader
    (its only consumer is scan_skills) so skills_snapshot can depend on the
    loader one-directionally instead of forming an import cycle.
    """
    file_path = SKILLS_SNAPSHOT_FILE
    if not file_path.exists():
        return None
    with open(file_path, encoding="utf-8") as f:
        return json.loads(f.read())


# Scope visibility values for the ``scope:`` frontmatter field. The canonical
# implementation lives in agent/tools/pub_base/skill_utils.py
# (normalize_skill_scope / skill_visible_to). It is deliberately duplicated
# here as a tiny helper instead of imported: skill_utils imports skills.loader
# at module level (circular import), and importing anything from the
# agent.tools package would drag its heavyweight __init__ (full tool registry
# + langchain) into the lightweight `skills` package import chain.
_SKILL_SCOPES = ("all", "main_only", "subagent_only")


def _normalize_scope(raw: Any) -> str:
    """Normalize a ``scope:`` frontmatter value; invalid/absent -> "all"."""
    if raw is None:
        return "all"
    value = str(raw).strip().lower()
    return value if value in _SKILL_SCOPES else "all"


# Functional-role values for the ``roles:`` frontmatter field. Canonical
# implementation: agent/tools/pub_base/skill_utils.py (VALID_SKILL_ROLES).
# Duplicated for the same import-cycle reason as _SKILL_SCOPES.
_SKILL_ROLES = ("executor", "explore")
_LEGACY_SKILL_ROLE_ALIASES = {
    "general": "executor",
    "researcher": "explore",
    "librarian": "explore",
}


def _normalize_roles(raw: Any) -> list[str] | None:
    """Normalize a ``roles:`` frontmatter value; absent/all-invalid -> None.

    ``None`` means "visible to every role" (the backward-compatible default).
    A scalar string is accepted as one role; duplicates collapse; a present
    value with no valid entry falls back to ``None`` (fail-open visibility —
    the write path is what refuses an invalid value).
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list | tuple | set | frozenset):
        return None
    roles: list[str] = []
    for item in raw:
        value = str(item).strip().lower()
        value = _LEGACY_SKILL_ROLE_ALIASES.get(value, value)
        if value in _SKILL_ROLES and value not in roles:
            roles.append(value)
    return roles or None


def _skill_visible_to(
    skill: dict[str, Any], caller_scope: str, caller_role: str | None = None
) -> bool:
    """Return True when *skill* is visible to a caller with *caller_scope*.

    Visibility contract: "main" sees skills whose scope != "subagent_only";
    "subagent" sees skills whose scope != "main_only". Unknown caller scopes
    degrade to "main"; unknown skill scopes default to "all" (both callers).

    A ``roles: [...]`` skill is additionally visible only to those functional
    roles; an absent field (or a caller without a role: the main agent, or the
    identity GENERAL role) skips the role check.

    Canonical implementation: agent/tools/pub_base/skill_utils.py
    (see the comment on _SKILL_SCOPES above for why this is duplicated).
    """
    scope = _normalize_scope(skill.get("scope") if isinstance(skill, dict) else None)
    caller = str(caller_scope or "").strip().lower()
    if caller not in ("main", "subagent"):
        caller = "main"
    if caller == "subagent":
        if scope == "main_only":
            return False
    elif scope == "subagent_only":
        return False
    roles = _normalize_roles(skill.get("roles") if isinstance(skill, dict) else None)
    if roles is not None and caller_role is not None:
        role = str(caller_role).strip().lower()
        if role and role not in roles:
            return False
    return True


def _feature_off_skill_names() -> set[str]:
    """Skill names hidden because their backing feature switch is off.

    A playbook must not be advertised while the tools it teaches do not exist.
    Read at scan time (the same restart semantics as the tool registration it
    mirrors): flipping ``SHERRY_BROWSER_AGENT_ENABLED`` re-scans on the next
    boot, exactly like ``build_browser_tools()`` does.
    """
    from config.features import BROWSER_AGENT, DESKTOP_AGENT

    hidden = set()
    if not BROWSER_AGENT["enabled"]:
        hidden.add("browser")
    if not DESKTOP_AGENT["enabled"]:
        hidden.add("desktop")
    return hidden


def _skill_entry(
    skill_file: Path,
    *,
    location: str,
    active: bool,
) -> dict[str, Any]:
    """Build one catalogue entry from a SKILL.md (the ONE parser both scans use)."""
    content = skill_file.read_text(encoding="utf-8")
    meta = parse_frontmatter(content)
    return {
        "name": str(meta.get("name", skill_file.parent.name)),
        "description": str(meta.get("description", "")),
        "when_to_use": str(meta.get("when_to_use", "") or "").strip(),
        "when_not_to_use": str(meta.get("when_not_to_use", "") or "").strip(),
        "location": location,
        "scope": _normalize_scope(meta.get("scope")),
        "roles": _normalize_roles(meta.get("roles")),
        "active": active,
        "source": _skill_source(location),
    }


def scan_skills(use_cache: bool = True, expert_id: str | None = None) -> list[dict[str, Any]]:
    """Scan builtin + auto + plugins skills for one agent context.

    ``expert_id=None`` is the unchanged main-agent view (and the only path that
    uses the on-disk snapshot). An expert sees the SHARED builtin skills plus
    its own private auto/plugins tree; the main agent's learned skills are
    invisible. Expert scans deliberately bypass the shared snapshot: a single
    global cache cannot represent per-agent roots, and a stale hit here would
    silently cross-contaminate experts.
    """
    if expert_id:
        expert_root = expert_skills_dir(expert_id)
        expert_root.mkdir(parents=True, exist_ok=True)
        state = _read_skills_state(expert_skills_state_file(expert_id))
        roots = (SKILLS_DIR, expert_root)
    else:
        if use_cache:
            cached: list[dict[str, str]] | None = read_skills_snapshot()

            if cached:
                return cached
        state = _read_skills_state()
        # Resolved from the MODULE names (not config directly): tests swap the
        # tree by patching these attributes, and a packaged build only differs
        # in where USER_SKILLS_DIR points.
        roots = (SKILLS_DIR,) if USER_SKILLS_DIR == SKILLS_DIR else (SKILLS_DIR, USER_SKILLS_DIR)

    skills: list[dict[str, Any]] = []
    seen_paths = set()  # for deduplication

    for root in roots:
        for skill_file in root.glob("**/SKILL.md"):
            if any(part.startswith(".") for part in skill_file.relative_to(root).parts):
                continue
            if not is_allowed_skill_path(skill_file, root):
                logger.warning(
                    "Ignoring SKILL.md outside allowed roots "
                    f"({', '.join(SKILL_DISCOVERY_ROOTS)}): {skill_file}"
                )
                continue
            if expert_id and root == SKILLS_DIR:
                # An expert shares ONLY builtin; the main agent's auto/plugins
                # are private to it and must not appear in a child's catalogue.
                if skill_file.relative_to(root).parts[0] != "builtin":
                    continue
            if skill_file in seen_paths:
                continue
            seen_paths.add(skill_file)

            content = skill_file.read_text(encoding="utf-8")
            meta = parse_frontmatter(content)
            name = str(meta.get("name", skill_file.parent.name))
            # Relative to the HOME the tree lives in (``root.parent`` is
            # ``skills/``), so both trees report the checkout shape —
            # ``./skills/builtin/...`` / ``./skills/auto/...`` /
            # ``./skills/plugins/...`` — and every reader keeps working
            # unchanged (``config.resolve_app_path`` maps it back).
            if expert_id and root != SKILLS_DIR:
                # The expert root lives under ``experts_skills/<name>/`` while
                # every reader expects the logical ``skills/<category>/…``
                # shape (HTTP category mapping, pin state, client bridge).
                location = f"./skills/{skill_file.relative_to(root).as_posix()}"
            else:
                rel = skill_file.relative_to(root.parent)
                location = f"./{rel.as_posix()}"

            if _is_third_party(location):
                # Uploaded third-party skills default to inactive unless the state
                # file explicitly marks them active.
                active = bool(state.get(name, {}).get("active", False))
            else:
                # Builtin / auto skills are always active.
                active = True

            skills.append(
                _skill_entry(
                    skill_file,
                    location=location,
                    active=active,
                )
            )

    # Installed CLI-Anything packages: discovered in site-packages, never
    # copied into the repo. Active by default (the operator installed the
    # package); a same-named repo skill (builtin/auto/plugins) wins.
    if expert_id is None:
        existing_names = {skill["name"] for skill in skills}
        for skill_dir in pip_skill_dirs():
            try:
                entry = _skill_entry(
                    skill_dir / "SKILL.md",
                    location=f"./skills/pip/{skill_dir.parent.name}/SKILL.md",
                    active=True,
                )
            except OSError as exc:
                logger.warning("Ignoring unreadable pip skill {}: {}", skill_dir, exc)
                continue
            if entry["name"] in existing_names:
                continue
            skills.append(entry)
            existing_names.add(entry["name"])

    hidden = _feature_off_skill_names()
    if hidden:
        skills = [skill for skill in skills if skill["name"] not in hidden]
    skills.sort(key=lambda x: x["name"])
    return skills


def scan_asset_library_skills() -> list[dict[str, Any]]:
    """List the central repository's manifests (name/version/provenance).

    The repository is a separate tree from the runtime skill roots: entries are
    NOT automatically injected into any agent's prompt. They only become
    visible to an agent after an explicit import.
    """
    if not ASSET_LIBRARY_SKILLS_DIR.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for path in sorted(ASSET_LIBRARY_SKILLS_DIR.iterdir()):
        manifest_path = path / ".manifest.json"
        if not path.is_dir() or not manifest_path.is_file():
            continue
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Ignoring malformed asset library entry {}", path.name)
            continue
        if isinstance(raw, dict):
            result.append(raw)
    return result


#: Token budgets for the three frontmatter fields the index and the client
#: catalogue render. TOKENS, not characters: a character cap costs twice as much
#: context in CJK, so 60 tokens is ~240 ASCII chars OR ~120 CJK chars — the same
#: price either way (``truncate_by_tokens``, CJK-aware). ``when_to_use`` /
#: ``when_not_to_use`` are deliberately shorter than the capability summary:
#: they are triggers, not prose. The full text always stays in SKILL.md.
_DESCRIPTION_MAX_TOKENS = 60
_WHEN_TO_USE_MAX_TOKENS = 50
_WHEN_NOT_TO_USE_MAX_TOKENS = 50

#: Omission marker style shared with the compressor's per-message clip.
_OMISSION_TEMPLATE = "...[truncated {omitted} chars]..."


def _bounded_field(value: Any, max_tokens: int) -> str:
    """One frontmatter field, token-bounded and CJK-aware, for rendering.

    Already-inside-budget text comes back unchanged (idempotent); longer text
    keeps a head and a tail around an omission marker.
    """
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    return truncate_by_tokens(
        text,
        max_tokens,
        head_ratio=0.6,
        tail_ratio=0.3,
        omission_template=_OMISSION_TEMPLATE,
    )


#: Skills no session config may drop: the multimedia handling chain. A user can
#: send an image / an audio clip / a video at any moment, and these are what turn
#: it into something the model can read (or, for ``text_to_image``, what lets it
#: answer with one) — the preset Skills tab shows them as locked rows and
#: ``agent_config_service`` refuses a payload that omits one.
REQUIRED_SKILLS: frozenset[str] = frozenset(
    {
        "image_to_text",
        "speech_to_text",
        "video_text_to_text",
        "text_to_image",
    }
)


def skill_required(name: str) -> bool:
    """Whether *name* may never be left out of a session's skill index."""
    return name in REQUIRED_SKILLS


def skills_catalog(
    caller_scope: str = "main",
    caller_role: str | None = None,
    expert_id: str | None = None,
) -> list[dict[str, Any]]:
    """The skills the Skills tab lists: ``[{name, description, builtin, required}, ...]``.

    Only what the index can actually contain: skills VISIBLE to *caller_scope*
    (and *caller_role*, when given) and currently active (an inactive uploaded
    skill is toggled in Menu → Skills, and listing it here would let a preset select
    something the index never shows). ``builtin`` is the third-party split —
    everything outside ``skills/plugins/`` — and ``required`` mirrors
    :data:`REQUIRED_SKILLS`.

    Required skills come FIRST: the UI renders this order, and the locked
    multimedia rows belong at the top where they read as the baseline.

    @param caller_scope The perspective the list is filtered for (main/subagent).
    @param caller_role Optional functional role (a ``roles: [...]`` skill hides
        from every role not listed).
    @param expert_id Optional expert context: shared builtin + that expert's
        private skills instead of the main agent's skill tree.
    @returns The catalogue, required-first, then by name.
    """
    catalog: list[dict[str, Any]] = []
    # Preserve the zero-keyword call for the main path (stub-friendly).
    scanned = scan_skills(expert_id=expert_id) if expert_id else scan_skills()
    for skill in scanned:
        if not skill.get("active", True) or not _skill_visible_to(skill, caller_scope, caller_role):
            continue
        name = str(skill.get("name", ""))
        catalog.append(
            {
                "name": name,
                "description": _bounded_field(skill.get("description"), _DESCRIPTION_MAX_TOKENS),
                "when_to_use": _bounded_field(skill.get("when_to_use"), _WHEN_TO_USE_MAX_TOKENS),
                "when_not_to_use": _bounded_field(
                    skill.get("when_not_to_use"), _WHEN_NOT_TO_USE_MAX_TOKENS
                ),
                "builtin": not _is_third_party(str(skill.get("location", ""))),
                "required": skill_required(name),
            }
        )
    catalog.sort(key=lambda entry: (not entry["required"], entry["name"]))
    return catalog


def get_skills_text(
    selected_skill_names: list[str] | None = None,
    caller_scope: str = "main",
    *,
    exact: bool = False,
    caller_role: str | None = None,
    expert_id: str | None = None,
) -> str:
    """
    Get the skills XML.
    :param selected_skill_names: list of selected skill names
    :param caller_scope: the caller's perspective ("main" or "subagent"). Skills
        scoped "main_only" are invisible to subagents; "subagent_only" skills are
        invisible to main (see the ``scope:`` frontmatter field; default "all"
        makes them visible to both).
    :param exact: when True the list is AUTHORITATIVE — an empty list selects no
        skill at all. The session's own selection (preset skills tab) is exact: it
        may legitimately hold every skill unchecked. When False (the historical
        contract) an empty/absent list means "every visible skill", which the
        delegate path relies on for its own empty fallback.
    :param caller_role: optional functional role; a skill whose ``roles: [...]``
        omits it is hidden. ``None`` (main / identity role) skips the check.
    :param expert_id: optional expert context; only builtin + that expert's
        private skills are advertised.
    :return: skills xml
    """
    skills: list[dict[str, Any]] = scan_skills(expert_id=expert_id) if expert_id else scan_skills()

    select_all = selected_skill_names is None or (len(selected_skill_names) == 0 and not exact)
    selected = None if select_all else set(selected_skill_names)
    final_skills: list[dict[str, Any]] = []
    for s in skills:
        if not _skill_visible_to(s, caller_scope, caller_role):
            continue
        if selected is None or s["name"] in selected:
            final_skills.append(s)

    # Filter out inactive skills (uploaded third-party skills default to inactive).
    final_skills = [s for s in final_skills if s.get("active", True)]

    lines = ["<available_skills>"]
    for s in final_skills:
        lines.append("  <skill>")
        lines.append(f"    <name>{_xml_text(s['name'])}</name>")
        lines.append(
            f"    <description>"
            f"{_xml_text(_bounded_field(s.get('description'), _DESCRIPTION_MAX_TOKENS))}"
            f"</description>"
        )
        # Trigger / exclusion signals: the model sees WHEN to load the skill and
        # when not to, instead of inferring it from a capability summary alone.
        # Shipped built-ins carry them too; rendered only when present.
        when_to_use = _bounded_field(s.get("when_to_use"), _WHEN_TO_USE_MAX_TOKENS)
        if when_to_use:
            lines.append(f"    <when_to_use>{_xml_text(when_to_use)}</when_to_use>")
        when_not_to_use = _bounded_field(s.get("when_not_to_use"), _WHEN_NOT_TO_USE_MAX_TOKENS)
        if when_not_to_use:
            lines.append(f"    <when_not_to_use>{_xml_text(when_not_to_use)}</when_not_to_use>")
        lines.append("  </skill>")
    lines.append("</available_skills>")
    return "\n".join(lines)
