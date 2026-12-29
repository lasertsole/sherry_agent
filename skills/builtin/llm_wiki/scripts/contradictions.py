"""L15: LLM-assisted contradiction detection across same-topic wiki pages.

The pass is additive: it never deletes or rewrites page bodies, only merges
``contradictions`` / ``contradiction_notes`` into frontmatter. A missing or
failing LLM yields an empty report with errors, never a broken wiki.
"""

from __future__ import annotations

import os
import re
import sys
import json
import asyncio
import importlib.util
from pathlib import Path
from collections import defaultdict

try:
    import yaml
except ImportError:  # frontmatter degrades to plain key/value lines
    yaml = None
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

_EXCLUDED_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"}
_ROOT_FILES = {"SCHEMA.md", "index.md", "log.md"}
_CLAIM_RE = re.compile(r"\b(is|are|was|were|should|must|always|never)\b", re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


def _split_frontmatter(content: str) -> tuple[dict, str]:
    """Split YAML frontmatter from the page body, failing open to plain text."""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    try:
        parsed = (yaml.safe_load(parts[1]) or {}) if yaml is not None else {}
    except Exception:  # noqa: BLE001 - malformed frontmatter must not break detection
        return {}, content
    return (parsed if isinstance(parsed, dict) else {}), parts[2]


def _dump_frontmatter(frontmatter: dict, body: str) -> str:
    """Serialize frontmatter and body into a complete markdown page."""
    clean_body = body.lstrip("\n")
    if yaml is None:
        rendered = "\n".join(
            f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in frontmatter.items()
        )
        return f"---\n{rendered}\n---\n\n{clean_body}"
    try:
        rendered = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
    except Exception:  # noqa: BLE001 - keep the body even if serialization fails
        rendered = "\n".join(
            f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in frontmatter.items()
        )
    return f"---\n{rendered}\n---\n\n{clean_body}"


def _iter_pages(root: Path) -> list[Path]:
    """List non-raw markdown pages, excluding code_wiki exports."""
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
            if rel.parts[0] == "raw":
                continue
            if len(rel.parts) == 1 and filename in _ROOT_FILES:
                continue
            pages.append(path)
    return pages


def _claims(body: str) -> list[str]:
    """Extract a small set of assertion-like lines from a page body."""
    claims: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ">", "```", "|")):
            continue
        if line.startswith(("-", "*")):
            line = line.lstrip("-* ").strip()
        if 12 <= len(line) <= 240 and _CLAIM_RE.search(line):
            claims.append(line[:240])
        if len(claims) >= 12:
            break
    return claims


def _group_pages(root: Path) -> dict[str, list[dict]]:
    """Group pages by explicit ``topic`` frontmatter, falling back to directory."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for path in _iter_pages(root):
        content = path.read_text(encoding="utf-8", errors="replace")
        frontmatter, body = _split_frontmatter(content)
        rel = path.relative_to(root).as_posix()
        topic = str(frontmatter.get("topic") or "").strip().lower()
        topic = topic or (rel.split("/", 1)[0] if "/" in rel else "misc")
        claims = _claims(body)
        if claims:
            groups[topic].append({"file": rel, "claims": claims})
    return {topic: pages for topic, pages in groups.items() if len(pages) >= 2}


def _run_async(coro):
    """Run a coroutine from sync code, including inside an existing loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    result: dict = {}

    def runner() -> None:
        result["value"] = asyncio.run(coro)

    import threading

    worker = threading.Thread(target=runner)
    worker.start()
    worker.join()
    return result.get("value")


def _parse_findings(raw: object, valid_files: set[str]) -> list[dict]:
    """Validate the LLM JSON payload against the files actually in the group."""
    text = re.sub(_FENCE_RE, "", str(raw or "").strip())
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return []
    if isinstance(payload, dict):
        items = payload.get("contradictions") or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    findings: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        source = str(item.get("file") or "").strip()
        target = str(item.get("target") or "").strip()
        if source not in valid_files or target not in valid_files or source == target:
            continue
        claim = str(item.get("claim") or "").strip()[:240]
        key = (source, target, claim)
        if key in seen:
            continue
        seen.add(key)
        findings.append(
            {
                "file": source,
                "target": target,
                "claim": claim,
                "reason": str(item.get("reason") or "").strip()[:240],
            }
        )
        if len(findings) >= 20:
            break
    return findings


