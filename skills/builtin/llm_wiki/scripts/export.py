"""L16: deterministic llm_wiki export for GitHub Wiki or repository wiki.

Export is read-only against the source wiki: pages are copied with rewritten
links into an explicit target directory. The repository mode writes a
``README.md`` entry page so ``scripts/sync_wiki.py::discover_chapters`` can
publish it like any other wiki chapter.
"""

from __future__ import annotations

import os
import posixpath
import re
import sys
import json
import hashlib
import importlib.util
from pathlib import Path

from loguru import logger

try:
    from pub.atomic_write import atomic_write_text
except ImportError:  # direct write is an acceptable fallback for local wikis

    def atomic_write_text(path, text):
        Path(path).write_text(text, encoding="utf-8")


_scripts_dir = Path(__file__).resolve().parent
_core_spec = importlib.util.spec_from_file_location("wiki_core", str(_scripts_dir / "core.py"))
_core = importlib.util.module_from_spec(_core_spec)
sys.modules.setdefault("wiki_core", _core)
_core_spec.loader.exec_module(_core)
get_wiki_path = _core.get_wiki_path
is_code_wiki_tree = _core.is_code_wiki_tree

MODES = ("github", "repo")
_STATE_FILE = ".llmwiki-export.json"
_EXCLUDED_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"}
_ROOT_FILES = {"SCHEMA.md", "index.md", "log.md"}
_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)\)")
_EXTERNAL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:|^//|^#|^mailto:")


def _iter_pages(root: Path, include_raw: bool) -> list[Path]:
    """List markdown source pages in deterministic order."""
    if not root.is_dir():
        return []
    pages: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _EXCLUDED_DIRS and not is_code_wiki_tree(Path(dirpath) / d, wiki_root=root)
        )
        for filename in sorted(filenames):
            if not filename.endswith(".md"):
                continue
            path = Path(dirpath) / filename
            if is_code_wiki_tree(path, wiki_root=root):
                continue
            rel = path.relative_to(root)
            if not include_raw and rel.parts[0] == "raw":
                continue
            if len(rel.parts) == 1 and filename in (_ROOT_FILES - {"index.md"}):
                continue
            pages.append(path)
    return sorted(
        pages,
        key=lambda path: (
            path.relative_to(root).as_posix() != "index.md",
            path.relative_to(root).as_posix(),
        ),
    )


def _page_name(rel: str, mode: str) -> str:
    """Map a source page to its exported filename."""
    if mode == "github":
        if rel == "index.md":
            return "Home.md"
        return rel.removesuffix(".md").replace("/", "__") + ".md"
    return rel


def _original_source_path(rel: str) -> str:
    """Recover the pre-ingest path encoded in a flattened raw page name."""
    parts = rel.split("/")
    if len(parts) >= 2 and parts[0] == "raw":
        stem = Path(parts[-1]).stem
        return stem.replace("__", "/") + ".md"
    return rel


def _stem_of(target: str) -> str:
    """Normalize a wiki/markdown link target to a comparable stem."""
    value = target.split("#", 1)[0].split("?", 1)[0].strip().replace("\\", "/")
    value = value.rsplit("/", 1)[-1]
    return value.removesuffix(".md").lower()


def _resolve_link(
    target: str,
    current_name: str,
    mode: str,
    name_by_stem: dict[str, str],
    name_by_path: dict[str, str],
    origin_by_path: dict[str, str] | None = None,
    origin: str | None = None,
) -> str | None:
    """Resolve one internal link to the exported page name."""
    if not target or _EXTERNAL_RE.match(target):
        return None
    raw = target.split("#", 1)[0].split("?", 1)[0].strip().replace("\\", "/")
    if not raw:
        return None
    name = name_by_path.get(raw.lower().removesuffix(".md"))
    if name is None and origin_by_path and origin:
        if raw.startswith("/"):
            candidate = raw.lstrip("/")
        else:
            candidate = posixpath.normpath(posixpath.join(posixpath.dirname(origin), raw))
        name = origin_by_path.get(candidate.lower().removesuffix(".md"))
    if name is None:
        name = name_by_stem.get(_stem_of(raw))
    if name is None:
        return None
    if mode == "github":
        return name
    relative = os.path.relpath(name, start=Path(current_name).parent).replace(os.sep, "/")
    return relative


def _rewrite_links(
    content: str,
    current_name: str,
    mode: str,
    name_by_stem: dict[str, str],
    name_by_path: dict[str, str],
    origin_by_path: dict[str, str] | None = None,
    origin: str | None = None,
) -> str:
    """Rewrite wikilinks and local markdown links to exported page names."""

    def wikilink(match: re.Match[str]) -> str:
        raw, _, label = match.group(1).partition("|")
        resolved = _resolve_link(
            raw, current_name, mode, name_by_stem, name_by_path, origin_by_path, origin
        )
        if resolved is None:
            return match.group(0)
        return f"[{label or raw}]({resolved})"

    def markdown_link(match: re.Match[str]) -> str:
        raw = match.group(2)
        resolved = _resolve_link(
            raw, current_name, mode, name_by_stem, name_by_path, origin_by_path, origin
        )
        if resolved is None:
            return match.group(0)
        return f"[{match.group(1)}]({resolved})"

    text = _WIKILINK_RE.sub(wikilink, content)
    return _MARKDOWN_LINK_RE.sub(markdown_link, text)


def _default_target(root: Path, mode: str) -> Path:
    """Choose a non-destructive default export target."""
    if mode == "repo":
        for parent in [root, *root.parents]:
            if (parent / "pyproject.toml").is_file():
                return parent / "wiki" / "llm-wiki"
    return root.parent / f"{root.name}-{mode}-wiki"


