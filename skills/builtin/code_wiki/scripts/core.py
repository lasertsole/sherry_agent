"""
code_wiki core: Wiki path management and document operations.
All paths are computed dynamically from the project root; no hardcoded absolute paths.
"""

import sys
import json
import os
import re
import shutil
import sqlite3
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from loguru import logger

# Dynamically locate the project root (4 levels up from skills/builtin/code_wiki/scripts/)
current_file = Path(__file__).resolve()
project_root: Path = current_file.parents[4]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))


from config.features import SKILLS_TOOLING
from config.path import APP_HOME
from runtime.session.tenant import scoped_root

_LEGACY_SUBDIRS = (SKILLS_TOOLING["code_wiki_subdir"], SKILLS_TOOLING["wiki_subdir"])


def get_wiki_path(tenant: str | None = None) -> Path:
    """Resolve the tenant-scoped code_wiki output root.

    ``default`` keeps the legacy root so existing single-tenant wikis stay
    visible; other tenants get a dedicated child directory.
    """
    override = str(
        SKILLS_TOOLING.get("code_wiki_home") or os.getenv("SHERRY_CODE_WIKI_DIR", "")
    ).strip()
    base = Path(override).expanduser().resolve() if override else APP_HOME / "wikis" / "code-wiki"
    return scoped_root(base, tenant)


def migrate_legacy_code_wiki() -> dict:
    """Move state-marked legacy code_wiki directories under the new root."""
    result = {"moved": [], "conflicts": [], "skipped": []}
    new_root = get_wiki_path()
    for subdir in _LEGACY_SUBDIRS:
        legacy_root = project_root / "src" / "data" / subdir
        if not legacy_root.is_dir():
            continue
        for child in sorted(legacy_root.iterdir()):
            if not child.is_dir() or not (child / ".codewiki-state.json").is_file():
                continue
            target = new_root / child.name
            if target.exists():
                result["conflicts"].append(str(child))
                continue
            try:
                new_root.mkdir(parents=True, exist_ok=True)
                shutil.move(str(child), str(target))
                result["moved"].append(str(target))
            except Exception as exc:  # noqa: BLE001 - migration is best-effort
                result["skipped"].append(f"{child}: {exc}")
    return result


def get_repo_wiki_path(repo_name: str, tenant: str | None = None) -> Path:
    """
    Get the wiki documentation directory for the given repository.

    Args:
        repo_name: Repository name

    Returns:
        Path: Path object for that repository's wiki directory
    """
    return get_wiki_path(tenant) / repo_name


def get_modules_dir(repo_name: str, tenant: str | None = None) -> Path:
    """Get the modules/ subdirectory for the given repository."""
    return get_repo_wiki_path(repo_name, tenant) / "modules"


def get_diagrams_dir(repo_name: str, tenant: str | None = None) -> Path:
    """Get the diagrams/ subdirectory for the given repository."""
    return get_repo_wiki_path(repo_name, tenant) / "diagrams"


def init_repo_wiki(repo_name: str, tenant: str | None = None) -> dict:
    """
    Initialize the wiki documentation directory structure for a repository.

    Args:
        repo_name: Repository name

    Returns:
        dict: Creation result, containing created_dirs, created_files, errors
    """
    migrate_legacy_code_wiki()
    result = {"created_dirs": [], "created_files": [], "errors": []}

    try:
        repo_dir = get_repo_wiki_path(repo_name, tenant)
        modules_dir = repo_dir / "modules"
        diagrams_dir = repo_dir / "diagrams"

        repo_dir.mkdir(parents=True, exist_ok=True)
        result["created_dirs"].append(str(repo_dir))

        modules_dir.mkdir(exist_ok=True)
        result["created_dirs"].append(str(modules_dir))

        diagrams_dir.mkdir(exist_ok=True)
        result["created_dirs"].append(str(diagrams_dir))

        logger.debug(f"code_wiki initialized for '{repo_name}' at: {repo_dir}")

    except Exception as e:
        logger.exception(f"code_wiki init failed for '{repo_name}': {e}")
        result["errors"].append(str(e))

    return result


def list_modules(repo_name: str, tenant: str | None = None) -> list[dict]:
    """
    List the generated module documents for the given repository.

    Args:
        repo_name: Repository name

    Returns:
        list[dict]: List of module documents, each with name and path
    """
    modules_dir = get_modules_dir(repo_name, tenant)
    if not modules_dir.exists():
        return []

    results = []
    for f in sorted(modules_dir.iterdir()):
        if f.suffix == ".md":
            results.append({"name": f.stem, "path": str(f)})
    return results


def repo_wiki_exists(repo_name: str, tenant: str | None = None) -> bool:
    """Check whether the wiki docs for the given repository have been initialized."""
    return get_repo_wiki_path(repo_name, tenant).exists()


