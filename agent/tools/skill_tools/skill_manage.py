import os
import re
import yaml
import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from loguru import logger
from pydantic import BaseModel, Field
from typing import Literal, Any
from typing import override
from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from config import AUTO_SKILLS_DIR, app_relative, expert_auto_skills_dir
from config.features import TOOLS_TIMEOUTS
from agent.tools.pub_base import fuzzy_find_and_replace, format_no_match_hint, VALID_SKILL_ROLES
from pub.func import atomic_replace, has_traversal_component, validate_within_dir

# Bound to the feature registry (single source of truth); names preserved.
_MAX_NAME_LENGTH: int = TOOLS_TIMEOUTS["skill_manage_max_name_length"]
_MAX_DESCRIPTION_LENGTH: int = TOOLS_TIMEOUTS["skill_manage_max_description_length"]
_MAX_SKILL_CONTENT_CHARS = TOOLS_TIMEOUTS["skill_manage_max_skill_content_chars"]
_VALID_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
# Subdirectories allowed for write_file/remove_file (umbrella skill standard dirs)
_ALLOWED_SUBDIRS = {"references", "templates", "scripts", "assets", "examples", "resources"}
# Target max length (chars) for an umbrella SKILL.md main body. Above this the
# curator is instructed to offload bulky content into references/examples/etc.
_UMBRELLA_SKILL_CHAR_TARGET = TOOLS_TIMEOUTS["skill_manage_umbrella_skill_char_target"]
_MAX_SKILL_FILE_BYTES = TOOLS_TIMEOUTS["skill_manage_max_skill_file_bytes"]

# An expert child writes into its own auto/ tree. The id is stamped on the tool
# instance by the spawn tool policy; a ContextVar keeps the primitive helpers
# (which have a long, stable signature used by tests and the curator) unaware
# of the extra parameter while keeping concurrent calls isolated.
_expert_id_ctx: ContextVar[str | None] = ContextVar("skill_manage_expert_id", default=None)


def _auto_skills_base() -> Path:
    """Writable auto root for the current call: expert-private or global."""
    expert_id = _expert_id_ctx.get()
    return expert_auto_skills_dir(expert_id) if expert_id else AUTO_SKILLS_DIR


