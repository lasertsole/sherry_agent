"""Central skill repository used by the asset library.

Skills are stored by name under ``APP_HOME/asset_library_skills/<name>/``.
Every entry carries a ``.manifest.json`` with a semantic version and its
provenance; adding the same name again bumps PATCH and appends history.
Imports always produce a COPY in the target agent's auto/plugins tree — no
implicit sync is performed.
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from config import (
    ASSET_LIBRARY_SKILLS_DIR,
    AUTO_SKILLS_DIR,
    PLUGIN_SKILLS_DIR,
    asset_library_skill_dir,
    expert_auto_skills_dir,
    expert_plugin_skills_dir,
    validate_expert_id,
)

__all__ = [
    "AssetLibraryError",
    "SkillConflict",
    "add_skill",
    "copy_between_agents",
    "delete_skill",
    "get_skill",
    "import_skills",
    "list_skills",
    "set_version",
]

_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_MANIFEST = ".manifest.json"


class AssetLibraryError(ValueError):
    """A repository operation received an invalid request."""


class SkillConflictError(AssetLibraryError):
    """A skill with the same name already exists (caller may confirm overwrite)."""


# Backward-compatible name used by the HTTP layer and existing tests.
SkillConflict = SkillConflictError


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _skill_name(name: object) -> str:
    return validate_expert_id(str(name or ""))


def _read_manifest(path: Path) -> dict[str, Any] | None:
    manifest_path = path / _MANIFEST
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def _write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / _MANIFEST).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _bump_patch(version: str) -> str:
    parts = version.split(".")
    try:
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    except (IndexError, ValueError) as exc:
        raise AssetLibraryError(f"invalid stored version {version!r}") from exc


def list_skills() -> list[dict[str, Any]]:
    """Every repository skill with its version and provenance."""
    if not ASSET_LIBRARY_SKILLS_DIR.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for path in sorted(ASSET_LIBRARY_SKILLS_DIR.iterdir()):
        if not path.is_dir():
            continue
        manifest = _read_manifest(path)
        if manifest is None:
            logger.warning("asset library: skipping malformed entry {}", path.name)
            continue
        result.append(manifest)
    return result


def get_skill(name: str) -> dict[str, Any] | None:
    """One skill's manifest plus its file list and SKILL.md content."""
    clean = _skill_name(name)
    path = asset_library_skill_dir(clean)
    manifest = _read_manifest(path)
    if manifest is None:
        return None
    files: list[dict[str, str]] = []
    for file_path in sorted(path.rglob("*")):
        if not file_path.is_file() or file_path.name == _MANIFEST:
            continue
        files.append(
            {
                "path": file_path.relative_to(path).as_posix(),
                "name": file_path.name,
            }
        )
    skill_md = path / "SKILL.md"
    return {
        **manifest,
        "files": files,
        "skill_md": skill_md.read_text(encoding="utf-8") if skill_md.is_file() else "",
    }


