"""L18: grounded entity-page enrichment via the skill's auxiliary LLM.

The deterministic stub pass creates a page for every extracted entity but has
no prose to write. This module adds an opt-in enrich capability: it reads the
source documents already linked from a stub and asks the skill's auxiliary LLM
for a short summary and a verbatim evidence quote. Only pages still carrying
the auto-generated marker are touched, so manual edits survive.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
import threading
from pathlib import Path

from loguru import logger

try:
    from pub.atomic_write import atomic_write_text
except ImportError:  # direct write is an acceptable fallback for local wikis

    def atomic_write_text(path, text):
        Path(path).write_text(text, encoding="utf-8")


_scripts_dir = Path(__file__).resolve().parent
_core = sys.modules.get("wiki_core")
if _core is None:
    _spec = importlib.util.spec_from_file_location("wiki_core", str(_scripts_dir / "core.py"))
    _core = importlib.util.module_from_spec(_spec)
    sys.modules.setdefault("wiki_core", _core)
    _spec.loader.exec_module(_core)
get_wiki_path = _core.get_wiki_path

AUTO_MARKER = "Auto-generated from extracted entities"
ENRICHED_MARKER = "Expanded by the llm_wiki enrich pass"
DEFAULT_MAX_PAGES = 20
_SOURCE_LIMIT = 12000


def _split_frontmatter(content: str) -> tuple[dict, str]:
    """Parse the small YAML frontmatter block used by llm_wiki pages."""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    try:
        import yaml

        parsed = yaml.safe_load(parts[1]) or {}
        return (parsed if isinstance(parsed, dict) else {}), parts[2]
    except ImportError:
        fallback: dict = {}
        for line in parts[1].splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fallback[key.strip()] = value.strip()
        return fallback, parts[2]
    except Exception:  # noqa: BLE001 - malformed frontmatter falls back to plain text
        return {}, parts[2]


def _source_text(root: Path, sources: list[str]) -> str:
    """Concatenate the source documents referenced by a stub entity page."""
    chunks: list[str] = []
    total = 0
    for raw in sources:
        rel = str(raw or "").strip().lstrip("/")
        if not rel:
            continue
        candidate = root / rel
        if not candidate.is_file():
            candidate = root / "raw" / rel
        if not candidate.is_file():
            continue
        _fields, body = _split_frontmatter(candidate.read_text(encoding="utf-8", errors="replace"))
        chunk = body[:_SOURCE_LIMIT]
        chunks.append(chunk)
        total += len(chunk)
        if total >= _SOURCE_LIMIT:
            break
    return "\n\n".join(chunks)[:_SOURCE_LIMIT]


def _run_async(coro):
    """Run a coroutine from a sync skill call (thread fallback when a loop exists)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    result: dict = {}

    def _runner() -> None:
        result["value"] = asyncio.run(coro)

    thread = threading.Thread(target=_runner)
    thread.start()
    thread.join()
    return result.get("value")


async def _enrich_async(name: str, entity_type: str, source_text: str) -> str:
    """Ask the auxiliary LLM for a grounded summary and evidence quote."""
    from langchain_core.messages import HumanMessage, SystemMessage

    from models import build_auxiliary_llm

    llm = build_auxiliary_llm()
    response = await llm.ainvoke(
        [
            SystemMessage(
                content=(
                    "You enrich one knowledge-graph entity page. Return JSON only with "
                    'this shape: {"summary": str, "evidence": str}. The summary is one '
                    "or two sentences grounded in the source. The evidence is a short "
                    "verbatim quote from the source, followed by the source path in "
                    "parentheses. Do not invent facts. If the source does not mention "
                    "the entity, return an empty object."
                )
            ),
            HumanMessage(content=f"Entity: {name}\nType: {entity_type}\nSource:\n{source_text}"),
        ]
    )
    return str(response.content)


