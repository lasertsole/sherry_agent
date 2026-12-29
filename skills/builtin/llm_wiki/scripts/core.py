"""
llm_wiki core: Wiki path management and initialization.
All paths are computed dynamically from the project root; no hardcoded absolute paths.
"""

import sys
import re
import json
import os
import shutil
from contextvars import ContextVar, Token
from pathlib import Path
from loguru import logger

# Dynamically locate the project root (4 levels up from skills/builtin/llm_wiki/scripts/)
current_file = Path(__file__).resolve()
project_root: Path = current_file.parents[4]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from config.features import SKILLS_TOOLING
from config.path import APP_HOME
from runtime.session.tenant import scoped_root

# ============================================================
# Wiki directory structure definition (JSON format: saves tokens and is easy to parse)
# ============================================================
WIKI_STRUCTURE = {
    "wiki": {
        "root": ["SCHEMA.md", "index.md", "log.md"],
        "raw": {
            "description": "Raw sources (read-only, never modified)",
            "articles": "Web articles / online sources",
            "papers": "Papers / research reports",
            "transcripts": "Transcripts / interviews",
            "assets": "Images / attachment resources",
        },
        "entities": "Entity profiles (people/orgs)",
        "concepts": "Concept/topic analyses",
        "comparisons": "Side-by-side comparisons",
        "queries": "Filed query results",
    }
}


_LEGACY_SUBDIR = SKILLS_TOOLING["wiki_subdir"]
_CODE_WIKI_MARKER = ".codewiki-state.json"
_NAMESPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# Namespace is process-local and async-safe. The CLI sets it once per command;
# library callers can use ``set_wiki_namespace`` for explicit isolation.
_WIKI_NAMESPACE: ContextVar[str | None] = ContextVar("llm_wiki_namespace", default=None)


def set_wiki_namespace(name: str | None) -> Token[str | None]:
    """Set the active wiki namespace for this context; returns a reset token."""
    value = (name or "").strip() or None
    if value is not None and not _NAMESPACE_RE.fullmatch(value):
        raise ValueError(
            "wiki namespace must be 1-64 chars: letters, digits, dot, dash, underscore"
        )
    return _WIKI_NAMESPACE.set(value)


def reset_wiki_namespace(token: Token[str | None]) -> None:
    """Restore the namespace captured by :func:`set_wiki_namespace`."""
    _WIKI_NAMESPACE.reset(token)


def get_wiki_namespace() -> str | None:
    """Return the active wiki namespace, if any."""
    return _WIKI_NAMESPACE.get()


def get_wiki_path(tenant: str | None = None) -> Path:
    """Resolve the tenant- and namespace-scoped llm_wiki root.

    Without a namespace, ``default`` keeps the legacy
    ``APP_HOME/wikis/llm-wiki`` root. With ``--name <wiki>``, the root becomes
    ``APP_HOME/wikis/llm-wiki-<wiki>`` (or ``<override>/llm-wiki-<wiki>``),
    so named wikis never share pages, graphs or indices.
    """
    override = str(SKILLS_TOOLING.get("llm_wiki_home") or os.getenv("SHERRY_WIKI_DIR", "")).strip()
    name = get_wiki_namespace()
    if name:
        base = (
            Path(override).expanduser() / f"llm-wiki-{name}"
            if override
            else APP_HOME / "wikis" / f"llm-wiki-{name}"
        )
    else:
        base = (
            Path(override).expanduser().resolve() if override else APP_HOME / "wikis" / "llm-wiki"
        )
    return scoped_root(base, tenant)


def migrate_legacy_llm_wiki() -> dict:
    """Move legacy src/data/wiki contents under the new wiki root."""
    result = {"moved": [], "conflicts": [], "skipped": []}
    new_root = get_wiki_path()
    legacy_root = project_root / "src" / "data" / _LEGACY_SUBDIR
    if not legacy_root.is_dir() or legacy_root.resolve() == new_root.resolve():
        return result
    new_root.mkdir(parents=True, exist_ok=True)
    for child in sorted(legacy_root.iterdir()):
        target = new_root / child.name
        if target.exists():
            result["conflicts"].append(str(child))
            continue
        try:
            shutil.move(str(child), str(target))
            result["moved"].append(str(target))
        except Exception as exc:  # noqa: BLE001 - migration is best-effort
            result["skipped"].append(f"{child}: {exc}")
    try:
        legacy_root.rmdir()
    except OSError:
        pass
    return result


def get_wiki_subdir(subdir: str) -> Path:
    """
    Get the path of a subdirectory under the wiki.

    Args:
        subdir: Subdirectory name, e.g. "entities", "raw/articles"

    Returns:
        Path: Path object for the subdirectory
    """
    return get_wiki_path() / subdir


def is_code_wiki_tree(path, wiki_root=None) -> bool:
    """Return True when *path* sits inside a code_wiki export directory."""
    candidate = Path(path)
    root = wiki_root if wiki_root is not None else get_wiki_path()
    try:
        rel = candidate.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    if not rel.parts:
        return False
    probe = candidate if candidate.is_dir() else candidate.parent
    try:
        probe = probe.resolve()
        root_resolved = root.resolve()
    except OSError:
        return False
    while True:
        if (probe / _CODE_WIKI_MARKER).is_file():
            return True
        if probe == root_resolved or probe.parent == probe:
            return False
        probe = probe.parent


def init_wiki(tenant: str | None = None) -> dict:
    """
    Initialize the wiki directory structure.
    Creates all required directories and files according to WIKI_STRUCTURE.

    Returns:
        dict: Initialization result, containing created_dirs, created_files, errors
    """
    migrate_legacy_llm_wiki()
    result = {"created_dirs": [], "created_files": [], "errors": []}

    wiki_root = get_wiki_path(tenant)

    try:
        wiki_root.mkdir(parents=True, exist_ok=True)
        result["created_dirs"].append(str(wiki_root))

        struct = WIKI_STRUCTURE["wiki"]

        raw = struct.get("raw", {})
        if isinstance(raw, dict):
            for subdir_name in raw:
                if subdir_name == "description":
                    continue
                subdir_path = wiki_root / "raw" / subdir_name
                subdir_path.mkdir(parents=True, exist_ok=True)
                result["created_dirs"].append(str(subdir_path))

        # Create the other category directories (entities, concepts, comparisons, queries)
        for key, value in struct.items():
            if key == "root" or key == "raw":
                continue
            if isinstance(value, str):
                dir_path = wiki_root / key
                dir_path.mkdir(parents=True, exist_ok=True)
                result["created_dirs"].append(str(dir_path))

        # Create root-level files (SCHEMA.md, index.md, log.md)
        root_files = struct.get("root", [])
        for fname in root_files:
            fpath = wiki_root / fname
            if not fpath.exists():
                fpath.write_text("", encoding="utf-8")
                result["created_files"].append(str(fpath))

        logger.debug(f"Wiki initialized at: {wiki_root}")

    except Exception as e:
        logger.exception(f"Wiki initialization failed: {e}")
        result["errors"].append(str(e))

    return result


def wiki_exists() -> bool:
    """
    Check whether the wiki has been initialized.

    Returns:
        bool: Whether the wiki root directory exists
    """
    return get_wiki_path().exists()


def print_structure() -> str:
    """
    Output the wiki directory structure as JSON.
    Used to display the structure to the user in conversation.

    Returns:
        str: Formatted JSON string
    """
    return json.dumps(WIKI_STRUCTURE, ensure_ascii=False, indent=2)