def add_skill(
    name: str,
    source_dir: Path,
    *,
    source_type: str,
    source_expert_id: str | None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Copy a skill directory into the repository; bump version on update."""
    clean = _skill_name(name)
    if source_type not in ("auto", "third_party"):
        raise AssetLibraryError("source_type must be 'auto' or 'third_party'")
    if not source_dir.is_dir() or not (source_dir / "SKILL.md").is_file():
        raise AssetLibraryError(f"skill '{clean}' was not found in the source agent")
    target = asset_library_skill_dir(clean)
    existing = _read_manifest(target)
    if existing and not overwrite:
        raise SkillConflict(f"skill '{clean}' already exists in the asset library")
    now = _now()
    if existing:
        version = _bump_patch(str(existing.get("version", "1.0.0")))
        history = list(existing.get("version_history") or [])
        history.append(
            {
                "version": version,
                "at": now,
                "action": "updated",
                "source": source_expert_id or "main",
            }
        )
        manifest = {
            **existing,
            "version": version,
            "version_history": history,
            "source_type": source_type,
            "source_expert_id": source_expert_id or "main",
            "updated_at": now,
        }
    else:
        manifest = {
            "name": clean,
            "version": "1.0.0",
            "version_history": [
                {
                    "version": "1.0.0",
                    "at": now,
                    "action": "created",
                    "source": source_expert_id or "main",
                }
            ],
            "source_type": source_type,
            "source_expert_id": source_expert_id or "main",
            "created_at": now,
            "updated_at": now,
        }
    shutil.copytree(source_dir, target, dirs_exist_ok=True)
    _write_manifest(target, manifest)
    return manifest


def set_version(name: str, version: str) -> dict[str, Any]:
    """Manually set a semantic version and record it in history."""
    clean = _skill_name(name)
    version = str(version or "").strip()
    if not _VERSION_RE.match(version):
        raise AssetLibraryError("version must use MAJOR.MINOR.PATCH")
    target = asset_library_skill_dir(clean)
    manifest = _read_manifest(target)
    if manifest is None:
        raise AssetLibraryError(f"skill '{clean}' is not in the asset library")
    history = list(manifest.get("version_history") or [])
    history.append(
        {
            "version": version,
            "at": _now(),
            "action": "manual",
            "source": manifest.get("source_expert_id") or "main",
        }
    )
    manifest["version"] = version
    manifest["version_history"] = history
    manifest["updated_at"] = _now()
    _write_manifest(target, manifest)
    return manifest


def delete_skill(name: str) -> bool:
    """Remove a repository skill; False means it was not present."""
    target = asset_library_skill_dir(_skill_name(name))
    if not target.is_dir():
        return False
    shutil.rmtree(target)
    return True


def import_skills(
    names: list[str], target_dir: Path, *, overwrite: bool = False
) -> list[dict[str, Any]]:
    """Copy repository skills into a target agent directory (snapshots)."""
    imported: list[dict[str, Any]] = []
    for raw in names:
        clean = _skill_name(raw)
        source = asset_library_skill_dir(clean)
        manifest = _read_manifest(source)
        if manifest is None:
            raise AssetLibraryError(f"skill '{clean}' is not in the asset library")
        target = target_dir / clean
        if target.exists() and not overwrite:
            raise SkillConflict(f"skill '{clean}' already exists in the target agent")
        shutil.copytree(source, target, dirs_exist_ok=True)
        imported.append(manifest)
    return imported


def _agent_skill_dir(expert_id: str | None, category: str) -> Path:
    """Resolve main-agent or expert auto/plugins root for a category label."""
    normalized = str(category or "auto").strip()
    if normalized == "third_party":
        normalized = "plugins"
    if normalized not in ("auto", "plugins"):
        raise AssetLibraryError("category must be 'auto' or 'third_party'")
    if normalized == "auto":
        return expert_auto_skills_dir(expert_id) if expert_id else AUTO_SKILLS_DIR
    return expert_plugin_skills_dir(expert_id) if expert_id else PLUGIN_SKILLS_DIR


def copy_between_agents(
    name: str,
    *,
    target_expert_id: str | None = None,
    target_category: str = "auto",
    source_expert_id: str | None = None,
    source_category: str = "auto",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Copy one skill from an agent's tree to another agent's tree.

    Used by ``POST /skills/copy-to-expert``: ``None`` expert ids mean the main
    agent. The copy is always a snapshot — later edits to the source do not
    propagate into the target.
    """
    clean = _skill_name(name)
    source = _agent_skill_dir(source_expert_id, source_category) / clean
    if not source.is_dir() or not (source / "SKILL.md").is_file():
        raise AssetLibraryError(f"skill '{clean}' was not found in the source agent")
    target_root = _agent_skill_dir(target_expert_id, target_category)
    target = target_root / clean
    if target.exists() and not overwrite:
        raise SkillConflict(f"skill '{clean}' already exists in the target agent")
    target_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, dirs_exist_ok=True)
    logger.info(
        "asset library: copied skill {} from {} to {} ({})",
        clean,
        source_expert_id or "main",
        target_expert_id or "main",
        target_category,
    )
    return {
        "name": clean,
        "source_expert_id": source_expert_id or "main",
        "target_expert_id": target_expert_id or "main",
        "category": target_category,
    }
