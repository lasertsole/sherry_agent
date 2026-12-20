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
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast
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


def get_wiki_path(tenant: str | None = None, *, output_root: Path | str | None = None) -> Path:
    """Resolve the tenant-scoped code_wiki output root.

    An explicit ``output_root`` wins over config/env and is not tenant-scoped;
    callers that write into a target repository must opt in separately.
    """
    if output_root is not None:
        return Path(output_root).expanduser().resolve()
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


def get_repo_wiki_path(
    repo_name: str, tenant: str | None = None, *, output_root: Path | str | None = None
) -> Path:
    """Get the wiki documentation directory for the given repository."""
    root = (
        get_wiki_path(tenant, output_root=output_root)
        if output_root is not None
        else get_wiki_path(tenant)
    )
    return root / repo_name


def get_modules_dir(
    repo_name: str, tenant: str | None = None, *, output_root: Path | str | None = None
) -> Path:
    """Get the modules/ subdirectory for the given repository."""
    return get_repo_wiki_path(repo_name, tenant, output_root=output_root) / "modules"


def get_diagrams_dir(
    repo_name: str, tenant: str | None = None, *, output_root: Path | str | None = None
) -> Path:
    """Get the diagrams/ subdirectory for the given repository."""
    return get_repo_wiki_path(repo_name, tenant, output_root=output_root) / "diagrams"


def init_repo_wiki(
    repo_name: str, tenant: str | None = None, *, output_root: Path | str | None = None
) -> dict:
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
        repo_dir = get_repo_wiki_path(repo_name, tenant, output_root=output_root)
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


def list_modules(
    repo_name: str, tenant: str | None = None, *, output_root: Path | str | None = None
) -> list[dict]:
    """
    List the generated module documents for the given repository.

    Args:
        repo_name: Repository name

    Returns:
        list[dict]: List of module documents, each with name and path
    """
    modules_dir = get_modules_dir(repo_name, tenant, output_root=output_root)
    if not modules_dir.exists():
        return []

    results = []
    for f in sorted(modules_dir.iterdir()):
        if f.suffix == ".md":
            results.append({"name": f.stem, "path": str(f)})
    return results


def repo_wiki_exists(
    repo_name: str, tenant: str | None = None, *, output_root: Path | str | None = None
) -> bool:
    """Check whether the wiki docs for the given repository have been initialized."""
    return get_repo_wiki_path(repo_name, tenant, output_root=output_root).exists()


def read_doc(
    repo_name: str,
    filename: str,
    tenant: str | None = None,
    *,
    output_root: Path | str | None = None,
) -> str | None:
    """
    Read a document from the given repository's wiki.

    Args:
        repo_name: Repository name
        filename: File name (e.g. "README.md", "architecture.md", "modules/core.md")

    Returns:
        str | None: File content, or None if the file does not exist
    """
    path = get_repo_wiki_path(repo_name, tenant, output_root=output_root) / filename
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


def write_doc(
    repo_name: str,
    filename: str,
    content: str,
    tenant: str | None = None,
    *,
    output_root: Path | str | None = None,
) -> Path:
    """
    Write a document into the given repository's wiki.

    Args:
        repo_name: Repository name
        filename: File name (e.g. "README.md", "modules/core.md")
        content: File content

    Returns:
        Path: Path of the written file
    """
    path = get_repo_wiki_path(repo_name, tenant, output_root=output_root) / filename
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
#: The exported symbol list is capped for size, but module prose should still
#: understand the whole index. This separate, larger view is used only for
#: Overview / Typical Flow / Design Notes and never changes coverage metrics.
_NARRATIVE_SYMBOL_CAP = 2000
_NARRATIVE_EDGE_CAP = 20000
_EXPORT_LIMIT_DEFAULTS = {
    "code_wiki_export_max_symbols": 5000,
    "code_wiki_export_max_modules": 12,
    "code_wiki_export_max_diagram_nodes": 50,
    "code_wiki_export_max_class_edges": 40,
}


def _export_limit(key: str, *, minimum: int = 1) -> int:
    """Read a capped export setting without letting bad config kill the export."""
    default = _EXPORT_LIMIT_DEFAULTS.get(key, 1)
    try:
        value = int(cast(dict[str, object], SKILLS_TOOLING).get(key, default))
    except (TypeError, ValueError):
        logger.warning("code_wiki: invalid {} — using {}", key, default)
        return max(minimum, default)
    if value <= 0:
        logger.warning("code_wiki: non-positive {} — using {}", key, default)
        return max(minimum, default)
    return max(minimum, value)


def _slug(text: str, fallback: str = "module") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or fallback


def _mermaid_id(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_]", "_", value) or "node"


LinkStyle = Literal["markdown", "wikilink"]


def _link(label: str, target: str, style: LinkStyle, wikilink_target: str | None = None) -> str:
    """Render one cross-page link in the configured style."""
    if style == "wikilink":
        return f"[[{wikilink_target or label}]]"
    return f"[{label}]({target})"