def _parse_enrichment(raw: str) -> dict[str, str] | None:
    """Parse the model reply, returning None when it is unusable."""
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw or "", flags=re.MULTILINE)
    try:
        payload = json.loads(cleaned)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    summary = str(payload.get("summary") or "").strip()
    evidence = str(payload.get("evidence") or "").strip()
    if not summary or not evidence:
        return None
    return {"summary": summary, "evidence": evidence}


def _render(fields: dict, name: str, summary: str, evidence: str) -> str:
    """Render an enriched page while preserving the original frontmatter keys."""
    rendered = dict(fields)
    rendered["summary"] = summary
    rendered["enriched"] = True
    try:
        import yaml

        front = yaml.safe_dump(rendered, allow_unicode=True, sort_keys=False).strip()
    except ImportError:
        front = "\n".join(
            f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in rendered.items()
        )
    sources = rendered.get("sources") or []
    if isinstance(sources, str):
        sources = [sources]
    source_stem = Path(str(sources[0])).stem if sources else "index"
    body = (
        f"# {name}\n\n"
        f"> [!note] {ENRICHED_MARKER}. Verify against the cited source.\n\n"
        "## Summary\n\n"
        f"{summary}\n\n"
        "## Evidence\n\n"
        f"> {evidence}\n\n"
        "## Backlinks\n\n"
        f"- [[{source_stem}]] — source\n"
        "- [[SCHEMA]] — wiki schema\n"
    )
    return f"---\n{front}\n---\n\n{body}"


def enrich_entity_pages(
    wiki_root: Path | str | None = None,
    tenant: str | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> dict:
    """Expand auto-generated entity pages with grounded prose; fail-open."""
    logger.debug("llm_wiki: entity enrichment start max_pages={}", max_pages)
    try:
        root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
        entities_dir = root / "entities"
    except Exception as exc:  # noqa: BLE001 - path resolution is a contained failure
        logger.warning("llm_wiki: enrich root unavailable: {}", exc)
        return {"candidates": 0, "enriched": [], "skipped": [], "failed": []}
    result: dict = {"candidates": 0, "enriched": [], "skipped": [], "failed": []}
    if not entities_dir.is_dir():
        logger.debug("llm_wiki: no entity directory at {}", entities_dir)
        return result

    for path in sorted(entities_dir.glob("*.md")):
        processed = sum(len(result[key]) for key in ("enriched", "skipped", "failed"))
        if processed >= max_pages:
            break
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
            fields, body = _split_frontmatter(content)
            if str(fields.get("type") or "") != "entity" or AUTO_MARKER not in body:
                continue
            result["candidates"] += 1
            sources = fields.get("sources") or []
            if isinstance(sources, str):
                sources = [sources]
            source_text = _source_text(root, [str(item) for item in sources])
            if not source_text:
                logger.debug("llm_wiki: no grounding source for entity {}", path.name)
                result["skipped"].append({"path": path.name, "reason": "no_source"})
                continue
            name = str(fields.get("title") or path.stem)
            entity_type = str(fields.get("entity_type") or "unknown")
            try:
                raw = _run_async(_enrich_async(name, entity_type, source_text))
                enrichment = _parse_enrichment(raw)
            except Exception as exc:  # noqa: BLE001 - enrichment is additive
                logger.warning("llm_wiki: entity enrichment failed for {}: {}", path.name, exc)
                enrichment = None
            if enrichment is None:
                result["failed"].append(
                    {"path": path.name, "reason": "model_unavailable_or_invalid"}
                )
                continue
            atomic_write_text(
                path, _render(fields, name, enrichment["summary"], enrichment["evidence"])
            )
            result["enriched"].append(f"entities/{path.name}")
        except Exception as exc:  # noqa: BLE001 - one bad page must not abort the batch
            logger.warning("llm_wiki: enrich page {} failed: {}", path.name, exc)
            result["failed"].append({"path": path.name, "reason": "page_error"})
    logger.debug(
        "llm_wiki: entity enrichment done candidates={} enriched={} skipped={} failed={}",
        result["candidates"],
        len(result["enriched"]),
        len(result["skipped"]),
        len(result["failed"]),
    )
    return result