def read_doc(repo_name: str, filename: str, tenant: str | None = None) -> str | None:
    """
    Read a document from the given repository's wiki.

    Args:
        repo_name: Repository name
        filename: File name (e.g. "README.md", "architecture.md", "modules/core.md")

    Returns:
        str | None: File content, or None if the file does not exist
    """
    path = get_repo_wiki_path(repo_name, tenant) / filename
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


def write_doc(repo_name: str, filename: str, content: str, tenant: str | None = None) -> Path:
    """
    Write a document into the given repository's wiki.

    Args:
        repo_name: Repository name
        filename: File name (e.g. "README.md", "modules/core.md")
        content: File content

    Returns:
        Path: Path of the written file
    """
    path = get_repo_wiki_path(repo_name, tenant) / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    logger.debug(f"Written: {path}")
    return path


def get_structure(tenant: str | None = None) -> dict:
    """
    Return the code_wiki documentation directory structure definition.

    Returns:
        dict: Directory structure
    """
    return {
        "wiki_root": str(get_wiki_path(tenant)),
        "structure": {
            "<repo_name>/": {
                "README.md": "Project overview + module map",
                "architecture.md": "System architecture + Mermaid flowchart",
                "getting-started.md": "Setup, first run, workflows",
                "modules/": {"<module>.md": "Per-module deep-dive"},
                "diagrams/": {
                    "class-diagram.md": "Mermaid class diagram",
                    "sequences.md": "Mermaid sequence diagram",
                },
            }
        },
    }


def print_structure() -> str:
    """Output the directory structure as JSON."""
    return json.dumps(get_structure(), ensure_ascii=False, indent=2)


# ============================================================
# Deterministic export from a code_intel SQLite index (no LLM)
# ============================================================

_EXPORT_LANGUAGES = {"python", "typescript", "tsx", "javascript", "jsx", "rust", "go"}
_EDGE_SPECS = (
    ("call_edges", "caller_id", "callee_id", "calls"),
    ("import_edges", "importer_id", "imported_id", "imports"),
    ("inherit_edges", "child_id", "parent_id", "inherits"),
    ("mixin_edges", "host_id", "mixin_id", "mixes_in"),
)


def _slug(text: str, fallback: str = "module") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or fallback


def _mermaid_id(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_]", "_", value) or "node"


_SYMBOL_COLUMNS = "id, name, kind, file_path, line_start, language"
_TOP_DIR_SQL = "substr(file_path, 1, instr(file_path || '/', '/') - 1)"
#: The deterministic wiki documents first-party source, not the test suite or
#: vendored copies: on this repo tests are ~59% of indexed symbols and would
#: dominate every module. The filter is skipped when it would leave nothing.
_WIKI_SCOPE_SQL = (
    "file_path NOT LIKE 'tests/%' AND file_path NOT LIKE '%/tests/%' "
    "AND file_path NOT LIKE 'vendor/%' AND file_path NOT LIKE '%/vendor/%' "
    "AND file_path NOT LIKE '%/__tests__/%' AND file_path NOT LIKE '%/test_%.py' "
    "AND file_path NOT LIKE '%_test.py' AND file_path NOT LIKE '%.test.%' "
    "AND file_path NOT LIKE '%.spec.%'"
)


