"""
llm_wiki deterministic maintenance: index rebuild, log rotation, completeness,
and stale-page checks.
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from loguru import logger

try:
    import yaml
except ImportError:  # plain-text frontmatter fallback stays available
    yaml = None

_scripts_dir = Path(__file__).resolve().parent
_core_spec = importlib.util.spec_from_file_location("wiki_core", str(_scripts_dir / "core.py"))
_core = importlib.util.module_from_spec(_core_spec)
_registered = sys.modules.setdefault("wiki_core", _core)
if _registered is not _core:
    _core = _registered
else:
    _core_spec.loader.exec_module(_core)


def get_wiki_path(tenant: str | None = None) -> Path:
    return _core.get_wiki_path(tenant)


def is_code_wiki_tree(path, wiki_root=None) -> bool:
    return _core.is_code_wiki_tree(path, wiki_root=wiki_root)


_EXCLUDED_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"}
_ROOT_FILES = {"SCHEMA.md", "index.md", "log.md"}
_MANUAL_BLOCK_RE = re.compile(r"<!--\s*manual\s*-->.*?<!--\s*/manual\s*-->", re.DOTALL)


def _split_frontmatter(content: str) -> tuple[dict, str]:
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    raw = parts[1]
    try:
        parsed = yaml.safe_load(raw) or {}
        return (parsed if isinstance(parsed, dict) else {}), parts[2]
    except Exception:  # noqa: BLE001 - malformed frontmatter falls back to plain text
        fallback: dict = {}
        for line in raw.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fallback[key.strip()] = value.strip()
        return fallback, parts[2]


def _iter_pages(wiki_root: Path | str | None = None, include_raw: bool = False) -> list[Path]:
    """List markdown pages under the wiki root, excluding code_wiki trees."""
    root = Path(wiki_root) if wiki_root is not None else get_wiki_path()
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
            if not include_raw and len(rel.parts) == 1 and filename in _ROOT_FILES:
                continue
            pages.append(path)
    return pages


def _page_summary(frontmatter: dict, body: str) -> str:
    summary = str(frontmatter.get("summary") or "").strip()
    if summary:
        return summary[:120]
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("```"):
            continue
        return stripped[:120]
    return ""


def _page_info(path: Path, root: Path) -> dict:
    content = path.read_text(encoding="utf-8", errors="replace")
    frontmatter, body = _split_frontmatter(content)
    return {
        "path": path,
        "stem": path.stem,
        "title": str(frontmatter.get("title") or path.stem),
        "type": str(frontmatter.get("type") or "other"),
        "summary": _page_summary(frontmatter, body),
    }


def _rebuild_index_impl(wiki_root: Path | str | None = None, tenant: str | None = None) -> dict:
    """Rebuild index.md from page frontmatter, preserving manual blocks."""
    root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
    if not root.is_dir():
        return {"indexed": 0, "path": str(root / "index.md")}
    index_path = root / "index.md"
    manual_blocks: list[str] = []
    if index_path.is_file():
        manual_blocks = _MANUAL_BLOCK_RE.findall(index_path.read_text(encoding="utf-8"))

    grouped: dict[str, list[dict]] = {}
    for path in _iter_pages(root):
        info = _page_info(path, root)
        grouped.setdefault(info["type"], []).append(info)

    lines = ["# Index", ""]
    for section in sorted(grouped):
        lines += [f"## {section.capitalize() if section else 'Other'}", ""]
        for info in sorted(grouped[section], key=lambda item: item["stem"]):
            summary = info["summary"]
            suffix = f" — {summary}" if summary else ""
            lines.append(f"- [[{info['stem']}]]{suffix}")
        lines.append("")
    if manual_blocks:
        lines += ["## Manual", ""]
        for block in manual_blocks:
            lines += [block.strip(), ""]
    index_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return {"indexed": sum(len(items) for items in grouped.values()), "path": str(index_path)}


def rebuild_index(wiki_root: Path | str | None = None, tenant: str | None = None) -> dict:
    """Rebuild the index, returning a degraded result instead of raising."""
    try:
        report = _rebuild_index_impl(wiki_root, tenant)
        logger.debug("llm_wiki: index rebuild indexed {} page(s)", report.get("indexed", 0))
        return report
    except Exception as exc:  # noqa: BLE001 - index maintenance is advisory
        logger.warning("llm_wiki: index rebuild failed: {}", exc)
        return {"indexed": 0, "path": "", "errors": [str(exc)]}


def _rotate_log_impl(wiki_root: Path | str | None = None, tenant: str | None = None) -> dict:
    """Rotate log.md to log-YYYY.md once it holds more than 500 entries."""
    root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
    log_path = root / "log.md"
    if not log_path.is_file():
        return {"rotated": False, "entries": 0, "path": str(log_path)}
    text = log_path.read_text(encoding="utf-8")
    entries = [line for line in text.splitlines() if line.startswith("## [")]
    if len(entries) <= 500:
        return {"rotated": False, "entries": len(entries), "path": str(log_path)}
    match = re.search(r"## \[(\d{4})", entries[-1])
    year = match.group(1) if match else str(date.today().year)
    target = root / f"log-{year}.md"
    if target.exists():
        prior = target.read_text(encoding="utf-8").rstrip()
        target.write_text(prior + "\n\n" + text, encoding="utf-8")
        log_path.unlink()
    else:
        log_path.rename(target)
    log_path.write_text("# Log\n\n", encoding="utf-8")
    return {
        "rotated": True,
        "entries": len(entries),
        "path": str(log_path),
        "archived": str(target),
    }


def rotate_log(wiki_root: Path | str | None = None, tenant: str | None = None) -> dict:
    """Rotate the log, returning a degraded result instead of raising."""
    try:
        report = _rotate_log_impl(wiki_root, tenant)
        logger.debug("llm_wiki: log rotation report {}", report)
        return report
    except Exception as exc:  # noqa: BLE001 - log rotation is advisory
        logger.warning("llm_wiki: log rotation failed: {}", exc)
        return {"rotated": False, "entries": 0, "path": "", "errors": [str(exc)]}


def _check_index_completeness_impl(
    wiki_root: Path | str | None = None, tenant: str | None = None
) -> dict:
    """Compare links in index.md with the actual markdown page stems."""
    root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
    page_stems = {path.stem for path in _iter_pages(root)}
    index_path = root / "index.md"
    if not index_path.is_file():
        return {"missing_from_index": sorted(page_stems), "extra_in_index": []}
    content = index_path.read_text(encoding="utf-8")
    targets: set[str] = set()
    for match in re.finditer(r"\[\[([^\]]+)\]\]", content):
        target = match.group(1).split("|")[0].split("#")[0].strip()
        if target:
            target = target.rsplit("/", 1)[-1]
            if target.endswith(".md"):
                target = target[:-3]
            targets.add(target)
    for match in re.finditer(r"\]\(([^)\s]+)\)", content):
        link = match.group(1).split("#")[0].strip()
        if not link or link.startswith(("http://", "https://", "mailto:")):
            continue
        basename = link.rsplit("/", 1)[-1]
        if basename.endswith(".md"):
            targets.add(basename[:-3])
    return {
        "missing_from_index": sorted(page_stems - targets),
        "extra_in_index": sorted(targets - page_stems),
    }


def check_index_completeness(
    wiki_root: Path | str | None = None, tenant: str | None = None
) -> dict:
    """Compare index links with page stems; degrade to an empty diff."""
    try:
        report = _check_index_completeness_impl(wiki_root, tenant)
        logger.debug(
            "llm_wiki: index completeness missing={} extra={}",
            len(report.get("missing_from_index", [])),
            len(report.get("extra_in_index", [])),
        )
        return report
    except Exception as exc:  # noqa: BLE001 - completeness check is advisory
        logger.warning("llm_wiki: index completeness check failed: {}", exc)
        return {"missing_from_index": [], "extra_in_index": [], "errors": [str(exc)]}


def _stale_pages_impl(
    max_age_days: int = 90,
    wiki_root: Path | str | None = None,
    tenant: str | None = None,
    check_sources: bool = False,
) -> list[str]:
    """Return relative paths of stale pages.

    A page is stale when its frontmatter ``updated`` date is older than the
    cutoff, or (with ``check_sources``) when a listed raw source was modified
    after that date.
    """
    root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
    cutoff = date.today() - timedelta(days=max_age_days)
    stale: list[str] = []
    for path in _iter_pages(root):
        content = path.read_text(encoding="utf-8", errors="replace")
        frontmatter, _body = _split_frontmatter(content)
        updated = frontmatter.get("updated")
        if updated is None:
            continue
        try:
            if isinstance(updated, datetime):
                updated_date = updated.date()
            elif isinstance(updated, date):
                updated_date = updated
            else:
                updated_date = date.fromisoformat(str(updated)[:10])
        except ValueError:
            continue
        is_stale = updated_date < cutoff
        if check_sources and not is_stale:
            sources = frontmatter.get("sources") or []
            if isinstance(sources, str):
                sources = [sources]
            if isinstance(sources, list):
                for source in sources:
                    source_path = root / str(source)
                    if not source_path.is_file():
                        continue
                    source_date = datetime.fromtimestamp(source_path.stat().st_mtime).date()
                    if source_date > updated_date:
                        is_stale = True
                        break
        if is_stale:
            stale.append(path.relative_to(root).as_posix())
    return sorted(stale)


def stale_pages(
    max_age_days: int = 90,
    wiki_root: Path | str | None = None,
    tenant: str | None = None,
    check_sources: bool = False,
) -> list[str]:
    """Return stale pages, degrading to an empty list on read failures."""
    try:
        stale = _stale_pages_impl(max_age_days, wiki_root, tenant, check_sources)
        logger.debug("llm_wiki: stale page scan found {} page(s)", len(stale))
        return stale
    except Exception as exc:  # noqa: BLE001 - staleness check is advisory
        logger.warning("llm_wiki: stale page scan failed: {}", exc)
        return []


# Compatibility alias for the package export name.
stale_sources = stale_pages