def split_oversized_skill(
    main_content: str,
    target: int = _UMBRELLA_SKILL_CHAR_TARGET,
    supporting_files: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Forcibly trim ``main_content`` so its markdown body stays under ``target`` chars.

    This is the hard guarantee behind the soft 15k prompt hint.  If ``main_content``
    exceeds ``target``, we deterministically split its markdown body along ``##``
    section boundaries into ``references/partNN.md`` files, replacing each moved
    section with a short ``## <title>`` stub + a relative link so nothing
    substantive is lost and the returned SKILL.md stays under budget.

    Pure function — performs no IO.  Callers are responsible for persisting the
    returned ``references/partNN.md`` entries (e.g. ``_create_skill`` / ``_edit_skill``
    write them to disk; the curator merges them with its own multi-file/written-set
    logic before persisting).

    Edge cases:
      - ``len(main_content) <= target`` → returned unchanged (with ``supporting_files``
        merged defensively as a copy).
      - Body has no ``## `` headings → returned unchanged; there is no meaningful
        split, so content is preserved as-is (intentional degradation).

    YAML frontmatter is always preserved; only the markdown body is reorganized.

    Args:
        main_content: Full SKILL.md text (frontmatter + markdown body).
        target: Max character budget for the returned main content. Defaults to the
            shared umbrella/ordinary skill budget (15_000).
        supporting_files: Optional pre-existing supporting files map (path → content).
            Merged in (never clobbering authored entries) with the split parts.

    Returns:
        ``(slim, merged_files)`` where ``merged_files`` maps subdirectory paths
        (e.g. ``references/part01.md``) to file content.
    """
    files = dict(supporting_files or {})

    if len(main_content) <= target:
        return main_content, files

    # Split frontmatter from the markdown body.
    parts = main_content.split("---", 2)
    frontmatter = ""
    body = main_content
    if len(parts) >= 3:
        frontmatter = "---" + parts[1] + "---"
        body = parts[2]
    if not re.search(r"^##\s", body, re.MULTILINE):
        # No sections to reorganize: leave as-is; we can't split meaningfully.
        return main_content, files

    # Split body at '## ' headings (keep the heading line with its content block).
    # Everything before the first '## ' (e.g. lead-in paragraphs) stays in SKILL.md.
    section_spans = list(re.finditer(r"^##\s", body, re.MULTILINE))
    lead_end = section_spans[0].start()
    preamble = body[:lead_end].strip().rstrip("\n")
    sections: list[tuple[str, str]] = []
    for i, span in enumerate(section_spans):
        start = span.start()
        end = section_spans[i + 1].start() if i + 1 < len(section_spans) else len(body)
        block = body[start:end].rstrip()
        m = re.match(r"^##\s+(.+)", block)
        title = m.group(1).strip() if m else block.strip().lstrip("#").strip() or "Section"
        sections.append((title, block))

    # Greedily pack sections into ~target-per file, emitting references/partNN.md.
    overflow_files: dict[str, str] = {}
    pending: list[str] = []
    pending_len = 0
    for _title, block in sections:
        if pending and pending_len + len(block) > target and pending_len > 0:
            file_path = f"references/part{len(overflow_files) + 1:02d}.md"
            overflow_files[file_path] = "\n\n".join(pending)
            pending = []
            pending_len = 0
        pending.append(block)
        pending_len += len(block)
    if pending:
        file_path = f"references/part{len(overflow_files) + 1:02d}.md"
        overflow_files[file_path] = "\n\n".join(pending)

    # Rebuild SKILL.md with stub headings + links, keeping it under the target.
    stub_blocks: list[str] = []
    if preamble:
        stub_blocks.append(preamble)
    for idx, (file_path, _content) in enumerate(overflow_files.items(), start=1):
        # Recover the titles packed into this file for the stub headings.
        file_sections = [
            m.group(1).strip()
            if (m := re.match(r"^##\s+(.+)", seg))
            else seg.strip().lstrip("#").strip()
            for seg in _content.split("\n\n## ")
        ]
        heading = file_sections[0] if file_sections else f"Part {idx}"
        stub_blocks.append(
            f"## {heading}\n\n"
            f"- Full details moved to [{file_path}]({file_path})\n"
            f"- **When to read**: inline overview of `{heading}` lives here; refer to the "
            f"linked file for the complete instructions before acting on this area."
        )

    slim = frontmatter + ("\n\n" if frontmatter else "") + "\n\n".join(stub_blocks)
    slim = slim.strip() + "\n"

    # Merge the forcibly-split files into supporting_files (do not clobber an
    # authored file under the identical path).
    for path, content in overflow_files.items():
        if path not in files:
            files[path] = content
    return slim, files


class SkillManageSchema(BaseModel):
    """Schema for skill_manage tool arguments."""

    action: Literal["create", "patch", "edit", "delete", "write_file", "remove_file"] = Field(
        description="The action to perform."
    )
    name: str = Field(
        description=(
            "Skill name (lowercase, hyphens/underscores, max 64 chars). "
            "Must match an existing skill for patch/edit/delete/write_file/remove_file."
        )
    )
    content: str | None = Field(
        default=None,
        description=(
            "Full SKILL.md content (YAML frontmatter + markdown body). "
            "Required for 'create' and 'edit'. For 'edit', read the skill "
            "first with skill_view() and provide the complete updated text."
        ),
    )
    old_string: str | None = Field(
        default=None,
        description=(
            "Text to find in the file (required for 'patch'). Must be unique "
            "unless replace_all=true. Include enough surrounding context to "
            "ensure uniqueness."
        ),
    )
    new_string: str | None = Field(
        default=None,
        description=(
            "Replacement text (required for 'patch'). Can be empty string "
            "to delete the matched text."
        ),
    )
    replace_all: bool | None = Field(
        default=None,
        description="For 'patch': replace all occurrences instead of requiring a unique match (default: false).",
    )
    category: str | None = Field(
        default=None,
        description=(
            "Optional category/domain for organizing the skill (e.g., 'devops', "
            "'data-science', 'mlops'). Creates a subdirectory grouping. "
            "Only used with 'create'."
        ),
    )
    file_path: str | None = Field(
        default=None,
        description=(
            "Path to a supporting file within the skill directory. "
            "For 'write_file'/'remove_file': required, must be under references/, "
            "templates/, scripts/, or assets/. "
            "For 'patch': optional, defaults to SKILL.md if omitted."
        ),
    )
    file_content: str | None = Field(
        default=None, description="Content for the file. Required for 'write_file'."
    )
    absorbed_into: str | None = Field(
        default=None,
        description=(
            "For 'delete' only — declares intent so the curator can "
            "tell consolidation from pruning without guessing. "
            "Pass the umbrella skill name when this skill's content "
            "was merged into another (the target must already exist). "
            "Pass an empty string when the skill is truly stale and "
            "being pruned with no forwarding target. Omitting the arg "
            "on delete is supported for backward compatibility, but the "
            "cron reference maintenance then treats the delete as a "
            "prune and drops the skill from every job that bound it."
        ),
    )


def _write_file(name: str, file_path: str, file_content: str) -> dict[str, Any]:
    """Add or overwrite a supporting file within any skill directory."""
    err = _validate_file_path(file_path)
    if err:
        return {"success": False, "error": err}

    if not file_content and file_content != "":
        return {"success": False, "error": "file_content is required."}

    content_bytes = len(file_content.encode("utf-8"))
    if content_bytes > _MAX_SKILL_FILE_BYTES:
        return {
            "success": False,
            "error": (
                f"File content is {content_bytes:,} bytes "
                f"(limit: {_MAX_SKILL_FILE_BYTES:,} bytes / 1 MiB). "
                f"Consider splitting into smaller files."
            ),
        }
    err = _validate_content_size(file_content, label=file_path)
    if err:
        return {"success": False, "error": err}

    skill_dir = _find_skill(name)
    if not skill_dir:
        outside_err = _check_skill_outside_auto(name)
        if outside_err:
            return {"success": False, "error": outside_err}
        return {
            "success": False,
            "error": f"Skill '{name}' not found. Create it first with action='create'.",
        }

    target, err = _resolve_skill_target(skill_dir, file_path)
    if err or target is None:
        return {"success": False, "error": err}
    target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(target, file_content)

    return {
        "success": True,
        "message": f"File '{file_path}' written to skill '{name}'.",
        "path": str(target),
    }


def _remove_file(name: str, file_path: str) -> dict[str, Any]:
    """Remove a supporting file from any skill directory."""
    err = _validate_file_path(file_path)
    if err:
        return {"success": False, "error": err}

    skill_dir = _find_skill(name)
    if not skill_dir:
        outside_err = _check_skill_outside_auto(name)
        if outside_err:
            return {"success": False, "error": outside_err}
        return {"success": False, "error": f"Skill '{name}' not found."}

    target, err = _resolve_skill_target(skill_dir, file_path)
    if err or target is None:
        return {"success": False, "error": err}
    if not target.exists():
        # List what's actually there for the model to see
        available = []
        for subdir in _ALLOWED_SUBDIRS:
            d = skill_dir / subdir
            if d.exists():
                for f in d.rglob("*"):
                    if f.is_file():
                        available.append(str(f.relative_to(skill_dir)))
        return {
            "success": False,
            "error": f"File '{file_path}' not found in skill '{name}'.",
            "available_files": available if available else None,
        }

    target.unlink()

    # Clean up empty subdirectories
    parent = target.parent
    if parent != skill_dir and parent.exists() and not any(parent.iterdir()):
        parent.rmdir()

    return {
        "success": True,
        "message": f"File '{file_path}' removed from skill '{name}'.",
    }


def _force_remove_tree(path: Path) -> None:
    """Remove a directory tree, with Windows-reserved filename fallback.

    ``shutil.rmtree`` fails on Windows for directory entries whose names
    are pure-dot segments longer than 1 (e.g. ``....``), because Windows
    resolves those as aliases for the parent directory.  When the normal
    Python path fails, fall back to ``cmd /c rd /s /q``.
    """
    try:
        shutil.rmtree(path)
    except OSError:
        if os.name != "nt":
            raise
        # Windows-only fallback: cmd /c rd /s /q handles reserved names
        logger.warning("shutil.rmtree failed for '{}'; falling back to cmd rd", path)
        result = subprocess.run(
            ["cmd", "/c", "rd", "/s", "/q", str(path)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise OSError(
                f"Failed to remove '{path}' even with cmd fallback: "
                f"{result.stderr.strip() or result.stdout.strip()}"
            ) from None


def _find_skill(name: str) -> Path | None:
    for skill_md in _auto_skills_base().glob("**/SKILL.md"):
        if skill_md.parent.name == name:
            return skill_md.parent
    return None


def _check_skill_outside_auto(name: str) -> str | None:
    """Check if a skill with the given name exists outside the auto directory.

    Returns an error message if found outside auto/, or None if not found anywhere.
    """
    from config import SKILLS_DIR

    for sub_dir_name in ["builtin", "plugins"]:
        search_dir = SKILLS_DIR / sub_dir_name
        if search_dir and search_dir.exists():
            for skill_md in search_dir.glob("**/SKILL.md"):
                if skill_md.parent.name == name:
                    return (
                        f"Skill '{name}' exists under '{sub_dir_name}/' but "
                        f"skill_manage can only operate on skills under '{_auto_skills_base().name}/'. "
                        f"Use skill_manage to manage auto/ skills only."
                    )
    return None


def _resolve_skill_dir(name: str, category: str | None = None) -> Path:
    """Build the directory path for a new skill, optionally under a category."""
    base = _auto_skills_base()
    if category:
        return base / category / name
    return base / name


def _atomic_write_text(file_path: Path, content: str, encoding: str = "utf-8") -> None:
    """
    Atomically write text content to a file.

    Uses a temporary file in the same directory and os.replace() to ensure
    the target file is never left in a partially-written state if the process
    crashes or is interrupted.

    Args:
        file_path: Target file path
        content: Content to write
        encoding: Text encoding (default: utf-8)
    """
    file_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=str(file_path.parent),
        prefix=f".{file_path.name}.tmp.",
        suffix="",
    )
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(content)
        atomic_replace(temp_path, file_path)
    except Exception:
        # Clean up temp file on error
        try:
            os.unlink(temp_path)
        except OSError:
            logger.exception(
                "Failed to remove temporary file %s during atomic write", temp_path, exc_info=True
            )
        raise


def _write_split_files(skill_dir: Path, split_files: dict[str, str]) -> None:
    """Persist force-split ``references/partNN.md`` files inside ``skill_dir``.

    Each entry from ``split_oversized_skill`` (path relative to the skill dir,
    e.g. ``references/part01.md``) is validated and written atomically.  Empty
    maps (nothing was split) are a safe no-op.

    Args:
        skill_dir: Directory of the target skill.
        split_files: Map of relative subdir path → file content.
    """
    for rel_path, content in split_files.items():
        rel_str = rel_path.replace("\\", "/")
        err = _validate_file_path(rel_str)
        if err:
            logger.warning(
                "Skip invalid split file '{}' in skill '{}': {}", rel_str, skill_dir.name, err
            )
            continue
        _atomic_write_text(skill_dir / Path(*rel_path.split("/")), content)


def _resolve_skill_target(skill_dir: Path, file_path: str) -> tuple[Path | None, str | None]:
    """Resolve a supporting-file path and ensure it stays within the skill directory."""
    target = skill_dir / file_path
    error = validate_within_dir(target, skill_dir)
    if error:
        return None, error
    return target, None


def _containing_skills_root(skill_path: Path) -> Path:
    """Return the skills root directory (local or external_dirs entry) that
    contains ``skill_path``.  Falls back to the local ``SKILLS_DIR`` if no
    match is found (defensive — callers should have located the skill via
    ``_find_skill`` first).
    """

    try:
        resolved = skill_path.resolve()
    except OSError:
        resolved = skill_path

    from agent.tools.pub_base import get_all_auto_skills_dirs

    try:
        resolved = skill_path.resolve()
    except OSError:
        resolved = skill_path

    roots = [*get_all_auto_skills_dirs(), _auto_skills_base()]
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return root
        except (ValueError, OSError):
            continue
    return _auto_skills_base()


# =============================================================================
# Validation helpers
# =============================================================================


def _validate_name(name: str) -> str | None:
    """Validate a skill name. Returns error message or None if valid."""
    if not name:
        return "Skill name is required."
    if len(name) > _MAX_NAME_LENGTH:
        return f"Skill name exceeds {_MAX_NAME_LENGTH} characters."
    if not _VALID_NAME_RE.match(name):
        return (
            f"Invalid skill name '{name}'. Use lowercase letters, numbers, "
            f"hyphens, dots, and underscores. Must start with a letter or digit."
        )
    return None


def _validate_category(category: str | None) -> str | None:
    """Validate an optional category name used as a single directory segment."""
    if category is None:
        return None
    if not isinstance(category, str):
        return "Category must be a string."

    category = category.strip()
    if not category:
        return None
    if "/" in category or "\\" in category:
        return (
            f"Invalid category '{category}'. Use lowercase letters, numbers, "
            "hyphens, dots, and underscores. Categories must be a single directory name."
        )
    if len(category) > _MAX_NAME_LENGTH:
        return f"Category exceeds {_MAX_NAME_LENGTH} characters."
    if not _VALID_NAME_RE.match(category):
        return (
            f"Invalid category '{category}'. Use lowercase letters, numbers, "
            "hyphens, dots, and underscores. Categories must be a single directory name."
        )
    return None


def _validate_frontmatter(content: str) -> str | None:
    """
    Validate that SKILL.md content has proper frontmatter with required fields.
    Returns error message or None if valid.
    """
    if not content.strip():
        return "Content cannot be empty."

    if not content.startswith("---"):
        return "SKILL.md must start with YAML frontmatter (---). See existing skills for format."

    end_match = re.search(r"\n---\s*\n", content[3:])
    if not end_match:
        return "SKILL.md frontmatter is not closed. Ensure you have a closing '---' line."

    yaml_content = content[3 : end_match.start() + 3]

    try:
        parsed = yaml.safe_load(yaml_content)
    except yaml.YAMLError as e:
        return f"YAML frontmatter parse error: {e}"

    if not isinstance(parsed, dict):
        return "Frontmatter must be a YAML mapping (key: value pairs)."

    if "name" not in parsed:
        return "Frontmatter must include 'name' field."
    if "description" not in parsed:
        return "Frontmatter must include 'description' field."
    if len(str(parsed["description"])) > _MAX_DESCRIPTION_LENGTH:
        return f"Description exceeds {_MAX_DESCRIPTION_LENGTH} characters."
    if "scope" in parsed:
        # Visibility scope: controls whether main agent and/or subagents see
        # this skill (see agent/tools/pub_base/skill_utils.skill_visible_to).
        # Absent scope defaults to "all"; other fields pass through unvalidated.
        scope_value = parsed["scope"]
        scope = str(scope_value).strip().lower() if scope_value is not None else ""
        if scope not in ("all", "main_only", "subagent_only"):
            return f"Invalid scope '{scope_value}'. Must be one of: all, main_only, subagent_only."
    if "roles" in parsed:
        # Orthogonal to scope: restricts the skill to specific subagent
        # functional roles. Absent = every role (the backward-compatible
        # default); a present value must be a list of valid role names.
        roles_value = parsed["roles"]
        if not isinstance(roles_value, list):
            return "Invalid roles: must be a list of role names (e.g. roles: [executor])."
        for item in roles_value:
            role = str(item).strip().lower()
            if role not in VALID_SKILL_ROLES:
                return (
                    f"Invalid role '{item}'. Must be one of: "
                    f"{', '.join(sorted(VALID_SKILL_ROLES))}."
                )

    body = content[end_match.end() + 3 :].strip()
    if not body:
        return "SKILL.md must have content after the frontmatter (instructions, procedures, etc.)."

    return None


def _validate_content_size(content: str, label: str = "SKILL.md") -> str | None:
    """Check that content doesn't exceed the character limit for agent writes.

    Returns an error message or None if within bounds.
    """
    if len(content) > _MAX_SKILL_CONTENT_CHARS:
        return (
            f"{label} content is {len(content):,} characters "
            f"(limit: {_MAX_SKILL_CONTENT_CHARS:,}). "
            f"Consider splitting into a smaller SKILL.md with supporting files "
            f"in references/ or templates/."
        )
    return None


def _validate_file_path(file_path: str) -> str | None:
    """
    Validate a file path for write_file/remove_file.
    Must be under an allowed subdirectory and not escape the skill dir.
    """

    if not file_path:
        return "file_path is required."

    normalized = Path(file_path)
    parts = normalized.parts

    # Prevent path traversal (checked before any allow-listing so the SKILL.md
    # exception below can never be reached by a traversal-laden path).

    if has_traversal_component(file_path):
        return "Path traversal (e.g. '..' or '...') is not allowed."

    # SKILL.md is the canonical skill file and lives at the skill root, not
    # under an allowed subdirectory. Accept its two natural spellings —
    # 'SKILL.md' and '<skill-name>/SKILL.md' — so callers can target the main
    # file. The traversal guard above still applies, so this can't escape.
    if normalized.parts and normalized.name == "SKILL.md":
        if len(normalized.parts) == 1 or len(normalized.parts) == 2:
            return None

    # Must be under an allowed subdirectory
    if len(parts) == 0 or parts[0] not in _ALLOWED_SUBDIRS:
        allowed = ", ".join(sorted(_ALLOWED_SUBDIRS))
        return f"File must be under one of: {allowed}. Got: '{file_path}'"

    # Must have a filename (not just a directory)
    if len(parts) < 2:
        return f"Provide a file path, not just a directory. Example: '{parts[0]}/myfile.md'"

    return None


# =============================================================================
# Core actions
# =============================================================================


def _create_skill(name: str, content: str, category: str | None = None) -> dict[str, Any]:
    """Create a new user skill with SKILL.md content."""
    err = _validate_name(name)
    if err:
        return {"success": False, "error": err}

    err = _validate_category(category)
    if err:
        return {"success": False, "error": err}

    err = _validate_frontmatter(content)
    if err:
        return {"success": False, "error": err}

    err = _validate_content_size(content)
    if err:
        return {"success": False, "error": err}

    # Check for name collisions across all directories
    existing = _find_skill(name)
    if existing:
        return {
            "success": False,
            "error": f"A skill named '{name}' already exists at {existing.as_posix()}.",
        }

    skill_dir = _resolve_skill_dir(name, category)
    skill_dir.mkdir(parents=True, exist_ok=True)

    # Enforce the shared char budget: if content overshoots target, split the
    # markdown body along ## sections into references/partNN.md (no content loss),
    # then persist those split parts alongside the slimmed SKILL.md.
    slim, split_files = split_oversized_skill(content)
    _write_split_files(skill_dir, split_files)

    skill_md = skill_dir / "SKILL.md"
    _atomic_write_text(skill_md, slim)

    result = {
        "success": True,
        "message": f"Skill '{name}' created.",
        "path": str(skill_dir.relative_to(_auto_skills_base())),
        "skill_md": str(skill_md),
    }
    if category:
        result["category"] = category
    result["hint"] = (
        "To add reference files, templates, or scripts, use "
        f"skill_manage(action='write_file', name='{name}', file_path='references/example.md', file_content='...')"
    )
    return result


def _edit_skill(name: str, content: str) -> dict[str, Any]:
    """Replace the SKILL.md of any existing skill (full rewrite)."""
    err = _validate_name(name)
    if err:
        return {"success": False, "error": err}

    err = _validate_frontmatter(content)
    if err:
        return {"success": False, "error": err}

    err = _validate_content_size(content)
    if err:
        return {"success": False, "error": err}

    skill_dir: Path | None = _find_skill(name)
    if not skill_dir:
        outside_err = _check_skill_outside_auto(name)
        if outside_err:
            return {"success": False, "error": outside_err}
        return {
            "success": False,
            "error": f"Skill '{name}' not found in folder '{_auto_skills_base().as_posix()}'",
        }

    # Enforce the shared char budget: if content overshoots target, split the
    # markdown body along ## sections into references/partNN.md (no content loss),
    # then persist those split parts alongside the slimmed SKILL.md.
    slim, split_files = split_oversized_skill(content)
    _write_split_files(skill_dir, split_files)

    skill_md = skill_dir / "SKILL.md"
    _atomic_write_text(skill_md, slim)

    return {
        "success": True,
        "message": f"Skill '{name}' updated (full rewrite).",
        "path": skill_dir.as_posix(),
    }


def _patch_skill(
    name: str,
    old_string: str,
    new_string: str | None,
    file_path: str | None = None,
    replace_all: bool = False,
) -> dict[str, Any]:
    """Targeted find-and-replace within a skill file.

    Defaults to SKILL.md. Use file_path to patch a supporting file instead.
    Requires a unique match unless replace_all is True.
    """
    if not old_string:
        return {"success": False, "error": "old_string is required for 'patch'."}
    if new_string is None:
        return {
            "success": False,
            "error": "new_string is required for 'patch'. Use an empty string to delete matched text.",
        }

    skill_dir = _find_skill(name)
    if not skill_dir:
        outside_err = _check_skill_outside_auto(name)
        if outside_err:
            return {"success": False, "error": outside_err}
        return {
            "success": False,
            "error": f"Skill '{name}' not found in folder '{_auto_skills_base().as_posix()}'",
        }

    if file_path:
        # Patching a supporting file
        err = _validate_file_path(file_path)
        if err:
            return {"success": False, "error": err}
        target, err = _resolve_skill_target(skill_dir, file_path)
        if err or target is None:
            return {"success": False, "error": err}
    else:
        # Patching SKILL.md
        target = skill_dir / "SKILL.md"

    if not target.exists():
        return {"success": False, "error": f"File not found: {target.relative_to(skill_dir)}"}

    content = target.read_text(encoding="utf-8")

    # Use the same fuzzy matching engine as the file patch tool.
    # This handles whitespace normalization, indentation differences,
    # escape sequences, and block-anchor matching — saving the agent
    # from exact-match failures on minor formatting mismatches.

    new_content, match_count, _strategy, match_error = fuzzy_find_and_replace(
        content, old_string, new_string, replace_all
    )
    if match_error:
        # Show a short preview of the file so the model can self-correct
        preview = content[:500] + ("..." if len(content) > 500 else "")
        err_msg = match_error
        try:
            err_msg += format_no_match_hint(match_error, match_count, old_string, content)
        except Exception as e:
            logger.debug("format_no_match_hint failed for {}: {}", target, e)
        return {
            "success": False,
            "error": err_msg,
            "file_preview": preview,
        }

    # Check size limit on the result
    target_label = "SKILL.md" if not file_path else file_path
    err = _validate_content_size(new_content, label=target_label)
    if err:
        return {"success": False, "error": err}

    # If patching SKILL.md, validate frontmatter is still intact
    if not file_path:
        err = _validate_frontmatter(new_content)
        if err:
            return {
                "success": False,
                "error": f"Patch would break SKILL.md structure: {err}",
            }

    _atomic_write_text(target, new_content)

    return {
        "success": True,
        "message": f"Patched {'SKILL.md' if not file_path else file_path} in skill '{name}' ({match_count} replacement{'s' if match_count > 1 else ''}).",
    }


def _delete_skill(name: str, absorbed_into: str | None = None) -> dict[str, Any]:
    """Delete a skill.

    ``absorbed_into`` declares intent:
      - ``None`` / missing  → caller didn't declare (legacy / non-curator path);
        accepted for backward compat but logs a warning because the curator
        classification pipeline can't tell consolidation from pruning without it.
      - ``""`` (empty)      → explicit "truly pruned, no forwarding target".
      - ``"<skill-name>"``  → content was absorbed into that umbrella; the
        target must exist on disk. Validated here so the model can't claim an
        umbrella that doesn't exist.
    """
    err = _validate_name(name)
    if err:
        return {"success": False, "error": err}

    skill_dir = _find_skill(name)
    if not skill_dir:
        outside_err = _check_skill_outside_auto(name)
        if outside_err:
            return {"success": False, "error": outside_err}
        return {"success": False, "error": f"Skill '{name}' not found."}

    # Validate absorbed_into target when declared non-empty
    if absorbed_into is not None and isinstance(absorbed_into, str) and absorbed_into.strip():
        target_name = absorbed_into.strip()
        if target_name == name:
            return {
                "success": False,
                "error": f"absorbed_into='{target_name}' cannot equal the skill being deleted.",
            }
        target = _find_skill(target_name)
        if not target:
            return {
                "success": False,
                "error": (
                    f"absorbed_into='{target_name}' does not exist. "
                    f"Create or patch the umbrella skill first, then retry the delete."
                ),
            }

    skills_root = _containing_skills_root(skill_dir)
    _force_remove_tree(skill_dir)

    # Clean up empty category directories (don't remove the skills root itself)
    parent = skill_dir.parent
    if parent != skills_root and parent.exists() and not any(parent.iterdir()):
        parent.rmdir()

    # Cron jobs binding this skill must not keep loading a dead name: follow the
    # declared forwarding target, or drop the reference when truly pruned.
    # Best-effort — a store rewrite failure must never fail the delete itself.
    try:
        from skills.builtin.core.cron.scripts.skill_refs import rewrite_skill_refs

        forwarding = (
            absorbed_into.strip()
            if isinstance(absorbed_into, str) and absorbed_into.strip()
            else ""
        )
        if forwarding:
            rewrite_skill_refs(consolidated={name: forwarding}, pruned=set())
        else:
            rewrite_skill_refs(consolidated={}, pruned={name})
    except Exception as e:  # noqa: BLE001 - reference maintenance is best-effort
        logger.warning("Skill delete: failed to rewrite cron skill references: {}", e)

    message = f"Skill '{name}' deleted."
    if absorbed_into is not None and isinstance(absorbed_into, str) and absorbed_into.strip():
        message += f" Content absorbed into '{absorbed_into.strip()}'."

    return {
        "success": True,
        "message": message,
    }


# ---------------------------------------------------------------------------
# Action dispatch registry
# ---------------------------------------------------------------------------
# Each handler returns either a raw error string (validation failure, returned
# verbatim to the caller) or the primitive's result dict. Adding an action only
# requires a handler here plus the schema Literal.
_SkillActionResult = str | dict[str, Any]


def _action_create(
    *,
    name: str,
    content: str | None,
    category: str | None = None,
    **_rest: Any,
) -> _SkillActionResult:
    if not content:
        return (
            "content is required for 'create'. Provide the full SKILL.md text (frontmatter + body)."
        )
    return _create_skill(name, content, category)


def _action_edit(
    *,
    name: str,
    content: str | None,
    **_rest: Any,
) -> _SkillActionResult:
    if not content:
        return "content is required for 'edit'. Provide the full updated SKILL.md text."
    return _edit_skill(name, content)


def _action_patch(
    *,
    name: str,
    old_string: str | None,
    new_string: str | None,
    file_path: str | None,
    replace_all: bool | None,
    **_rest: Any,
) -> _SkillActionResult:
    if not old_string:
        return "old_string is required for 'patch'. Provide the text to find."
    if new_string is None:
        return "new_string is required for 'patch'. Use empty string to delete matched text."
    return _patch_skill(name, old_string, new_string, file_path, bool(replace_all))


def _action_delete(
    *,
    name: str,
    absorbed_into: str | None,
    **_rest: Any,
) -> _SkillActionResult:
    return _delete_skill(name, absorbed_into=absorbed_into)


def _action_write_file(
    *,
    name: str,
    file_path: str | None,
    file_content: str | None,
    **_rest: Any,
) -> _SkillActionResult:
    if not file_path:
        return "file_path is required for 'write_file'. Example: 'references/api-guide.md'"
    if file_content is None:
        return "file_content is required for 'write_file'."
    return _write_file(name, file_path, file_content)


def _action_remove_file(
    *,
    name: str,
    file_path: str | None,
    **_rest: Any,
) -> _SkillActionResult:
    if not file_path:
        return "file_path is required for 'remove_file'."
    return _remove_file(name, file_path)


_SKILL_ACTION_HANDLERS: dict[str, Callable[..., _SkillActionResult]] = {
    "create": _action_create,
    "edit": _action_edit,
    "patch": _action_patch,
    "delete": _action_delete,
    "write_file": _action_write_file,
    "remove_file": _action_remove_file,
}


class SkillManage(BaseTool):
    name: str = "skill_manage"
    description: str = (
        "Manage skills (create, update, delete). Skills are your procedural "
        "memory — reusable approaches for recurring task types. "
        f"New skills go to {app_relative(AUTO_SKILLS_DIR)}/<skill-name>/; "
        f"if you pass `category` (e.g. 'devops'), the path becomes {app_relative(AUTO_SKILLS_DIR)}/<category>/<skill-name>/.\n\n"
        "IMPORTANT: This tool can ONLY operate on skills under the "
        f"'{AUTO_SKILLS_DIR.name}/' directory. Skills in 'builtin/' or 'plugins/' "
        "are read-only and cannot be modified or deleted through this tool.\n\n"
        "Actions: create (full SKILL.md + optional category), "
        "patch (old_string/new_string — preferred for fixes), "
        "edit (full SKILL.md rewrite — major overhauls only), "
        "delete, write_file, remove_file.\n\n"
        "On delete, pass `absorbed_into=<umbrella>` when you're merging this "
        "skill's content into another one, or `absorbed_into=\"\"` when you're "
        "pruning it with no forwarding target. This lets the curator tell "
        "consolidation from pruning without guessing, so downstream consumers "
        "(cron jobs that reference the old skill name, etc.) get updated "
        "correctly. The target you name in `absorbed_into` must already "
        "exist — create/patch the umbrella first, then delete.\n\n"
        "Create when: complex task succeeded (5+ calls), errors overcome, "
        "user-corrected approach worked, non-trivial workflow discovered, "
        "or user asks you to remember a procedure.\n"
        "Update when: instructions stale/wrong, OS-specific failures, "
        "missing steps or pitfalls found during use. "
        "If you used a skill and hit issues not covered by it, patch it immediately.\n\n"
        "After difficult/iterative tasks, offer to save as a skill. "
        "Skip for simple one-offs. Confirm with user before creating/deleting.\n\n"
        "Good skills: trigger conditions, numbered steps with exact commands, "
        "pitfalls section, verification steps. Use skill_view() to see format examples.\n\n"
        "Pinned skills are protected from deletion only — skill_manage(action='delete') "
        "will refuse for pinned skills. "
        "Patches and edits go through on pinned skills so you can still improve them as "
        "pitfalls come up; pin only guards against irrecoverable loss."
    )
    args_schema: ArgsSchema | None = SkillManageSchema
    metadata: dict[str, Any] | None = {
        "concurrent_safe": False,
        "compactable": False,
        "prune_summary": "skill manage",
        "idempotent": False,
    }

    @override
    def _run(
        self,
        action: str,
        name: str,
        content: str | None,
        old_string: str | None,
        new_string: str | None,
        replace_all: bool | None,
        category: str | None,
        file_path: str | None,
        file_content: str | None,
        absorbed_into: str | None,
        **kwargs: Any,
    ) -> Any:
        tool_metadata = getattr(self, "metadata", None)
        expert_id = tool_metadata.get("expert_id") if isinstance(tool_metadata, dict) else None
        token = _expert_id_ctx.set(expert_id)
        try:
            handler = _SKILL_ACTION_HANDLERS.get(action)
            result: _SkillActionResult
            if handler is None:
                result = {
                    "success": False,
                    "error": f"Unknown action '{action}'. Use: create, edit, patch, delete, write_file, remove_file",
                }
            else:
                result = handler(
                    name=name,
                    content=content,
                    old_string=old_string,
                    new_string=new_string,
                    replace_all=replace_all,
                    category=category,
                    file_path=file_path,
                    file_content=file_content,
                    absorbed_into=absorbed_into,
                )
        finally:
            _expert_id_ctx.reset(token)

        if isinstance(result, str):
            return result

        # Expert skills are scanned live (per-expert roots): neither the global
        # snapshot nor the global curator ledger may be polluted by a child's
        # private writes.
        if result.get("success") and not expert_id:
            try:
                from skills import build_skills_snapshot

                build_skills_snapshot()
            except Exception as e:
                logger.debug("build_skills_snapshot failed after skill_manage({}): {}", action, e)
            # Curator telemetry: bump patch_count on edit/patch/write_file (the actions
            # that mutate an existing skill's guidance), drop the record on delete.
            # Only mark a skill as agent-created when the background self-improvement
            # review fork creates it — foreground `skill_manage(create)` calls are
            # user-directed, and those skills belong to the user (the curator must
            # not touch them). Best-effort; telemetry failures never break the tool.
            try:
                from agent.tools.pub_base import (
                    bump_patch,
                    forget,
                    mark_agent_created,
                    is_background_review,
                )

                if action == "create":
                    if is_background_review():
                        mark_agent_created(name)
                elif action in {"patch", "edit", "write_file", "remove_file"}:
                    bump_patch(name)
                elif action == "delete":
                    # A recoverable curator archive (routed through archive_skill)
                    # keeps its usage record as STATE_ARCHIVED so curator
                    # status/restore still see it. Only a hard delete forgets.
                    if not result.get("_archived"):
                        forget(name)
            except Exception as e:
                logger.debug("Skill usage telemetry failed for {} ({}): {}", name, action, e)

        return json.dumps(result, ensure_ascii=False)

    @override
    async def _arun(
        self,
        action: str,
        name: str,
        content: str | None,
        old_string: str | None,
        new_string: str | None,
        replace_all: bool | None,
        category: str | None,
        file_path: str | None,
        file_content: str | None,
        absorbed_into: str | None,
        **kwargs: Any,
    ) -> Any:
        return self._run(
            action,
            name,
            content,
            old_string,
            new_string,
            replace_all,
            category,
            file_path,
            file_content,
            absorbed_into,
        )


def build_skill_manage_tool() -> SkillManage:
    tool: SkillManage = SkillManage()
    tool.handle_tool_error = True
    # Tool-metadata visibility tag (shared contract): skill_manage is a
    # main-only tool — the spawn tool policy reads metadata["scope"] to keep
    # it away from subagents. Merged with the class-level defaults.
    tool.metadata = {**(tool.metadata or {}), "scope": "main_only"}
    return tool