def _page_target(page: str, *, from_dir: str = "", chapter_mode: bool = False) -> str:
    """Relative Markdown target for a root or diagram page."""
    prefix = "" if not from_dir else "../../" if chapter_mode else "../"
    if page in ("class-diagram", "sequences"):
        return f"{prefix}diagrams/{page}.md"
    return f"{prefix}{page}.md"


def _module_target(name: str, *, chapter_mode: bool, from_module: str | None = None) -> str:
    """Relative Markdown target for one module page."""
    if from_module is None:
        return f"modules/{name}/README.md" if chapter_mode else f"modules/{name}.md"
    if chapter_mode:
        return f"../{name}/README.md"
    return f"{name}.md"


def _is_generic_symbol(name: str) -> bool:
    generic = {str(item).lower() for item in SKILLS_TOOLING["code_wiki_generic_symbol_names"]}
    return name.lower() in generic


def _is_diagram_noise_path(file_path: str) -> bool:
    parts = file_path.split("/")
    if any(part in {"config", "tests", "vendor", "third_party"} for part in parts):
        return True
    return file_path.startswith("skills/builtin/") and "/scripts/" in file_path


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
        max_symbols = _export_limit("code_wiki_export_max_symbols")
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
        if symbols_capped:
            narrative_symbols = _sample_symbols(
                conn, min(_NARRATIVE_SYMBOL_CAP, total_symbols), where
            )
        else:
            narrative_symbols = symbols
        narrative_ids = {int(symbol["id"]) for symbol in narrative_symbols}
        edges: list[tuple[int, int, str]] = []
        narrative_edges: list[tuple[int, int, str]] = []
        for table, src, dst, label in _EDGE_SPECS:
            if table not in tables:
                continue
            for row in conn.execute(
                f"SELECT {src} AS s, {dst} AS d FROM {table} WHERE {dst} IS NOT NULL"  # noqa: S608
            ):
                source_id, target_id = int(row["s"]), int(row["d"])
                edges.append((source_id, target_id, label))
                if (
                    source_id in narrative_ids
                    and target_id in narrative_ids
                    and len(narrative_edges) < _NARRATIVE_EDGE_CAP
                ):
                    narrative_edges.append((source_id, target_id, label))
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
            "narrative_symbols": narrative_symbols,
            "narrative_edges": narrative_edges,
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