def detect_contradictions(
    tenant: str | None = None,
    wiki_root: Path | str | None = None,
    llm: object | None = None,
    *,
    max_groups: int = 20,
    max_pages_per_group: int = 12,
    dry_run: bool = False,
) -> dict:
    """Detect and record contradictions; return a deterministic report."""
    report: dict = {"groups": 0, "pages": 0, "findings": [], "updated": [], "errors": []}
    logger.debug("llm_wiki: contradiction pass start max_groups={} dry_run={}", max_groups, dry_run)
    try:
        root = Path(wiki_root) if wiki_root is not None else get_wiki_path(tenant)
        groups = _group_pages(root)
    except Exception as exc:  # noqa: BLE001 - page scan failures must not crash detection
        logger.warning("llm_wiki: contradiction page scan failed: {}", exc)
        report["errors"].append(f"page scan failed: {exc}")
        return report
    logger.debug("llm_wiki: contradiction pass grouped {} topic(s)", len(groups))
    if not groups:
        return report
    if llm is None:
        try:
            from models import build_auxiliary_llm

            llm = build_auxiliary_llm()
        except Exception as exc:  # noqa: BLE001 - LLM is optional for this pass
            logger.warning("llm_wiki: contradiction LLM unavailable: {}", exc)
            report["errors"].append(f"llm unavailable: {exc}")
            return report

    for topic, pages in sorted(groups.items())[:max_groups]:
        pages = pages[:max_pages_per_group]
        report["groups"] += 1
        report["pages"] += len(pages)
        valid_files = {page["file"] for page in pages}
        system = (
            "You find direct factual contradictions between wiki pages about the same topic. "
            'Return JSON only: {"contradictions": [{"file": str, "target": str, '
            '"claim": str, "reason": str}]}. Use only the given file names. '
            "Return an empty list when pages merely discuss different aspects."
        )
        user = json.dumps({"topic": topic, "pages": pages}, ensure_ascii=False)
        coro = None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            coro = llm.ainvoke([SystemMessage(content=system), HumanMessage(content=user)])
            raw = _run_async(coro)
            content = getattr(raw, "content", raw)
            findings = _parse_findings(content, valid_files)
        except Exception as exc:  # noqa: BLE001 - one bad group must not block the rest
            close = getattr(coro, "close", None)
            if close is not None:
                close()
            logger.warning("llm_wiki: contradiction group {} failed: {}", topic, exc)
            report["errors"].append(f"{topic}: {exc}")
            continue
        for finding in findings:
            report["findings"].append({"topic": topic, **finding})
            if dry_run:
                continue
            for owner, other in (
                (finding["file"], finding["target"]),
                (finding["target"], finding["file"]),
            ):
                path = root / owner
                try:
                    content = path.read_text(encoding="utf-8")
                    frontmatter, body = _split_frontmatter(content)
                    contradictions = frontmatter.get("contradictions") or []
                    if isinstance(contradictions, str):
                        contradictions = [contradictions]
                    if not isinstance(contradictions, list):
                        contradictions = []
                    notes = frontmatter.get("contradiction_notes") or []
                    if not isinstance(notes, list):
                        notes = []
                    note = {
                        "file": other,
                        "claim": finding["claim"],
                        "reason": finding["reason"],
                    }
                    if other in contradictions and note in notes:
                        continue
                    if other not in contradictions:
                        contradictions.append(other)
                    frontmatter["contradictions"] = contradictions
                    if note not in notes:
                        notes.append(note)
                    frontmatter["contradiction_notes"] = notes
                    atomic_write_text(path, _dump_frontmatter(frontmatter, body))
                    if owner not in report["updated"]:
                        report["updated"].append(owner)
                except Exception as exc:  # noqa: BLE001 - writing one page is best-effort
                    logger.warning("llm_wiki: contradiction write failed for {}: {}", owner, exc)
                    report["errors"].append(f"{owner}: {exc}")
    logger.debug(
        "llm_wiki: contradiction pass done findings={} updated={} errors={}",
        len(report["findings"]),
        len(report["updated"]),
        len(report["errors"]),
    )
    return report
