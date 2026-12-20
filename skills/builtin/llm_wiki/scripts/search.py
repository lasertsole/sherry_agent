"""
llm_wiki search: Wiki search and health check
"""

import os
import re
import glob
import sqlite3
import importlib.util
import sys
from pathlib import Path
from typing import Literal
from collections import defaultdict
from loguru import logger
from config.features import SKILLS_TOOLING

# Dynamically load the core module
_scripts_dir = Path(__file__).resolve().parent
_core_spec = importlib.util.spec_from_file_location("wiki_core", str(_scripts_dir / "core.py"))
_core = importlib.util.module_from_spec(_core_spec)
_registered = sys.modules.setdefault("wiki_core", _core)
if _registered is not _core:
    _core = _registered
else:
    _core_spec.loader.exec_module(_core)
get_wiki_path = _core.get_wiki_path
is_code_wiki_tree = _core.is_code_wiki_tree
WIKI_STRUCTURE = _core.WIKI_STRUCTURE

# The graph layer is optional from lint's point of view: a failure degrades the
# appended graph section, never the ten checks above it.
_graph_spec = importlib.util.spec_from_file_location("wiki_graph", str(_scripts_dir / "graph.py"))
_graph = importlib.util.module_from_spec(_graph_spec)
_registered_graph = sys.modules.setdefault("wiki_graph", _graph)
if _registered_graph is not _graph:
    _graph = _registered_graph
else:
    _graph_spec.loader.exec_module(_graph)
_graph_query_spec = importlib.util.spec_from_file_location(
    "wiki_graph_query", str(_scripts_dir / "graph_query.py")
)
_graph_query = importlib.util.module_from_spec(_graph_query_spec)
_registered_query = sys.modules.setdefault("wiki_graph_query", _graph_query)
if _registered_query is not _graph_query:
    _graph_query = _registered_query
else:
    _graph_query_spec.loader.exec_module(_graph_query)
_maint_spec = importlib.util.spec_from_file_location(
    "wiki_maintenance", str(_scripts_dir / "maintenance.py")
)
_maint = importlib.util.module_from_spec(_maint_spec)
_registered_maint = sys.modules.setdefault("wiki_maintenance", _maint)
if _registered_maint is not _maint:
    _maint = _registered_maint
else:
    _maint_spec.loader.exec_module(_maint)


