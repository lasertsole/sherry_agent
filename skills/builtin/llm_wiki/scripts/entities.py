"""L11: deterministic entity pages generated from extracted entities.

Every extracted entity gets a real page with a deterministic summary, an
evidence paragraph and a source backlink. The text is derived only from the
extracted fields and the source name; no model is called. Existing pages are
never rewritten, so manual edits survive re-ingestion.
"""

from __future__ import annotations

import json
import re
import sys
import importlib.util
from datetime import date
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

MAX_ENTITY_STUBS = 50
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9\u4e00-\u9fff_-]+")


def _safe_slug(name: str) -> str:
    """Turn an entity label into a stable filename stem."""
    slug = _SAFE_SLUG_RE.sub("-", name).strip("-")
    return slug or "entity"


def _one_line(value: object, *, limit: int = 320) -> str:
    """Collapse extracted text into one safe Markdown/YAML line."""
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _frontmatter(fields: dict) -> str:
    """Render a small YAML frontmatter block without extra dependencies."""
    lines = ["---"]
    for key, value in fields.items():
        if isinstance(value, list):
            rendered = "[" + ", ".join(str(item) for item in value) + "]"
        else:
            rendered = str(value)
        lines.append(f"{key}: {rendered}")
    lines += ["---", ""]
    return "\n".join(lines)


def ensure_entity_stubs(
    entities: list[dict],
    wiki_root: Path | str | None = None,
    tenant: str | None = None,
    source: str | None = None,
    max_stubs: int = MAX_ENTITY_STUBS,
) -> list[str]:
    """Create missing ``entities/`` stubs; return their relative paths."""
    logger.debug("llm_wiki: entity stubs start candidates={} max={}", len(entities), max_stubs)
    try:
        root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
        entities_dir = root / "entities"
        entities_dir.mkdir(parents=True, exist_ok=True)
        existing = {path.stem.lower() for path in entities_dir.glob("*.md")}
    except Exception as exc:  # noqa: BLE001 - stub generation is additive
        logger.warning("llm_wiki: entity directory unavailable: {}", exc)
        return []
    today = date.today().isoformat()
    source_stem = Path(source).stem if source else "index"
    created: list[str] = []

    for entity in entities[:max_stubs]:
        name = str((entity or {}).get("name") or "").strip()
        if not name:
            continue
        slug = _safe_slug(name)
        if slug.lower() in existing:
            continue
        existing.add(slug.lower())
        entity_type = _one_line(entity.get("type"), limit=60) or "unknown"
        explicit_summary = _one_line(entity.get("summary"))
        evidence = _one_line(entity.get("evidence"))
        summary = explicit_summary or (
            f"{name} is an extracted {entity_type} entity. Generated from "
            f"[[{source_stem}]]; verify the description against that source."
        )
        evidence_text = (
            f"> {evidence}"
            if evidence
            else (
                "No explicit evidence was recorded during extraction. "
                f"See [[{source_stem}]] for the source passage."
            )
        )
        fields = {
            "title": name,
            "created": today,
            "updated": today,
            "type": "entity",
            "entity_type": entity_type,
            "summary": json.dumps(summary, ensure_ascii=False),
            "tags": ["entity"],
            "confidence": "EXTRACTED",
            "sources": [source] if source else [],
        }
        body = (
            f"# {name}\n\n"
            "> [!note] Auto-generated from extracted entities. "
            "Verify the facts and expand this page manually.\n\n"
            "## Summary\n\n"
            f"{summary}\n\n"
            "## Evidence\n\n"
            f"{evidence_text}\n\n"
            "## Backlinks\n\n"
            f"- [[{source_stem}]] — source\n"
            "- [[SCHEMA]] — wiki schema\n"
        )
        target = entities_dir / f"{slug}.md"
        try:
            atomic_write_text(target, _frontmatter(fields) + body)
        except Exception as exc:  # noqa: BLE001 - one bad entity must not abort the batch
            logger.warning("llm_wiki: entity page {} failed: {}", slug, exc)
            continue
        created.append(f"entities/{slug}.md")
    logger.debug("llm_wiki: entity stubs done created={}", len(created))
    return created