def _read_state(repo_name: str, tenant: str | None, output_root: Path | str | None) -> dict:
    """Read the previous export state, or an empty dict when absent."""
    path = get_repo_wiki_path(repo_name, tenant, output_root=output_root) / ".codewiki-state.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _changed_files_since(state: dict, source_path: str) -> set[str] | None:
    """Return changed source paths since the recorded SHA, or None if unknown."""
    sha = str(state.get("source_sha") or "")
    if not sha or sha == "uncommitted":
        return None
    try:
        completed = subprocess.run(  # noqa: S603 - fixed git binary, list argv
            ["git", "-C", source_path, "diff", "--name-only", sha, "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return {line.strip().lstrip("./") for line in completed.stdout.splitlines() if line.strip()}


def _clean_stale_modules(
    repo_name: str,
    keep: set[str],
    *,
    chapter_mode: bool,
    tenant: str | None,
    output_root: Path | str | None,
    errors: list[str] | None = None,
) -> list[str]:
    """Remove stale module pages; one bad delete must not abort the export."""
    try:
        modules_dir = get_modules_dir(repo_name, tenant, output_root=output_root)
        if not modules_dir.is_dir():
            return []
        children = sorted(modules_dir.iterdir())
    except Exception as exc:  # noqa: BLE001 - cleanup is always best-effort
        logger.warning("code_wiki: cannot inspect stale modules: {}", exc)
        if errors is not None:
            errors.append(f"clean: {exc}")
        return []

    removed: list[str] = []
    for child in children:
        try:
            if child.is_dir() and chapter_mode and child.name not in keep:
                if not (child / "README.md").is_file():
                    continue
                shutil.rmtree(child)
                removed.append(f"modules/{child.name}/README.md")
            elif child.is_file() and child.suffix == ".md" and child.stem not in keep:
                child.unlink()
                removed.append(f"modules/{child.name}")
        except Exception as exc:  # noqa: BLE001 - skip the one unremovable page
            logger.warning("code_wiki: cannot remove stale module {}: {}", child, exc)
            if errors is not None:
                errors.append(f"clean {child.name}: {exc}")
    return removed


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
    output_root: Path | str | None = None,
    link_style: LinkStyle = "markdown",
    chapter_mode: bool = False,
) -> Path:
    date = generated_at[:10]
    overview = [
        ("README", "README", "Project overview, tech stack and directory map"),
        ("getting-started", "getting-started", "Setup and commands"),
        ("architecture", "architecture", "Architecture and module dependency graph"),
        ("class-diagram", "class-diagram", "Class diagram"),
        ("sequences", "sequences", "Sequence diagrams"),
    ]
    lines = [f"# {repo_name} — Index", "", "## Overview", ""]
    for label, page, description in overview:
        link = _link(label, _page_target(page), link_style, page)
        lines.append(f"- {link} — {description}")
    lines += ["", "## Modules", ""]
    for name, members in modules:
        top = sorted(members, key=lambda node: (-degree[node], by_id[node]["name"]))[:3]
        key_syms = ", ".join(f"`{by_id[node]['name']}`" for node in top)
        suffix = (
            f" — {len(members)} symbols ({key_syms})" if key_syms else f" — {len(members)} symbols"
        )
        link = _link(name, _module_target(name, chapter_mode=chapter_mode), link_style, name)
        lines.append(f"- {link}{suffix}")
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
    return write_doc(
        repo_name, "index.md", frontmatter + "\n".join(lines), tenant, output_root=output_root
    )


def _append_log(
    repo_name: str,
    *,
    generated_at: str,
    source_sha: str,
    module_count: int,
    symbol_count: int,
    index_truncated: bool = False,
    tenant: str | None = None,
    output_root: Path | str | None = None,
) -> Path:
    date = generated_at[:10]
    existing = read_doc(repo_name, "log.md", tenant, output_root=output_root)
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
    return write_doc(
        repo_name,
        "log.md",
        existing.rstrip() + "\n\n" + entry,
        tenant,
        output_root=output_root,
    )


def _write_schema(
    repo_name: str,
    tenant: str | None = None,
    *,
    output_root: Path | str | None = None,
    link_style: LinkStyle = "markdown",
    chapter_mode: bool = False,
) -> Path:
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
        "- Modules: `modules/<module>/README.md`"
        if chapter_mode
        else "- Modules: `modules/<module>.md`",
        "- Diagrams: `diagrams/class-diagram.md`, `diagrams/sequences.md`",
        "",
        "## Frontmatter",
        "",
        "Pages carry `title`, `type`, `created`, `updated`, `tags`, `sources`,",
        "`source_sha`, and `index_truncated`.",
        "",
        "## Link Syntax",
        "",
        "Use relative Markdown links between exported pages."
        if link_style == "markdown"
        else "Use double-bracket wikilinks between exported pages.",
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
    return write_doc(
        repo_name, "SCHEMA.md", frontmatter + "\n".join(lines), tenant, output_root=output_root
    )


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
    link_style: LinkStyle = "markdown",
    chapter_mode: bool = False,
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
    god = sorted(
        (node for node in by_id if not _is_generic_symbol(str(by_id[node]["name"]))),
        key=lambda node: (-degree[node], str(by_id[node]["name"])),
    )[:10]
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
        module_link = _link(name, _module_target(name, chapter_mode=chapter_mode), link_style, name)
        lines.append(f"| {module_link} | {len(members)} | {key_syms} |")
    lines.append("")
    architecture = _link("architecture", "architecture.md", link_style, "architecture")
    getting_started = _link("getting-started", "getting-started.md", link_style, "getting-started")
    lines += [f"See {architecture} for the dependency diagram and {getting_started} for setup.", ""]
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
    modules,
    edges,
    module_of,
    by_id,
    degree,
    date,
    source_sha,
    index_truncated,
    link_style: LinkStyle = "markdown",
    chapter_mode: bool = False,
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
        lines.append(
            f"- {_link(name, _module_target(name, chapter_mode=chapter_mode), link_style, name)}"
        )
    readme = _link("README", "README.md", link_style, "README")
    class_diagram = _link(
        "class-diagram", _page_target("class-diagram"), link_style, "class-diagram"
    )
    getting_started = _link("getting-started", "getting-started.md", link_style, "getting-started")
    lines += ["", f"See {readme} · {class_diagram} · {getting_started}.", ""]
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


def _module_kind_summary(members, by_id) -> str:
    """Deterministic composition sentence; no model, no source text required."""
    counts: Counter[str] = Counter(str(by_id[n].get("kind") or "symbol") for n in members)
    parts = [
        f"{count} {kind}{'s' if count != 1 else ''}"
        for kind, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return ", ".join(parts) if parts else "no indexed symbols"


def _module_call_chains(members, edges, by_id, degree, *, allowed_nodes=None) -> list[str]:
    """Follow recorded intra-module call edges into short, readable paths."""
    member_set = set(members) if allowed_nodes is None else set(allowed_nodes)
    adjacency: dict[int, list[int]] = {}
    for src, dst, label in edges:
        if label == "calls" and src in member_set and dst in member_set and src != dst:
            adjacency.setdefault(src, []).append(dst)
    if not adjacency:
        return []
    chains: list[str] = []
    roots = sorted(adjacency, key=lambda n: (-degree[n], str(by_id[n]["name"])))[:2]
    for root in roots:
        chain = [root]
        seen = {root}
        while len(chain) < 4:
            candidates = [node for node in adjacency.get(chain[-1], []) if node not in seen]
            if not candidates:
                break
            next_node = sorted(
                candidates, key=lambda node: (-degree[node], str(by_id[node]["name"]))
            )[0]
            seen.add(next_node)
            chain.append(next_node)
        if len(chain) >= 2:
            chains.append(" → ".join(f"`{by_id[node]['name']}`" for node in chain))
    return list(dict.fromkeys(chains))


def _build_module_page(
    name,
    members,
    edges,
    module_of,
    degree,
    by_id,
    date,
    source_sha,
    index_truncated,
    sibling,
    link_style: LinkStyle = "markdown",
    chapter_mode: bool = False,
    *,
    narrative_edges: list[tuple[int, int, str]] | None = None,
    narrative_by_id: dict[int, dict] | None = None,
    narrative_module_of: dict[int, str] | None = None,
    narrative_degree: Counter[int] | None = None,
    narrative_from_full_index: bool = False,
) -> str:
    files = sorted({by_id[n]["file_path"] for n in members})
    classes = sorted({by_id[n]["name"] for n in members if by_id[n]["kind"] == "class"})
    from_dir = f"modules/{name}" if chapter_mode else "modules"
    related = [
        _link(
            "README",
            _page_target("README", from_dir=from_dir, chapter_mode=chapter_mode),
            link_style,
            "README",
        ),
        _link(
            "architecture",
            _page_target("architecture", from_dir=from_dir, chapter_mode=chapter_mode),
            link_style,
            "architecture",
        ),
        _link(
            "getting-started",
            _page_target("getting-started", from_dir=from_dir, chapter_mode=chapter_mode),
            link_style,
            "getting-started",
        ),
        _link(
            sibling,
            _module_target(sibling, chapter_mode=chapter_mode, from_module=name),
            link_style,
            sibling,
        ),
    ]
    graph_edges = narrative_edges or edges
    graph_by_id = narrative_by_id or by_id
    graph_module_of = narrative_module_of or module_of
    graph_degree = narrative_degree or degree
    graph_members = set(graph_module_of) if narrative_module_of else set(members)
    inbound: set[str] = set()
    outbound: set[str] = set()
    for src, dst, _label in graph_edges:
        ms = graph_module_of.get(src)
        md = graph_module_of.get(dst)
        if ms == name and md and md != name:
            outbound.add(md)
        if md == name and ms and ms != name:
            inbound.add(ms)
    top = sorted(members, key=lambda n: (-degree[n], by_id[n]["name"]))[:10]
    kind_summary = _module_kind_summary(members, by_id)
    entry_hub_nodes: list[int] = []
    seen_hub_names: set[str] = set()
    for node in top:
        candidate = str(by_id[node]["name"])
        if _is_generic_symbol(candidate) or candidate in seen_hub_names:
            continue
        seen_hub_names.add(candidate)
        entry_hub_nodes.append(node)
        if len(entry_hub_nodes) == 3:
            break
    entry_points = ", ".join(f"`{by_id[node]['name']}`" for node in entry_hub_nodes)
    entry_sentence = (
        f"Its main entry points are {entry_points}."
        if entry_points
        else "No dominant entry point was recorded in this index."
    )
    outbound_list = ", ".join(f"`{item}`" for item in sorted(outbound))
    inbound_list = ", ".join(f"`{item}`" for item in sorted(inbound))
    if outbound and inbound:
        boundary = f"It depends on {outbound_list} and is consumed by {inbound_list}."
    elif outbound:
        boundary = f"It depends on {outbound_list}; no inbound module edge was recorded."
    elif inbound:
        boundary = f"It is consumed by {inbound_list}; no outbound module edge was recorded."
    else:
        boundary = (
            "No module-level dependency edge was recorded; it appears self-contained in this index."
        )

    lines = [
        f"# Module: {name}",
        "",
        "Related: " + " · ".join(related),
        "",
        f"**{len(members)} symbol(s)** across **{len(files)} file(s)**.",
        "",
        "## Overview",
        "",
        f"The `{name}` module groups {kind_summary} across {len(files)} file(s). "
        f"{entry_sentence} {boundary}",
        "",
        "## Typical Flow",
        "",
    ]
    chains = _module_call_chains(
        members,
        graph_edges,
        graph_by_id,
        graph_degree,
        allowed_nodes={node for node in graph_members if graph_module_of.get(node) == name},
    )
    if chains:
        lines.append("Recorded intra-module call chains (highest connectivity first):")
        lines.append("")
        lines += [f"- {chain}" for chain in chains]
    else:
        lines.append(
            "No intra-module call edge was recorded; start from Key Symbols and follow "
            "Dependencies to trace the flow."
        )
    lines.append("")
    lines += ["## Design Notes", ""]
    lines.append(f"- **Composition**: {kind_summary} in {len(files)} file(s).")
    hub_candidates = sorted(
        (node for node in graph_members if graph_module_of.get(node) == name),
        key=lambda node: (-graph_degree[node], str(graph_by_id[node]["name"])),
    )
    hub_nodes: list[int] = []
    seen_hubs: set[str] = set()
    for node in hub_candidates:
        candidate = str(graph_by_id[node]["name"])
        if _is_generic_symbol(candidate) or candidate in seen_hubs:
            continue
        seen_hubs.add(candidate)
        hub_nodes.append(node)
        if len(hub_nodes) == 3:
            break
    if hub_nodes and any(graph_degree[node] > 0 for node in hub_nodes):
        hubs = ", ".join(
            f"`{graph_by_id[node]['name']}` (degree {graph_degree[node]})" for node in hub_nodes
        )
        lines.append(f"- **Hubs**: {hubs} — start reading here.")
    else:
        lines.append("- **Hubs**: no symbol has recorded edges; start from Key Symbols.")
    if inbound:
        lines.append(f"- **Consumers**: {inbound_list}.")
    if outbound:
        lines.append(f"- **Providers**: {outbound_list}.")
    if narrative_from_full_index:
        lines.append(
            "- **Graph source**: flow and dependency hints use the full index, "
            "not only the symbols listed below."
        )
    if index_truncated:
        lines.append(
            "- **Sampling caveat**: the source index was truncated, so this module is a "
            "sampled view, not a complete inventory."
        )
    lines.append("")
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
    inherits,
    mixins,
    scoped_names,
    degree,
    by_id,
    edge_cap,
    date,
    source_sha,
    index_truncated,
    link_style: LinkStyle = "markdown",
) -> str:
    name_files: dict[str, list[str]] = {}
    node_ids: dict[str, list[int]] = {}
    type_kinds = {"class", "interface", "struct", "enum", "type"}
    for node_id, symbol in by_id.items():
        if str(symbol["kind"]) not in type_kinds:
            continue
        name = str(symbol["name"])
        path = str(symbol["file_path"])
        name_files.setdefault(name, []).append(path)
        node_ids.setdefault(name, []).append(node_id)

    def _eligible(name: str) -> bool:
        paths = [path for path in name_files.get(name, []) if not _is_diagram_noise_path(path)]
        return bool(paths)

    def _display_name(name: str) -> str:
        paths = [path for path in name_files.get(name, []) if not _is_diagram_noise_path(path)]
        if len(paths) > 1:
            return f"{paths[0]}::{name}"
        return name

    seen_pairs: set[tuple[str, str]] = set()
    filtered_inherits: list[tuple[str, str]] = []
    for child, parent in inherits:
        if (
            child in scoped_names
            and parent in scoped_names
            and _eligible(child)
            and _eligible(parent)
            and (child, parent) not in seen_pairs
        ):
            seen_pairs.add((child, parent))
            filtered_inherits.append((child, parent))
    filtered_mixins: list[tuple[str, str]] = []
    for host, mixin in mixins:
        if (
            host in scoped_names
            and mixin in scoped_names
            and _eligible(host)
            and _eligible(mixin)
            and (host, mixin) not in seen_pairs
        ):
            seen_pairs.add((host, mixin))
            filtered_mixins.append((host, mixin))

    all_classes = {name for pair in [*filtered_inherits, *filtered_mixins] for name in pair}
    inherit_count: Counter[str] = Counter()
    for child, parent in [*filtered_inherits, *filtered_mixins]:
        inherit_count[child] += 1
        inherit_count[parent] += 1

    def _rank(name: str) -> tuple[int, str]:
        nodes = node_ids.get(name, [])
        node_degree = max((degree[node] for node in nodes), default=0)
        return (-(node_degree + inherit_count[name]), name)

    selected = sorted(all_classes, key=_rank)[:edge_cap]
    labels = {name: _display_name(name) for name in all_classes}
    drawn = 0
    lines = ["# Class Diagram", "", "```mermaid", "classDiagram"]
    for cls in selected:
        lines.append(f"  class {_mermaid_id(labels[cls])}")
        lines.append(f"  %% {labels[cls]}")
    for child, parent in filtered_inherits:
        if child not in labels or parent not in labels or drawn >= edge_cap:
            continue
        lines.append(f"  {_mermaid_id(labels[parent])} <|-- {_mermaid_id(labels[child])}")
        drawn += 1
    for host, mixin in filtered_mixins:
        if host not in labels or mixin not in labels or drawn >= edge_cap:
            continue
        lines.append(f"  {_mermaid_id(labels[mixin])} <|.. {_mermaid_id(labels[host])}")
        drawn += 1
    lines.append("```")
    if drawn == 0:
        lines = [
            "# Class Diagram",
            "",
            "No resolved inheritance or mixin edges among indexed symbols.",
        ]
    architecture = _link(
        "architecture",
        _page_target("architecture", from_dir="diagrams"),
        link_style,
        "architecture",
    )
    readme = _link(
        "README",
        _page_target("README", from_dir="diagrams"),
        link_style,
        "README",
    )
    getting_started = _link(
        "getting-started",
        _page_target("getting-started", from_dir="diagrams"),
        link_style,
        "getting-started",
    )
    lines += ["", f"Related: {architecture} · {readme} · {getting_started}.", ""]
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


def _build_getting_started(
    repo_path, date, source_sha, index_truncated, link_style: LinkStyle = "markdown"
) -> str:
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
    readme = _link("README", "README.md", link_style, "README")
    lines += [f"See {readme} for the tech stack and directory structure.", ""]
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
    output_root: Path | str | None = None,
    allow_repo_target: bool = False,
    link_style: LinkStyle = "markdown",
    chapter_mode: bool = False,
    clean: bool = False,
    incremental: bool = False,
) -> dict:
    """Public export entry: never raise for an optional layer failure."""
    logger.debug(
        "code_wiki: export start repo={} db={} clean={} incremental={}",
        repo_name,
        db_path,
        clean,
        incremental,
    )
    if link_style not in ("markdown", "wikilink"):
        logger.warning("code_wiki: unsupported link_style {}", link_style)
        raise ValueError(f"unsupported link_style: {link_style}")
    try:
        return _export_wiki_from_index_impl(
            repo_name,
            db_path,
            index_truncated=index_truncated,
            tenant=tenant,
            output_root=output_root,
            allow_repo_target=allow_repo_target,
            link_style=link_style,
            chapter_mode=chapter_mode,
            clean=clean,
            incremental=incremental,
        )
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - export should degrade, not crash
        logger.error("code_wiki: export failed for '{}': {}", repo_name, exc)
        return {
            "fallback": True,
            "reason": "export_failed",
            "error": str(exc) or type(exc).__name__,
            "repo_name": repo_name,
            "db_path": str(db_path),
        }


