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


def search_wiki(keyword: str, tenant: str | None = None) -> list:
    """
    Search all .md files in the wiki by keyword.

    Args:
        keyword: Search keyword

    Returns:
        list: List of matches, each item being {"file": relative path, "matches": number of matching lines}
    """
    wiki_root = get_wiki_path(tenant)
    results = []

    if not wiki_root.exists():
        logger.warning(f"Wiki directory does not exist: {wiki_root}")
        return results

    pattern = os.path.join(str(wiki_root), "**", "*.md")
    for fpath in glob.glob(pattern, recursive=True):
        if is_code_wiki_tree(Path(fpath), wiki_root=wiki_root):
            continue
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            if keyword.lower() in content.lower():
                rel_path = os.path.relpath(fpath, str(wiki_root))
                match_count = content.lower().count(keyword.lower())
                results.append({"file": rel_path, "matches": match_count})
        except Exception as e:
            logger.warning(f"Failed to read {fpath}: {e}")

    results.sort(key=lambda x: x["matches"], reverse=True)
    return results


def _mermaid_issues(rel_path: str, content: str) -> list[dict]:
    """Static Mermaid checks: fence balance, node cap, unquoted slash labels."""
    issues: list[dict] = []
    max_nodes = int(SKILLS_TOOLING["code_wiki_export_max_diagram_nodes"])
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


def lint_wiki(tenant: str | None = None) -> dict:
    """
    Run a health check on the wiki.

    Returns:
        dict: Check results, containing the various issue categories
    """
    wiki_root = get_wiki_path(tenant)
    report = {
        "orphan_pages": [],
        "broken_links": [],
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
        return report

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
                else:
                    report["frontmatter_issues"].append(
                        {"file": rel_path, "missing_fields": required}
                    )

            lines = content.split("\n")
            if len(lines) > 200:
                report["large_pages"].append({"file": rel_path, "lines": len(lines)})

            for issue in _mermaid_issues(rel_path, content):
                report["mermaid_issues"].append(issue)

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

    return report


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