def search_wiki(
    keyword: str,
    *,
    tenant: str | None = None,
    type: str | None = None,
    tag: str | None = None,
    confidence: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """Grep the wiki by keyword, then rank/filter using graph hints.

    Graph lookups are best-effort: without a graph the result keeps the
    original grep shape plus zero degree and an empty neighbour list.
    """
    logger.debug("llm_wiki: search keyword={} type={} tag={} limit={}", keyword, type, tag, limit)
    try:
        wiki_root = get_wiki_path(tenant)
    except Exception as exc:  # noqa: BLE001 - search degrades to no results
        logger.warning("Wiki root unavailable for search: {}", exc)
        return []
    results: list[dict] = []

    if not wiki_root.exists():
        logger.warning(f"Wiki directory does not exist: {wiki_root}")
        return results

    degree_map: dict[str, int] = {}
    try:
        degree_map = {
            item.node.name.lower(): item.degree
            for item in _graph_query.god_nodes(10_000, wiki_root=wiki_root, tenant=tenant)
        }
    except Exception as exc:  # noqa: BLE001 - graph ranking is additive
        logger.warning(f"llm_wiki: graph degree unavailable for search: {exc}")

    pattern = os.path.join(str(wiki_root), "**", "*.md")
    for fpath in glob.glob(pattern, recursive=True):
        if is_code_wiki_tree(Path(fpath), wiki_root=wiki_root):
            continue
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            if keyword.lower() not in content.lower():
                continue
            rel_path = os.path.relpath(fpath, str(wiki_root))
            frontmatter, _body = _maint._split_frontmatter(content)
            if type is not None and str(frontmatter.get("type") or "").lower() != type.lower():
                continue
            if tag is not None and tag not in (frontmatter.get("tags") or []):
                continue
            if (
                confidence is not None
                and str(frontmatter.get("confidence") or "").lower() != confidence.lower()
            ):
                continue
            stem = Path(rel_path).stem
            neighbours: list[str] = []
            try:
                explained = _graph_query.explain(stem, wiki_root=wiki_root, tenant=tenant)
                neighbours = [item.node.name for item in explained.neighbors]
            except Exception as exc:  # noqa: BLE001 - neighbours are additive
                logger.warning(f"llm_wiki: neighbours unavailable for {stem}: {exc}")
            results.append(
                {
                    "file": rel_path,
                    "matches": content.lower().count(keyword.lower()),
                    "degree": degree_map.get(stem.lower(), 0),
                    "neighbours": neighbours,
                }
            )
        except Exception as e:
            logger.warning(f"Failed to read {fpath}: {e}")

    results.sort(key=lambda item: (item["matches"], item["degree"]), reverse=True)
    hits = results[:limit]
    logger.debug("llm_wiki: search returned {} hit(s)", len(hits))
    return hits


def _mermaid_issues(rel_path: str, content: str) -> list[dict]:
    """Static Mermaid checks: fence balance, node cap, unquoted slash labels."""
    issues: list[dict] = []
    try:
        max_nodes = int(SKILLS_TOOLING.get("code_wiki_export_max_diagram_nodes", 50))
    except (TypeError, ValueError):
        max_nodes = 50
    lines = content.splitlines()
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped.startswith("````mermaid") or stripped.startswith("```mermaid"):
            fence = "````" if stripped.startswith("````") else "```"
            block: list[str] = []
            index += 1
            closed = False
            while index < len(lines):
                if lines[index].strip().startswith(fence):
                    closed = True
                    break
                block.append(lines[index])
                index += 1
            if not closed:
                issues.append({"file": rel_path, "issue": "unterminated_mermaid_fence"})
            else:
                node_lines = [
                    line for line in block if re.search(r"^\s*[A-Za-z_][\w-]*\s*[\[\(\{]", line)
                ]
                if len(node_lines) > max_nodes:
                    issues.append(
                        {
                            "file": rel_path,
                            "issue": "too_many_nodes",
                            "nodes": len(node_lines),
                            "max": max_nodes,
                        }
                    )
                for line in block:
                    if re.search(r"\w+\[[^\"\]]*/[^\"\]]*\]", line):
                        issues.append(
                            {
                                "file": rel_path,
                                "issue": "unquoted_slash_label",
                                "line": line.strip()[:120],
                            }
                        )
        index += 1
    return issues


def _load_tag_taxonomy(wiki_root: Path) -> set[str]:
    """Read real list items under ``## Tag Taxonomy``; skip prose templates."""
    schema = wiki_root / "SCHEMA.md"
    if not schema.is_file():
        return set()
    tags: set[str] = set()
    in_section = False
    try:
        lines = schema.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            if in_section:
                break
            in_section = stripped[3:].strip().lower() == "tag taxonomy"
            continue
        if not in_section:
            continue
        match = re.match(r"^[-*]\s+(?:\[[ xX]\]\s+)?([A-Za-z0-9_][A-Za-z0-9_/-]*)\b", stripped)
        if match:
            tags.add(match.group(1))
            continue
        backticked = re.match(r"^[-*]\s+`([^`]+)`", stripped)
        if backticked:
            tags.add(backticked.group(1))
    return tags


def _format_lint_report(report: dict, style: Literal["text", "markdown"]) -> str:
    """Render the dict report grouped by severity, high first."""
    severity = {
        "High": ("errors", "broken_links", "frontmatter_issues"),
        "Medium": (
            "tag_audit",
            "crossref_issues",
            "provenance_issues",
            "orphan_pages",
        ),
        "Low": ("large_pages", "stale_pages", "mermaid_issues", "quality_signals"),
    }
    lines: list[str] = []
    for level, keys in severity.items():
        if style == "markdown":
            lines.append(f"## {level}")
        else:
            lines.append(f"[{level}]")
        found = False
        for key in keys:
            items = report.get(key) or []
            if not items:
                continue
            found = True
            lines.append(f"{key}:")
            for item in items:
                if isinstance(item, dict):
                    detail = ", ".join(f"{k}={v}" for k, v in item.items())
                    lines.append(f"- {detail}")
                else:
                    lines.append(f"- {item}")
        if not found:
            lines.append("- none")
        lines.append("")
    return "\n".join(lines).rstrip()


def lint_wiki(
    tenant: str | None = None, format: Literal["dict", "text", "markdown"] = "dict"
) -> dict | str:
    """
    Run a health check on the wiki.

    Returns:
        dict: Check results, containing the various issue categories
    """
    logger.debug("llm_wiki: lint start format={}", format)
    try:
        wiki_root = get_wiki_path(tenant)
    except Exception as exc:  # noqa: BLE001 - lint still returns a valid report
        logger.warning("llm_wiki: lint root unavailable: {}", exc)
        report = {
            "orphan_pages": [],
            "broken_links": [],
            "crossref_issues": [],
            "provenance_issues": [],
            "index_completeness": {"missing_from_index": [], "extra_in_index": []},
            "frontmatter_issues": [],
            "large_pages": [],
            "stale_pages": [],
            "mermaid_issues": [],
            "quality_signals": [],
            "contradictions": [],
            "tag_audit": [],
            "total_pages": 0,
            "errors": [f"wiki root unavailable: {exc}"],
        }
        return report
    report = {
        "orphan_pages": [],
        "broken_links": [],
        "crossref_issues": [],
        "provenance_issues": [],
        "index_completeness": {"missing_from_index": [], "extra_in_index": []},
        "frontmatter_issues": [],
        "large_pages": [],
        "stale_pages": [],
        "mermaid_issues": [],
        "quality_signals": [],
        "contradictions": [],
        "tag_audit": [],
        "total_pages": 0,
        "errors": [],
    }

    if not wiki_root.exists():
        report["errors"].append("Wiki directory does not exist")
        report["graph"] = _graph_report(wiki_root)
        if format == "dict":
            return report
        return _format_lint_report(report, format)

    # Scan all .md files, excluding code_wiki trees
    pattern = os.path.join(str(wiki_root), "**", "*.md")
    page_paths = [
        Path(fpath)
        for fpath in glob.glob(pattern, recursive=True)
        if not is_code_wiki_tree(Path(fpath), wiki_root=wiki_root)
    ]
    all_md_files = []
    for fpath in page_paths:
        rel_path = os.path.relpath(str(fpath), str(wiki_root))
        # Exclude root-level SCHEMA/index/log
        if rel_path in ("SCHEMA.md", "index.md", "log.md"):
            continue
        all_md_files.append(rel_path)

    report["total_pages"] = len(all_md_files)
    taxonomy = _load_tag_taxonomy(wiki_root)

    inbound_links = defaultdict(set)
    outbound_links = defaultdict(set)

    for fpath in page_paths:
        rel_path = os.path.relpath(str(fpath), str(wiki_root))
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()

            # Extract [[wikilinks]]
            links = re.findall(r"\[\[([^\]]+)\]\]", content)
            for link in links:
                target = link.split("|")[0].strip()
                outbound_links[rel_path].add(target)
                inbound_links[target].add(rel_path)

            # Extract inline [text](target) links; graph normalisation skips
            # external URLs, anchors and images (the regex excludes "![...]").
            for match in _graph._INLINE_LINK_RE.finditer(content):
                target = _graph._normalize_link_target(match.group(2))
                if not target:
                    continue
                outbound_links[rel_path].add(target)
                inbound_links[target].add(rel_path)

            # Check frontmatter (skip raw/; raw uses its own frontmatter format)
            root_page = rel_path in ("SCHEMA.md", "index.md", "log.md")
            if not rel_path.startswith("raw") and not root_page:
                required = ["title", "created", "updated", "type", "tags"]
                if content.startswith("---"):
                    parts = content.split("---", 2)
                    if len(parts) >= 3:
                        fm = parts[1]
                        missing = [f for f in required if f not in fm]
                        if missing:
                            report["frontmatter_issues"].append(
                                {"file": rel_path, "missing_fields": missing}
                            )
                        try:
                            parsed_fm, _body = _maint._split_frontmatter(content)
                        except Exception:  # noqa: BLE001 - malformed frontmatter already handled
                            parsed_fm = {}
                        confidence = str(parsed_fm.get("confidence") or "").strip().lower()
                        if confidence == "low":
                            report["quality_signals"].append(
                                {"file": rel_path, "signal": "low_confidence"}
                            )
                        contradictions = parsed_fm.get("contradictions")
                        if contradictions:
                            report["contradictions"].append(
                                {"file": rel_path, "targets": contradictions}
                            )
                        tags = parsed_fm.get("tags")
                        if tags is not None and not isinstance(tags, list):
                            report["tag_audit"].append({"file": rel_path, "issue": "tags_not_list"})
                        elif isinstance(tags, list) and taxonomy:
                            for tag in tags:
                                if str(tag) not in taxonomy:
                                    report["tag_audit"].append(
                                        {
                                            "file": rel_path,
                                            "issue": "tag_not_in_taxonomy",
                                            "tag": str(tag),
                                        }
                                    )
                else:
                    report["frontmatter_issues"].append(
                        {"file": rel_path, "missing_fields": required}
                    )

            lines = content.split("\n")
            if len(lines) > 200:
                report["large_pages"].append({"file": rel_path, "lines": len(lines)})

            for issue in _mermaid_issues(rel_path, content):
                report["mermaid_issues"].append(issue)

            seen_provenance: set[str] = set()
            for match in re.finditer(r"\^\[raw/([^\]]+)\]", content):
                raw_ref = match.group(1)
                if raw_ref in seen_provenance:
                    continue
                seen_provenance.add(raw_ref)
                if not (wiki_root / "raw" / raw_ref).is_file():
                    report["provenance_issues"].append(
                        {"file": rel_path, "target": f"raw/{raw_ref}"}
                    )

        except Exception as e:
            report["errors"].append(f"Failed to process {rel_path}: {e}")

    # Orphan pages: pages with no inbound links (skip raw/)
    for page in all_md_files:
        if page.startswith("raw"):
            continue
        page_name = Path(page).stem
        if page_name not in inbound_links:
            report["orphan_pages"].append(page)

    # Broken links: links pointing to nonexistent pages
    all_page_names = set()
    for p in all_md_files:
        all_page_names.add(Path(p).stem)
    all_page_names.update(["SCHEMA", "index", "log"])

    for src, targets in outbound_links.items():
        for t in targets:
            if t not in all_page_names:
                report["broken_links"].append({"source": src, "target": t})

    for page in all_md_files:
        if page.startswith("raw"):
            continue
        outbound = len(outbound_links.get(page, set()))
        if outbound < 2:
            report["crossref_issues"].append({"file": page, "outbound": outbound})

    try:
        report["index_completeness"] = _maint.check_index_completeness(wiki_root=wiki_root)
    except Exception as exc:  # noqa: BLE001 - maintenance checks are fail-open
        report["errors"].append(f"index_completeness unavailable: {exc}")
    try:
        report["stale_pages"] = _maint.stale_pages(wiki_root=wiki_root)
    except Exception as exc:  # noqa: BLE001 - maintenance checks are fail-open
        report["errors"].append(f"stale_pages unavailable: {exc}")

    # ---- explicit-graph metrics (appended after the original ten checks) ----
    report["graph"] = _graph_report(wiki_root)
    logger.debug(
        "llm_wiki: lint done pages={} broken={} stale={} errors={}",
        report.get("total_pages", 0),
        len(report.get("broken_links", [])),
        len(report.get("stale_pages", [])),
        len(report.get("errors", [])),
    )

    if format == "dict":
        return report
    return _format_lint_report(report, format)


def _graph_report(wiki_root) -> dict:
    """Graph connectivity / confidence / hub metrics; fail-open."""
    try:
        build = _graph.build_wiki_graph(wiki_root=wiki_root)
        stats = _graph.graph_stats(wiki_root=wiki_root)
        if not stats.get("available"):
            return {"available": False, "reason": "graph_not_built", "build": build}
        communities = _graph_query.communities(wiki_root=wiki_root)
        isolated = [community.symbols[0] for community in communities if community.size == 1][:50]
        largest = max((community.size for community in communities), default=0)
        confidence = stats.get("confidence", {})
        total_edges = sum(confidence.values()) or 1
        threshold = float(SKILLS_TOOLING["wiki_lint_low_confidence_ratio"])
        low_confidence_pages: list[dict] = []
        db_path = _graph.get_graph_db_path(wiki_root)
        if db_path.is_file():
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                per_page: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
                for row in conn.execute(
                    "SELECT source_file, confidence, COUNT(*) AS n FROM wiki_edges "
                    "GROUP BY source_file, confidence"
                ):
                    per_page[row["source_file"]][row["confidence"]] += int(row["n"])
                for page, counts in sorted(per_page.items()):
                    page_total = sum(counts.values())
                    inferred = counts.get("INFERRED", 0)
                    if page_total and inferred / page_total >= threshold:
                        low_confidence_pages.append(
                            {
                                "file": page,
                                "inferred": inferred,
                                "total": page_total,
                                "ratio": round(inferred / page_total, 3),
                            }
                        )
            finally:
                conn.close()
        return {
            "available": True,
            "nodes": stats.get("nodes", 0),
            "edges": stats.get("edges", 0),
            "components": len(communities),
            "largest_component": largest,
            "isolated_nodes": isolated,
            "confidence": confidence,
            "inferred_ratio": round(confidence.get("INFERRED", 0) / total_edges, 3),
            "low_confidence_pages": low_confidence_pages,
            "god_nodes": [
                {"name": node.node.name, "degree": node.degree}
                for node in _graph_query.god_nodes(10, wiki_root=wiki_root)
            ],
        }
    except Exception as exc:  # noqa: BLE001 - lint must return a report even when the graph fails
        logger.warning(f"llm_wiki: graph metrics unavailable: {exc}")
        return {"available": False, "error": str(exc)}