def _export_wiki_from_index_impl(
    repo_name: str,
    db_path: str,
    *,
    index_truncated: bool = False,
    tenant: str | None = None,
    output_root: Path | str | None = None,
    allow_repo_target: bool = False,
    link_style: LinkStyle = "markdown",
    chapter_mode: bool = False,
    clean: bool = False,
    incremental: bool = False,
) -> dict:
    """Export a deterministic markdown wiki from a code_intel SQLite index.

    This is the zero-LLM path: README / architecture / per-module docs / class
    diagram come straight from the symbol and edge tables. ``sequences.md`` is
    left to the LLM-driven path. An explicit ``output_root`` overrides config
    and env resolution; writing inside the indexed repository requires
    ``allow_repo_target=True``. ``clean`` drops stale module pages, while
    ``incremental`` keeps module pages whose sources have not changed.
    """
    if link_style not in ("markdown", "wikilink"):
        raise ValueError(f"unsupported link_style: {link_style}")
    try:
        migrate_legacy_code_wiki()
    except Exception as exc:  # noqa: BLE001 - legacy migration is optional
        logger.warning("code_wiki: legacy migration skipped: {}", exc)
    try:
        path = Path(db_path)
        index_exists = path.is_file()
    except Exception as exc:  # noqa: BLE001 - bad path is a structured fallback
        logger.error("code_wiki: unusable index path {}: {}", db_path, exc)
        return {
            "fallback": True,
            "reason": "index_unreadable",
            "db_path": str(db_path),
            "error": str(exc) or type(exc).__name__,
        }
    if not index_exists:
        logger.warning("code_wiki: index not found: {}", path)
        return {"fallback": True, "reason": "index_not_found", "db_path": str(path)}
    try:
        index = _load_index(path)
    except Exception as exc:  # noqa: BLE001 - malformed DB is a structured fallback
        logger.error("code_wiki: index '{}' unreadable: {}", path, exc)
        return {
            "fallback": True,
            "reason": "index_unreadable",
            "db_path": str(path),
            "error": str(exc) or type(exc).__name__,
        }
    if index is None:
        logger.warning("code_wiki: index contains no exportable symbols: {}", path)
        return {"fallback": True, "reason": "empty_index", "db_path": str(path)}
    errors: list[str] = []
    symbols = index["symbols"]
    languages = {str(symbol["language"]) for symbol in symbols}
    if not languages & _EXPORT_LANGUAGES:
        logger.warning("code_wiki: unsupported export languages {}", sorted(languages))
        return {
            "fallback": True,
            "reason": "unsupported_language",
            "languages": sorted(languages),
        }
    logger.debug(
        "code_wiki: index loaded symbols={} edges={} capped={}",
        len(symbols),
        len(index["edges"]),
        bool(index["symbols_capped"]),
    )

    source_path, source_sha = _source_metadata(path)
    if output_root is not None:
        try:
            root = Path(output_root).expanduser().resolve()
            source = Path(source_path).resolve()
            if not allow_repo_target and (root == source or root.is_relative_to(source)):
                raise ValueError(
                    f"refusing to write code_wiki inside the target repository: {root}. "
                    "Pass allow_repo_target=True to override."
                )
        except ValueError:
            raise
        except OSError as exc:  # noqa: BLE001 - unresolvable path is a structured fallback
            logger.error("code_wiki: output path unavailable {}: {}", output_root, exc)
            return {
                "fallback": True,
                "reason": "output_path_unavailable",
                "error": str(exc) or type(exc).__name__,
            }

    by_id: dict[int, dict] = {}
    for symbol in symbols:
        try:
            by_id[int(symbol["id"])] = symbol
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"symbol id: {exc}")
    degree: Counter[int] = Counter()
    try:
        for src, dst, _label in index["edges"]:
            if src in by_id and dst in by_id and src != dst:
                if not _is_generic_symbol(str(by_id[src]["name"])):
                    degree[src] += 1
                if not _is_generic_symbol(str(by_id[dst]["name"])):
                    degree[dst] += 1
    except Exception as exc:  # noqa: BLE001 - degree data is only used for reading order
        logger.warning("code_wiki: degree graph unavailable: {}", exc)
        errors.append(f"degree graph: {exc}")

    max_modules = _export_limit("code_wiki_export_max_modules")
    try:
        modules = _group_by_directory(symbols, max_modules)
    except Exception as exc:  # noqa: BLE001 - grouping is required to name pages
        logger.error("code_wiki: module grouping failed: {}", exc)
        return {
            "fallback": True,
            "reason": "grouping_failed",
            "error": str(exc) or type(exc).__name__,
            "errors": errors,
            "degraded": True,
        }
    module_of: dict[int, str] = {}
    for name, members in modules:
        for node in members:
            module_of[node] = name

    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    date = generated_at[:10]
    scoped_names = {str(symbol["name"]) for symbol in symbols}
    module_names = [name for name, _ in modules]
    narrative_symbols = index.get("narrative_symbols") or symbols
    narrative_edges = index.get("narrative_edges") or []
    narrative_by_id: dict[int, dict] = {}
    try:
        narrative_by_id = {int(symbol["id"]): symbol for symbol in narrative_symbols}
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("code_wiki: narrative symbols unavailable: {}", exc)
        errors.append(f"narrative symbols: {exc}")
        narrative_symbols = symbols
        narrative_by_id = by_id
    narrative_degree: Counter[int] = Counter()
    try:
        for src, dst, _label in narrative_edges:
            if src in narrative_by_id and dst in narrative_by_id and src != dst:
                if not _is_generic_symbol(str(narrative_by_id[src]["name"])):
                    narrative_degree[src] += 1
                if not _is_generic_symbol(str(narrative_by_id[dst]["name"])):
                    narrative_degree[dst] += 1
    except Exception as exc:  # noqa: BLE001 - narrative graph is additive
        logger.warning("code_wiki: narrative graph unavailable: {}", exc)
        errors.append(f"narrative graph: {exc}")
    narrative_module_of: dict[int, str] = {}
    try:
        for node, symbol in narrative_by_id.items():
            top = _top_dir(str(symbol["file_path"]))
            mapped = top if top in module_names else _slug(top, "module")
            narrative_module_of[node] = (
                mapped if mapped in module_names else module_of.get(node, "")
            )
    except Exception as exc:  # noqa: BLE001 - narrative mapping is additive
        logger.warning("code_wiki: narrative mapping unavailable: {}", exc)
        errors.append(f"narrative mapping: {exc}")
    narrative_from_full_index = len(narrative_symbols) > len(symbols) and bool(narrative_edges)

    changed: set[str] | None = None
    regenerate: dict[str, bool] = {name: True for name in module_names}
    try:
        old_state = _read_state(repo_name, tenant, output_root) if incremental else {}
        changed = (
            _changed_files_since(old_state, str(old_state.get("source_path") or source_path))
            if incremental
            else None
        )
        if changed is not None:
            regenerate = {}
            for name, members in modules:
                sources = {source.lstrip("./") for source in _module_sources(members, by_id)}
                regenerate[name] = bool(sources & changed)
    except Exception as exc:  # noqa: BLE001 - incremental planning falls back to full export
        logger.warning("code_wiki: incremental plan unavailable: {}", exc)
        errors.append(f"incremental plan: {exc}")
        changed = None
        regenerate = {name: True for name in module_names}

    try:
        repo_dir = get_repo_wiki_path(repo_name, tenant, output_root=output_root)
        for name in module_names:
            target = repo_dir / _module_target(name, chapter_mode=chapter_mode)
            if not target.is_file():
                regenerate[name] = True
    except Exception as exc:  # noqa: BLE001 - no writable wiki path means no export
        logger.error("code_wiki: wiki path unavailable for '{}': {}", repo_name, exc)
        return {
            "fallback": True,
            "reason": "wiki_path_unavailable",
            "error": str(exc) or type(exc).__name__,
            "errors": errors,
            "degraded": True,
        }
    skipped_modules = [name for name in module_names if not regenerate[name]]
    logger.debug(
        "code_wiki: export plan modules={} regenerate={} skipped={} changed={}",
        len(module_names),
        len(module_names) - len(skipped_modules),
        len(skipped_modules),
        len(changed or []),
    )
    cleaned = (
        _clean_stale_modules(
            repo_name,
            set(module_names),
            chapter_mode=chapter_mode,
            tenant=tenant,
            output_root=output_root,
            errors=errors,
        )
        if clean
        else []
    )
    logger.debug("code_wiki: stale cleanup removed {} page(s)", len(cleaned))

    files: list[str] = []

    def _write(target_repo: str, filename: str, content: str) -> Path:
        return write_doc(target_repo, filename, content, tenant, output_root=output_root)

    def _placeholder(filename: str) -> str:
        frontmatter = _page_frontmatter(
            title=filename,
            page_type="placeholder",
            date=date,
            tags=["placeholder"],
            sources=[],
            source_sha=source_sha,
            index_truncated=index_truncated,
        )
        return frontmatter + f"# {filename}\n\nThis page could not be generated from the index.\n"

    def _write_page(
        filename: str, builder: Callable[[], object], *, placeholder: bool = True
    ) -> Path | None:
        try:
            content = str(builder())
        except Exception as exc:  # noqa: BLE001 - one bad page must not abort the export
            logger.warning("code_wiki: cannot build {}: {}", filename, exc)
            errors.append(f"build {filename}: {exc}")
            if not placeholder:
                return None
            content = _placeholder(filename)
        try:
            written = _write(repo_name, filename, content)
        except Exception as exc:  # noqa: BLE001 - one unwritable page must not abort the export
            logger.warning("code_wiki: cannot write {}: {}", filename, exc)
            errors.append(f"write {filename}: {exc}")
            return None
        files.append(str(written))
        return written

    def _run_writer(filename: str, writer: Callable[[], Path]) -> Path | None:
        try:
            written = writer()
        except Exception as exc:  # noqa: BLE001 - auxiliary pages are best-effort
            logger.warning("code_wiki: cannot write {}: {}", filename, exc)
            errors.append(f"write {filename}: {exc}")
            return None
        if written is not None:
            files.append(str(written))
        return written

    _write_page(
        "README.md",
        lambda: _build_readme(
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
            link_style,
            chapter_mode,
        ),
    )
    _write_page(
        "architecture.md",
        lambda: _build_architecture(
            modules,
            index["edges"],
            module_of,
            by_id,
            degree,
            date,
            source_sha,
            index_truncated,
            link_style,
            chapter_mode,
        ),
    )
    for name, members in modules:
        if not regenerate[name]:
            continue
        sibling = next((other for other in module_names if other != name), "README")
        _write_page(
            _module_target(name, chapter_mode=chapter_mode),
            lambda name=name, members=members, sibling=sibling: _build_module_page(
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
                link_style,
                chapter_mode,
                narrative_edges=narrative_edges,
                narrative_by_id=narrative_by_id,
                narrative_module_of=narrative_module_of,
                narrative_degree=narrative_degree,
                narrative_from_full_index=narrative_from_full_index,
            ),
            placeholder=False,
        )
    _write_page(
        "diagrams/class-diagram.md",
        lambda: _build_class_diagram(
            index["inherits"],
            index["mixins"],
            scoped_names,
            degree,
            by_id,
            _export_limit("code_wiki_export_max_class_edges"),
            date,
            source_sha,
            index_truncated,
            link_style,
        ),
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
    seq_related = " · ".join(
        [
            _link("architecture", "../architecture.md", link_style, "architecture"),
            _link("README", "../README.md", link_style, "README"),
            _link("getting-started", "../getting-started.md", link_style, "getting-started"),
        ]
    )
    _write_page(
        "diagrams/sequences.md",
        lambda: (
            seq_fm
            + "# Sequence Diagrams\n\n"
            + "Runtime call flow is not representable from a static AST index.\n\n"
            + f"Related: {seq_related}.\n"
        ),
    )
    _write_page(
        "getting-started.md",
        lambda: _build_getting_started(source_path, date, source_sha, index_truncated, link_style),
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
        "link_style": link_style,
        "chapter_mode": chapter_mode,
        "incremental": incremental,
        "regenerated_modules": [name for name in module_names if regenerate[name]],
        "skipped_modules": skipped_modules,
        "changed_files": sorted(changed or []),
    }
    _write_page(
        ".codewiki-state.json",
        lambda: json.dumps(state, ensure_ascii=False, indent=2),
        placeholder=False,
    )
    _run_writer(
        "index.md",
        lambda: _write_index(
            repo_name,
            modules=modules,
            by_id=by_id,
            degree=degree,
            generated_at=generated_at,
            source_sha=source_sha,
            index_truncated=index_truncated,
            tenant=tenant,
            output_root=output_root,
            link_style=link_style,
            chapter_mode=chapter_mode,
        ),
    )
    _run_writer(
        "log.md",
        lambda: _append_log(
            repo_name,
            generated_at=generated_at,
            source_sha=source_sha,
            module_count=len(modules),
            symbol_count=len(symbols),
            index_truncated=index_truncated,
            tenant=tenant,
            output_root=output_root,
        ),
    )
    _run_writer(
        "SCHEMA.md",
        lambda: _write_schema(
            repo_name,
            tenant,
            output_root=output_root,
            link_style=link_style,
            chapter_mode=chapter_mode,
        ),
    )

    logger.debug("code_wiki: exported {} files for '{}' from {}", len(files), repo_name, path)
    if errors:
        logger.warning(
            "code_wiki: export '{}' degraded with {} non-fatal error(s)", repo_name, len(errors)
        )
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
        "link_style": link_style,
        "chapter_mode": chapter_mode,
        "cleaned": cleaned,
        "regenerated_modules": [name for name in module_names if regenerate[name]],
        "skipped_modules": skipped_modules,
        "changed_files": sorted(changed or []),
        "files": files,
        "errors": errors,
        "degraded": bool(errors),
    }