def export_wiki(
    wiki_root: Path | str | None = None,
    tenant: str | None = None,
    target: Path | str | None = None,
    *,
    mode: str = "github",
    clean: bool = False,
    include_raw: bool = False,
) -> dict:
    """Export the wiki to *target*; return the deterministic export report."""
    logger.debug("llm_wiki: export start mode={} clean={} include_raw={}", mode, clean, include_raw)
    try:
        return _export_wiki_impl(wiki_root, tenant, target, mode, clean, include_raw)
    except ValueError as exc:
        logger.warning("llm_wiki: export rejected invalid arguments: {}", exc)
        raise
    except Exception as exc:  # noqa: BLE001 - setup failures still return a report
        logger.error("llm_wiki: export setup failed: {}", exc)
        return _export_failure(exc)


def _export_wiki_impl(
    wiki_root: Path | str | None = None,
    tenant: str | None = None,
    target: Path | str | None = None,
    mode: str = "github",
    clean: bool = False,
    include_raw: bool = False,
) -> dict:
    """Implementation kept separate so setup failures can degrade cleanly."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    errors: list[str] = []
    root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
    resolved_root = root.resolve()
    destination = (
        Path(target).expanduser().resolve() if target is not None else _default_target(root, mode)
    )
    if (
        destination == resolved_root
        or destination.is_relative_to(resolved_root)
        or resolved_root.is_relative_to(destination)
    ):
        raise ValueError("export target must not overlap the source wiki")

    pages = _iter_pages(root, include_raw)
    logger.debug("llm_wiki: export discovered {} page(s) from {}", len(pages), root)
    names = {
        path.relative_to(root).as_posix(): _page_name(path.relative_to(root).as_posix(), mode)
        for path in pages
    }
    name_by_stem: dict[str, str] = {}
    name_by_path: dict[str, str] = {}
    origin_by_path: dict[str, str] = {}
    for rel, name in names.items():
        name_by_stem[Path(rel).stem.lower()] = name
        name_by_path[rel.removesuffix(".md").lower()] = name
        origin = _original_source_path(rel)
        origin_by_path[origin.removesuffix(".md").lower()] = name

    destination.mkdir(parents=True, exist_ok=True)
    removed: list[str] = []
    expected = set(names.values())
    if mode == "repo":
        expected.add("README.md")
    expected.add(_STATE_FILE)
    if clean:
        for path in sorted(destination.rglob("*.md")):
            rel = path.relative_to(destination).as_posix()
            if rel not in expected:
                try:
                    path.unlink()
                    removed.append(rel)
                except OSError as exc:  # noqa: BLE001 - stale file cleanup is advisory
                    logger.warning("llm_wiki: cannot clean stale export page {}: {}", rel, exc)
                    errors.append(f"clean {rel}: {exc}")

    written: list[str] = []
    for rel, name in names.items():
        try:
            source = root / rel
            content = source.read_text(encoding="utf-8", errors="replace")
            exported = _rewrite_links(
                content,
                name,
                mode,
                name_by_stem,
                name_by_path,
                origin_by_path,
                _original_source_path(rel),
            )
            out = destination / name
            out.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(out, exported)
            written.append(name)
        except Exception as exc:  # noqa: BLE001 - one bad page must not abort the export
            logger.warning("llm_wiki: export skipped page {}: {}", rel, exc)
            errors.append(f"page {rel}: {exc}")

    if mode == "repo":
        lines = [
            "# llm wiki export",
            "",
            "Generated from a llm_wiki tree. Add this directory to `wiki/` to let",
            "`scripts/sync_wiki.py` discover it as a chapter.",
            "",
            "## Pages",
            "",
        ]
        lines += [f"- [{rel}]({names[rel]})" for rel in sorted(names)]
        try:
            atomic_write_text(destination / "README.md", "\n".join(lines).rstrip() + "\n")
        except Exception as exc:  # noqa: BLE001 - chapter entry is advisory
            logger.warning("llm_wiki: export chapter entry failed: {}", exc)
            errors.append(f"README.md: {exc}")

    hashes = {}
    for rel in sorted(names):
        try:
            hashes[rel] = hashlib.sha256((root / rel).read_bytes()).hexdigest()
        except OSError as exc:  # noqa: BLE001 - hash failures do not invalidate the export
            logger.warning("llm_wiki: hash failed for {}: {}", rel, exc)
            errors.append(f"hash {rel}: {exc}")
    state = {
        "mode": mode,
        "source_root": str(resolved_root),
        "pages": written,
        "hashes": hashes,
    }
    try:
        atomic_write_text(
            destination / _STATE_FILE, json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        )
    except Exception as exc:  # noqa: BLE001 - state write is advisory
        logger.warning("llm_wiki: export state write failed: {}", exc)
        errors.append(f"state: {exc}")
    if errors:
        logger.warning("llm_wiki: export finished degraded with {} error(s)", len(errors))
    else:
        logger.debug("llm_wiki: export wrote {} page(s) to {}", len(written), destination)
    return {
        "success": True,
        "mode": mode,
        "target": str(destination),
        "pages": written,
        "removed": removed,
        "state": str(destination / _STATE_FILE),
        "errors": errors,
        "degraded": bool(errors),
    }


def _export_failure(exc: Exception) -> dict:
    """Structured fallback for a failed export setup."""
    return {
        "success": False,
        "degraded": True,
        "error": str(exc),
        "pages": [],
        "removed": [],
        "errors": [str(exc)],
    }