def _sample_symbols(conn: sqlite3.Connection, max_symbols: int, where: str) -> list[dict]:
    """Sample every top-level directory instead of taking the first N ids.

    ``ORDER BY id LIMIT N`` is biased toward whatever the indexer walked first
    (alphabetical: agent/, client/), which silently drops whole subsystems from
    a large repository. Give each top-level directory a base quota, then fill
    the remaining slots from the largest directories.
    """
    counts = {
        str(row["top_dir"]): int(row["n"])
        for row in conn.execute(
            f"SELECT {_TOP_DIR_SQL} AS top_dir, COUNT(*) AS n FROM symbols{where} GROUP BY top_dir"
        )
    }
    if not counts:
        return []
    base = max(1, max_symbols // len(counts))
    quota = {name: min(count, base) for name, count in counts.items()}
    remaining = max_symbols - sum(quota.values())
    order = sorted(counts, key=lambda name: (-counts[name], name))
    while remaining > 0:
        progressed = False
        for name in order:
            if remaining <= 0:
                break
            if quota[name] < counts[name]:
                quota[name] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    scoped = where.replace(" WHERE ", " AND ", 1) if where else ""
    selected: list[dict] = []
    for name in sorted(quota):
        rows = conn.execute(
            f"SELECT {_SYMBOL_COLUMNS} FROM symbols WHERE {_TOP_DIR_SQL} = ?{scoped} "
            "ORDER BY id LIMIT ?",
            (name, quota[name]),
        )
        selected.extend(dict(row) for row in rows)
    selected.sort(key=lambda symbol: int(symbol["id"]))
    return selected[:max_symbols]


def _load_index(db_path: Path) -> dict | None:
    """Read symbols + resolved edges from a code_intel SQLite DB."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if "symbols" not in tables:
            return None
        all_symbols, all_files = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT file_path) FROM symbols"
        ).fetchone()
        scoped_symbols, scoped_files = conn.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT file_path) FROM symbols WHERE {_WIKI_SCOPE_SQL}"
        ).fetchone()
        if int(scoped_symbols):
            where = f" WHERE {_WIKI_SCOPE_SQL}"
            total_symbols, total_files = int(scoped_symbols), int(scoped_files)
        else:
            where = ""
            total_symbols, total_files = int(all_symbols), int(all_files)
        excluded_symbols = int(all_symbols) - total_symbols
        max_symbols = int(SKILLS_TOOLING["code_wiki_export_max_symbols"])
        symbols_capped = total_symbols > max_symbols
        if symbols_capped:
            symbols = _sample_symbols(conn, max_symbols, where)
        else:
            symbols = [
                dict(row)
                for row in conn.execute(
                    f"SELECT {_SYMBOL_COLUMNS} FROM symbols{where} ORDER BY id LIMIT ?",
                    (max_symbols,),
                )
            ]
        if not symbols:
            return None
        edges: list[tuple[int, int, str]] = []
        for table, src, dst, label in _EDGE_SPECS:
            if table not in tables:
                continue
            for row in conn.execute(
                f"SELECT {src} AS s, {dst} AS d FROM {table} WHERE {dst} IS NOT NULL"  # noqa: S608
            ):
                edges.append((int(row["s"]), int(row["d"]), label))
        inherits: list[tuple[str, str]] = []
        if "inherit_edges" in tables:
            inherits = [
                (row["child"], row["parent"])
                for row in conn.execute(
                    "SELECT c.name AS child, p.name AS parent FROM inherit_edges e "
                    "JOIN symbols c ON c.id = e.child_id "
                    "JOIN symbols p ON p.id = e.parent_id ORDER BY e.id"
                )
            ]
        mixins: list[tuple[str, str]] = []
        if "mixin_edges" in tables:
            mixins = [
                (row["host"], row["mixin"])
                for row in conn.execute(
                    "SELECT h.name AS host, m.name AS mixin FROM mixin_edges e "
                    "JOIN symbols h ON h.id = e.host_id "
                    "JOIN symbols m ON m.id = e.mixin_id ORDER BY e.id"
                )
            ]
        return {
            "symbols": symbols,
            "edges": edges,
            "inherits": inherits,
            "mixins": mixins,
            "total_symbols": total_symbols,
            "total_files": total_files,
            "symbols_capped": symbols_capped,
            "excluded_symbols": excluded_symbols,
        }
    finally:
        conn.close()


def _top_dir(file_path: str) -> str:
    idx = file_path.find("/")
    return file_path[:idx] if idx > 0 else "(root)"


def _two_dir(file_path: str) -> str:
    parts = file_path.split("/")
    if len(parts) >= 3:
        return "/".join(parts[:2])
    return _top_dir(file_path)


def _group_by_directory(symbols: list[dict], max_modules: int) -> list[tuple[str, list[int]]]:
    """Group symbols by directory path for human-readable module names."""
    threshold = max(5, len(symbols) // max_modules)
    top_groups: dict[str, list[int]] = {}
    for symbol in symbols:
        key = _top_dir(symbol["file_path"])
        top_groups.setdefault(key, []).append(int(symbol["id"]))

    by_id = {int(symbol["id"]): symbol for symbol in symbols}
    modules: list[tuple[str, list[int]]] = []
    misc: list[int] = []
    for top, ids in sorted(top_groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(ids) > threshold:
            sub_groups: dict[str, list[int]] = {}
            for sid in ids:
                symbol = by_id[sid]
                key = _two_dir(symbol["file_path"])
                sub_groups.setdefault(key, []).append(sid)
            for sub, sub_ids in sorted(sub_groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
                if len(sub_ids) < 3:
                    misc.extend(sub_ids)
                else:
                    modules.append((_slug(sub.replace("/", "-"), "module"), sub_ids))
        elif len(ids) < 3:
            misc.extend(ids)
        else:
            modules.append((_slug(top, "module"), ids))

    if misc:
        modules.append(("misc", sorted(misc)))

    if len(modules) > max_modules:
        modules.sort(key=lambda kv: (-len(kv[1]), kv[0]))
        kept = modules[: max_modules - 1]
        merged_misc = []
        for _name, ids in modules[max_modules - 1 :]:
            merged_misc.extend(ids)
        kept.append(("misc", sorted(merged_misc)))
        modules = kept

    modules.sort(key=lambda kv: (-len(kv[1]), kv[0]))
    return modules


def _extract_manifest(repo_path: str) -> dict:
    """Extract tech stack and entry-point commands from manifest files."""
    root = Path(repo_path) if repo_path else Path(".")
    manifest: dict = {"languages": [], "entry_points": [], "commands": [], "dependencies": []}
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        manifest["languages"].append("Python")
        manifest["commands"].append("`uv run python -m server` — start backend")
        manifest["commands"].append("`uv run pytest tests/ -q` — run tests")
    package_json = root / "client" / "package.json"
    if package_json.is_file():
        manifest["languages"].append("TypeScript")
        try:
            data = json.loads(package_json.read_text(encoding="utf-8"))
            deps = data.get("dependencies", {})
            if "nuxt" in deps:
                manifest["dependencies"].append("Nuxt")
            if "vue" in deps:
                manifest["dependencies"].append("Vue")
            if "tauri" in str(data.get("devDependencies", {})):
                manifest["dependencies"].append("Tauri")
        except Exception:  # noqa: BLE001 - malformed manifest is non-fatal
            pass
        manifest["commands"].append("`cd client && pnpm dev` — start frontend dev server")
        manifest["commands"].append("`cd client && pnpm test` — run frontend tests")
    if (root / "Dockerfile").is_file():
        manifest["dependencies"].append("Docker")
    return manifest


def _page_frontmatter(
    *,
    title: str,
    page_type: str,
    date: str,
    tags: list[str],
    sources: list[str],
    source_sha: str,
    index_truncated: bool,
) -> str:
    """Render YAML frontmatter matching the llm_wiki page contract."""
    tag_list = ", ".join(json.dumps(tag, ensure_ascii=False) for tag in tags)
    source_list = ", ".join(json.dumps(source, ensure_ascii=False) for source in sources)
    lines = [
        "---",
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"type: {page_type}",
        f"created: {date}",
        f"updated: {date}",
        f"tags: [{tag_list}]",
        f"sources: [{source_list}]",
        f"source_sha: {json.dumps(source_sha, ensure_ascii=False)}",
        f"index_truncated: {'true' if index_truncated else 'false'}",
        "---",
        "",
    ]
    return "\n".join(lines) + "\n"


def _module_sources(members: list[int], by_id: dict[int, dict]) -> list[str]:
    """Return the sorted source files referenced by a module's members."""
    return sorted({str(by_id[node]["file_path"]) for node in members})


def _source_metadata(db_path: Path) -> tuple[str, str]:
    """Infer the source tree path and git SHA for the indexed repository."""
    parent = db_path.parent
    source_path = parent.parent if parent.name in {"codeintel", ".codeintel"} else parent
    try:
        resolved = str(source_path.resolve())
    except OSError:
        resolved = str(source_path)
    sha = "uncommitted"
    try:
        result = subprocess.run(  # noqa: S603 - fixed git binary, list argv
            ["git", "-C", resolved, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            sha = result.stdout.strip()
    except Exception:  # noqa: BLE001 - git metadata is best-effort
        pass
    return resolved, sha


def _write_index(
    repo_name: str,
    *,
    modules: list[tuple[str, list[int]]],
    by_id: dict[int, dict],
    degree: Counter[int],
    generated_at: str,
    source_sha: str,
    index_truncated: bool = False,
    tenant: str | None = None,
) -> Path:
    date = generated_at[:10]
    lines = [
        f"# {repo_name} — Index",
        "",
        "## Overview",
        "",
        "- [[README]] — Project overview, tech stack and directory map",
        "- [[getting-started]] — Setup and commands",
        "- [[architecture]] — Architecture and module dependency graph",
        "- [[class-diagram]] — Class diagram",
        "- [[sequences]] — Sequence diagrams",
        "",
        "## Modules",
        "",
    ]
    for name, members in modules:
        top = sorted(members, key=lambda node: (-degree[node], by_id[node]["name"]))[:3]
        key_syms = ", ".join(f"`{by_id[node]['name']}`" for node in top)
        suffix = (
            f" — {len(members)} symbols ({key_syms})" if key_syms else f" — {len(members)} symbols"
        )
        lines.append(f"- [[{name}]]{suffix}")
    lines.append("")
    frontmatter = _page_frontmatter(
        title=f"{repo_name} — Index",
        page_type="index",
        date=date,
        tags=["index"],
        sources=[],
        source_sha=source_sha,
        index_truncated=index_truncated,
    )
    return write_doc(repo_name, "index.md", frontmatter + "\n".join(lines), tenant)


def _append_log(
    repo_name: str,
    *,
    generated_at: str,
    source_sha: str,
    module_count: int,
    symbol_count: int,
    index_truncated: bool = False,
    tenant: str | None = None,
) -> Path:
    date = generated_at[:10]
    existing = read_doc(repo_name, "log.md", tenant)
    if existing is None:
        existing = f"# {repo_name} Export Log\n\n"
    entry = (
        f"## [{date}] export — {repo_name}\n\n"
        f"- generated_at: {generated_at}\n"
        f"- source_sha: {source_sha}\n"
        f"- modules: {module_count}\n"
        f"- symbols: {symbol_count}\n"
        f"- index_truncated: {str(index_truncated).lower()}\n\n"
    )
    return write_doc(repo_name, "log.md", existing.rstrip() + "\n\n" + entry, tenant)


def _write_schema(repo_name: str, tenant: str | None = None) -> Path:
    date = datetime.now(UTC).date().isoformat()
    lines = [
        f"# {repo_name} Wiki Schema",
        "",
        "This directory is a deterministic code_wiki export plus optional LLM prose.",
        "",
        "## Pages",
        "",
        "- Overview: `README.md`, `getting-started.md`",
        "- Architecture: `architecture.md`",
        "- Modules: `modules/<module>.md`",
        "- Diagrams: `diagrams/class-diagram.md`, `diagrams/sequences.md`",
        "",
        "## Frontmatter",
        "",
        "Pages carry `title`, `type`, `created`, `updated`, `tags`, `sources`,",
        "`source_sha`, and `index_truncated`.",
        "",
        "## Link Syntax",
        "",
        "Use double-bracket wikilinks between exported pages.",
        "",
    ]
    frontmatter = _page_frontmatter(
        title=f"{repo_name} Wiki Schema",
        page_type="schema",
        date=date,
        tags=["schema"],
        sources=[],
        source_sha="",
        index_truncated=False,
    )
    return write_doc(repo_name, "SCHEMA.md", frontmatter + "\n".join(lines), tenant)


def _build_readme(
    repo_name,
    repo_path,
    index,
    symbols,
    modules,
    degree,
    by_id,
    generated_at,
    index_truncated,
    source_sha,
) -> str:
    date = generated_at[:10]
    languages = sorted({str(s["language"]) for s in symbols})
    manifest = _extract_manifest(repo_path)
    lines = [f"# {repo_name}", ""]
    if manifest["languages"] or manifest["dependencies"]:
        lines += ["## Tech Stack", ""]
        if manifest["languages"]:
            lines.append(f"- Languages: {', '.join(manifest['languages'])}")
        if manifest["dependencies"]:
            lines.append(f"- Frameworks: {', '.join(manifest['dependencies'])}")
        lines.append("")
    if manifest["commands"]:
        lines += ["## Quick Start", ""]
        for cmd in manifest["commands"]:
            lines.append(f"- {cmd}")
        lines.append("")
    lines += ["## Index Summary", ""]
    shown_files = len({s["file_path"] for s in symbols})
    if index["symbols_capped"]:
        lines.append(f"- Symbols: {len(symbols)} of {index['total_symbols']} (sampled)")
    else:
        lines.append(f"- Symbols: {len(symbols)}")
    lines.append(f"- Files: {shown_files}")
    lines.append(f"- Languages: {', '.join(languages)}")
    if index["excluded_symbols"]:
        lines.append(f"- Excluded (tests/vendor): {index['excluded_symbols']} symbols")
    if index_truncated:
        lines.append("- **WARNING: Index build was truncated; coverage may be incomplete.**")
    lines.append("")
    # Directory structure
    lines += ["## Directory Structure", ""]
    dir_counts: Counter[str] = Counter()
    dir_files: dict[str, set[str]] = {}
    for s in symbols:
        d = _top_dir(s["file_path"])
        dir_counts[d] += 1
        dir_files.setdefault(d, set()).add(s["file_path"])
    lines += ["| Directory | Symbols | Files |", "| --- | --- | --- |"]
    for d in sorted(dir_counts, key=lambda k: (-dir_counts[k], k)):
        lines.append(f"| `{d}/` | {dir_counts[d]} | {len(dir_files[d])} |")
    lines.append("")
    # Hub symbols
    god = sorted(by_id, key=lambda n: (-degree[n], by_id[n]["name"]))[:10]
    if god:
        lines += [
            "## Hub Symbols",
            "",
            "| Symbol | Kind | File | Degree |",
            "| --- | --- | --- | --- |",
        ]
        for node in god:
            s = by_id[node]
            lines.append(f"| `{s['name']}` | {s['kind']} | `{s['file_path']}` | {degree[node]} |")
        lines.append("")
    # Modules
    lines += ["## Modules", "", "| Module | Symbols | Key symbols |", "| --- | --- | --- |"]
    for name, members in modules:
        top = sorted(members, key=lambda n: (-degree[n], by_id[n]["name"]))[:3]
        key_syms = ", ".join(f"`{by_id[n]['name']}`" for n in top)
        lines.append(f"| [{name}](modules/{name}.md) | {len(members)} | {key_syms} |")
    lines.append("")
    lines += [
        "See [[architecture]] for the dependency diagram and [[getting-started]] for setup.",
        "",
    ]
    fm = _page_frontmatter(
        title=f"{repo_name} — Overview",
        page_type="overview",
        date=date,
        tags=["overview"],
        sources=[],
        source_sha=source_sha,
        index_truncated=index_truncated,
    )
    return fm + "\n".join(lines) + "\n"


def _build_architecture(
    modules, edges, module_of, by_id, degree, date, source_sha, index_truncated
) -> str:
    dep_counts: Counter[tuple[str, str]] = Counter()
    for src, dst, _label in edges:
        ms = module_of.get(src)
        md = module_of.get(dst)
        if ms and md and ms != md:
            dep_counts[(ms, md)] += 1
    module_names = [name for name, _ in modules]
    lines = [
        "# Architecture",
        "",
        "Module-level dependency graph (import/call edges > 5).",
        "",
        "```mermaid",
        "flowchart TD",
    ]
    for name in module_names:
        lines.append(f'  {_mermaid_id(name)}["{name}"]')
    for (src_mod, dst_mod), count in sorted(dep_counts.items()):
        if count >= 5:
            lines.append(f"  {_mermaid_id(src_mod)} -->|{count}| {_mermaid_id(dst_mod)}")
    lines += ["```", "", "## Module pages", ""]
    for name in module_names:
        lines.append(f"- [[{name}]]")
    lines += ["", "See [[README]] · [[class-diagram]] · [[getting-started]].", ""]
    fm = _page_frontmatter(
        title="Architecture",
        page_type="architecture",
        date=date,
        tags=["architecture"],
        sources=[],
        source_sha=source_sha,
        index_truncated=index_truncated,
    )
    return fm + "\n".join(lines) + "\n"


def _build_module_page(
    name, members, edges, module_of, degree, by_id, date, source_sha, index_truncated, sibling
) -> str:
    files = sorted({by_id[n]["file_path"] for n in members})
    classes = sorted({by_id[n]["name"] for n in members if by_id[n]["kind"] == "class"})
    lines = [
        f"# Module: {name}",
        "",
        f"Related: [[README]] · [[architecture]] · [[getting-started]] · [[{sibling}]]",
        "",
        f"**{len(members)} symbol(s)** across **{len(files)} file(s)**.",
        "",
    ]
    top = sorted(members, key=lambda n: (-degree[n], by_id[n]["name"]))[:10]
    if top:
        lines += [
            "## Key Symbols",
            "",
            "| Symbol | Kind | File | Degree |",
            "| --- | --- | --- | --- |",
        ]
        for node in top:
            s = by_id[node]
            lines.append(f"| `{s['name']}` | {s['kind']} | `{s['file_path']}` | {degree[node]} |")
        lines.append("")
    if classes:
        lines += ["## Classes", ""]
        for cls in classes[:15]:
            lines.append(f"- `{cls}`")
        lines.append("")
    lines += ["## Files", ""]
    file_groups: dict[str, list[str]] = {}
    for fpath in files:
        subdir = "/".join(fpath.split("/")[:-1]) or "(root)"
        file_groups.setdefault(subdir, []).append(fpath.split("/")[-1])
    for subdir in sorted(file_groups):
        lines.append(f"**{subdir}/** ({len(file_groups[subdir])} files)")
        for fname in sorted(file_groups[subdir])[:10]:
            lines.append(f"- `{fname}`")
        if len(file_groups[subdir]) > 10:
            lines.append(f"- ... and {len(file_groups[subdir]) - 10} more")
        lines.append("")
    inbound: set[str] = set()
    outbound: set[str] = set()
    for src, dst, _label in edges:
        ms = module_of.get(src)
        md = module_of.get(dst)
        if ms == name and md and md != name:
            outbound.add(md)
        if md == name and ms and ms != name:
            inbound.add(ms)
    if inbound or outbound:
        lines += ["## Dependencies", ""]
        if outbound:
            lines.append(f"**Depends on**: {', '.join(sorted(outbound))}")
        if inbound:
            lines.append(f"**Depended by**: {', '.join(sorted(inbound))}")
        lines.append("")
    fm = _page_frontmatter(
        title=f"Module: {name}",
        page_type="module",
        date=date,
        tags=["module"],
        sources=_module_sources(members, by_id),
        source_sha=source_sha,
        index_truncated=index_truncated,
    )
    return fm + "\n".join(lines) + "\n"


def _build_class_diagram(
    inherits, mixins, scoped_names, degree, by_id, edge_cap, date, source_sha, index_truncated
) -> str:
    name_to_file: dict[str, str] = {
        s["name"]: s["file_path"] for s in by_id.values() if s["kind"] == "class"
    }
    seen_pairs: set[tuple[str, str]] = set()
    filtered_inherits = []
    for child, parent in inherits:
        if child in scoped_names and parent in scoped_names and (child, parent) not in seen_pairs:
            seen_pairs.add((child, parent))
            filtered_inherits.append((child, parent))
    filtered_mixins = []
    for host, mixin in mixins:
        if host in scoped_names and mixin in scoped_names and (host, mixin) not in seen_pairs:
            seen_pairs.add((host, mixin))
            filtered_mixins.append((host, mixin))
    all_classes: set[str] = set()
    for child, parent in filtered_inherits:
        all_classes.update([child, parent])
    for host, mixin in filtered_mixins:
        all_classes.update([host, mixin])
    drawn = 0
    lines = ["# Class Diagram", "", "```mermaid", "classDiagram"]
    for cls in sorted(all_classes)[:edge_cap]:
        fpath = name_to_file.get(cls, "?")
        lines.append(f"  class {_mermaid_id(cls)}")
        lines.append(f"  %% {cls}: {fpath}")
    for child, parent in filtered_inherits:
        if drawn >= edge_cap:
            break
        lines.append(f"  {_mermaid_id(parent)} <|-- {_mermaid_id(child)}")
        drawn += 1
    for host, mixin in filtered_mixins:
        if drawn >= edge_cap:
            break
        lines.append(f"  {_mermaid_id(mixin)} <|.. {_mermaid_id(host)}")
        drawn += 1
    lines.append("```")
    if drawn == 0:
        lines = [
            "# Class Diagram",
            "",
            "No resolved inheritance or mixin edges among indexed symbols.",
        ]
    lines += ["", "Related: [[architecture]] · [[README]] · [[getting-started]].", ""]
    fm = _page_frontmatter(
        title="Class Diagram",
        page_type="diagram",
        date=date,
        tags=["diagram"],
        sources=[],
        source_sha=source_sha,
        index_truncated=index_truncated,
    )
    return fm + "\n".join(lines) + "\n"


def _build_getting_started(repo_path, date, source_sha, index_truncated) -> str:
    manifest = _extract_manifest(repo_path)
    lines = ["# Getting Started", ""]
    if manifest["commands"]:
        lines += ["## Commands", ""]
        for cmd in manifest["commands"]:
            lines.append(f"- {cmd}")
        lines.append("")
    root = Path(repo_path) if repo_path else Path(".")
    env_example = root / ".env.example"
    if env_example.is_file():
        lines += [
            "## Environment",
            "",
            "Copy `.env.example` to `.env` and fill in the values.",
            "",
        ]
    else:
        lines += [
            "## Environment",
            "",
            "No `.env.example` found. Check the project README for required env vars.",
            "",
        ]
    lines += ["See [[README]] for the tech stack and directory structure.", ""]
    fm = _page_frontmatter(
        title="Getting Started",
        page_type="getting-started",
        date=date,
        tags=["getting-started"],
        sources=[],
        source_sha=source_sha,
        index_truncated=index_truncated,
    )
    return fm + "\n".join(lines) + "\n"


def export_wiki_from_index(
    repo_name: str,
    db_path: str,
    *,
    index_truncated: bool = False,
    tenant: str | None = None,
) -> dict:
    """Export a deterministic markdown wiki from a code_intel SQLite index.

    This is the zero-LLM path: README / architecture / per-module docs / class
    diagram come straight from the symbol and edge tables. ``sequences.md`` is
    left to the LLM-driven path (runtime call flow is not in an AST). When the
    index is missing, empty, or only holds unsupported languages, the caller
    receives ``{"fallback": True, "reason": ...}`` and should use the existing
    LLM-driven procedure.

    ``index_truncated`` carries ``CodeIndexer.index_directory(...).truncated``:
    the indexer stops at its time/file budget, and this file cannot detect that
    on its own. The wiki labels the run partial so a timeout is never mistaken
    for full repo coverage.
    """
    migrate_legacy_code_wiki()
    path = Path(db_path)
    if not path.is_file():
        return {"fallback": True, "reason": "index_not_found", "db_path": str(path)}
    index = _load_index(path)
    if index is None:
        return {"fallback": True, "reason": "empty_index", "db_path": str(path)}
    symbols = index["symbols"]
    languages = {str(symbol["language"]) for symbol in symbols}
    if not languages & _EXPORT_LANGUAGES:
        return {
            "fallback": True,
            "reason": "unsupported_language",
            "languages": sorted(languages),
        }

    source_path, source_sha = _source_metadata(path)
    by_id = {int(symbol["id"]): symbol for symbol in symbols}
    degree: Counter[int] = Counter()
    for src, dst, _label in index["edges"]:
        if src in by_id and dst in by_id and src != dst:
            degree[src] += 1
            degree[dst] += 1

    max_modules = int(SKILLS_TOOLING["code_wiki_export_max_modules"])
    modules = _group_by_directory(symbols, max_modules)
    module_of: dict[int, str] = {}
    for name, members in modules:
        for node in members:
            module_of[node] = name

    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    date = generated_at[:10]
    scoped_names = {s["name"] for s in symbols}
    files: list[str] = []
    module_names = [name for name, _ in modules]

    def _write(target_repo: str, filename: str, content: str) -> Path:
        return write_doc(target_repo, filename, content, tenant)

    files.append(
        str(
            _write(
                repo_name,
                "README.md",
                _build_readme(
                    repo_name,
                    source_path,
                    index,
                    symbols,
                    modules,
                    degree,
                    by_id,
                    generated_at,
                    index_truncated,
                    source_sha,
                ),
            )
        )
    )
    files.append(
        str(
            _write(
                repo_name,
                "architecture.md",
                _build_architecture(
                    modules,
                    index["edges"],
                    module_of,
                    by_id,
                    degree,
                    date,
                    source_sha,
                    index_truncated,
                ),
            )
        )
    )
    for name, members in modules:
        sibling = next((other for other in module_names if other != name), "README")
        files.append(
            str(
                _write(
                    repo_name,
                    f"modules/{name}.md",
                    _build_module_page(
                        name,
                        members,
                        index["edges"],
                        module_of,
                        degree,
                        by_id,
                        date,
                        source_sha,
                        index_truncated,
                        sibling,
                    ),
                )
            )
        )
    files.append(
        str(
            _write(
                repo_name,
                "diagrams/class-diagram.md",
                _build_class_diagram(
                    index["inherits"],
                    index["mixins"],
                    scoped_names,
                    degree,
                    by_id,
                    int(SKILLS_TOOLING["code_wiki_export_max_class_edges"]),
                    date,
                    source_sha,
                    index_truncated,
                ),
            )
        )
    )
    seq_fm = _page_frontmatter(
        title="Sequence Diagrams",
        page_type="diagram",
        date=date,
        tags=["diagram"],
        sources=[],
        source_sha=source_sha,
        index_truncated=index_truncated,
    )
    files.append(
        str(
            _write(
                repo_name,
                "diagrams/sequences.md",
                seq_fm + "# Sequence Diagrams\n\n"
                "Runtime call flow is not representable from a static AST index.\n\n"
                "Related: [[architecture]] · [[README]] · [[getting-started]].\n",
            )
        )
    )
    files.append(
        str(
            _write(
                repo_name,
                "getting-started.md",
                _build_getting_started(source_path, date, source_sha, index_truncated),
            )
        )
    )
    state = {
        "repo_name": repo_name,
        "generated_at": generated_at,
        "generator": "code_intel_export",
        "source_db": str(path),
        "source_path": source_path,
        "source_sha": source_sha,
        "symbols": len(symbols),
        "total_symbols": index["total_symbols"],
        "total_files": index["total_files"],
        "symbols_capped": index["symbols_capped"],
        "excluded_symbols": index["excluded_symbols"],
        "index_truncated": bool(index_truncated),
        "edges": len(index["edges"]),
        "grouping_engine": "directory",
        "modules_documented": module_names,
    }
    files.append(
        str(
            _write(
                repo_name,
                ".codewiki-state.json",
                json.dumps(state, ensure_ascii=False, indent=2),
            )
        )
    )
    files.append(
        str(
            _write_index(
                repo_name,
                modules=modules,
                by_id=by_id,
                degree=degree,
                generated_at=generated_at,
                source_sha=source_sha,
                index_truncated=index_truncated,
                tenant=tenant,
            )
        )
    )
    files.append(
        str(
            _append_log(
                repo_name,
                generated_at=generated_at,
                source_sha=source_sha,
                module_count=len(modules),
                symbol_count=len(symbols),
                index_truncated=index_truncated,
                tenant=tenant,
            )
        )
    )
    files.append(str(_write_schema(repo_name, tenant)))

    logger.debug("code_wiki: exported {} files for '{}' from {}", len(files), repo_name, path)
    return {
        "fallback": False,
        "generator": "code_intel_export",
        "repo_name": repo_name,
        "db_path": str(path),
        "source_path": source_path,
        "source_sha": source_sha,
        "symbols": len(symbols),
        "total_symbols": index["total_symbols"],
        "total_files": index["total_files"],
        "symbols_capped": index["symbols_capped"],
        "excluded_symbols": index["excluded_symbols"],
        "index_truncated": bool(index_truncated),
        "edges": len(index["edges"]),
        "modules": module_names,
        "grouping_engine": "directory",
        "files": files,
    }
