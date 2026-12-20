"""L11: deterministic entity stubs generated from extracted entities.

The stubs are intentionally minimal: they give every extracted entity a real
page, a source backlink and a visible "fill me in" marker. Existing pages are
never rewritten, so manual edits survive re-ingestion.
"""

from __future__ import annotations

import re
import sys
import importlib.util
from datetime import date
from pathlib import Path

from pub.atomic_write import atomic_write_text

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
    root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
    entities_dir = root / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)
    existing = {path.stem.lower() for path in entities_dir.glob("*.md")}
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
        fields = {
            "title": name,
            "created": today,
            "updated": today,
            "type": "entity",
            "entity_type": str(entity.get("type") or "unknown"),
            "tags": ["entity"],
            "confidence": "EXTRACTED",
            "sources": [source] if source else [],
        }
        body = (
            f"# {name}\n\n"
            "> [!note] Stub generated from extracted entities. "
            "Verify the facts and expand this page manually.\n\n"
            "## Backlinks\n\n"
            f"- [[{source_stem}]] — source\n"
            "- [[SCHEMA]] — wiki schema\n"
        )
        target = entities_dir / f"{slug}.md"
        atomic_write_text(target, _frontmatter(fields) + body)
        created.append(f"entities/{slug}.md")
    return created
