# 计划：code_wiki + llm_wiki 改造——目录隔离、人类可读导出、确定性维护

- 建档日期：2026-12-11
- 状态：**待执行**（目标代码已在 sherry_agent 验证；本计划用于 sherry_agent-dev 实施同样改动）
- 目标：(A) 解决两个技能的目录冲突并迁移到 `APP_HOME/wikis/`；(B) 重写 code_wiki 确定性导出为人类可读；(C) 补齐 llm_wiki 的确定性维护债务。

---

## Part A：目录隔离 + APP_HOME 对齐

### A1. 配置键

**文件**：`config/features/infra_side/skills_tooling.py`

在 `SkillsToolingConfig` 的 `wiki_subdir` 后加三个字段；在 `SKILLS_TOOLING` 的 `"wiki_subdir": "wiki",` 后加三行：

```python
    wiki_subdir: str           # 仅供 migration 查找旧路径
    code_wiki_subdir: str      # 同上
    code_wiki_home: str        # 全路径覆盖（空=APP_HOME/wikis/code-wiki）
    llm_wiki_home: str         # 全路径覆盖（空=APP_HOME/wikis/llm-wiki）
```
```python
    "wiki_subdir": "wiki",
    "code_wiki_subdir": "code-wiki",
    "code_wiki_home": "",
    "llm_wiki_home": "",
```

### A2. config/path.py

在 `MODELS_DIR = APP_HOME / "models"` 之后加：
```python
WIKIS_DIR = APP_HOME / "wikis"
```

### A3. .gitignore

在 `/checkpoints/` 之后加：
```
/wikis/
```

### A4. code_wiki 路径解析 + 迁移

**文件**：`skills/builtin/code_wiki/scripts/core.py`

替换 import 区和 `get_wiki_path`：

```python
# 删掉：
# WIKI_SUBDIR = SKILLS_TOOLING["wiki_subdir"]
# def get_wiki_path(): return project_root / "src" / "data" / WIKI_SUBDIR

# 替换为：
import os, shutil
from config.path import APP_HOME

_LEGACY_SUBDIRS = (SKILLS_TOOLING["code_wiki_subdir"], SKILLS_TOOLING["wiki_subdir"])

def get_wiki_path() -> Path:
    override = str(
        SKILLS_TOOLING.get("code_wiki_home") or os.getenv("SHERRY_CODE_WIKI_DIR", "")
    ).strip()
    if override:
        return Path(override).expanduser().resolve()
    return APP_HOME / "wikis" / "code-wiki"

def migrate_legacy_code_wiki() -> dict:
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
                result["conflicts"].append(str(child)); continue
            try:
                new_root.mkdir(parents=True, exist_ok=True)
                shutil.move(str(child), str(target))
                result["moved"].append(str(target))
            except Exception as exc:
                result["skipped"].append(f"{child}: {exc}")
    return result
```

在 `init_repo_wiki()` 和 `export_wiki_from_index()` 的函数体第一行（`result = ...` / `path = ...` 之前）各加 `migrate_legacy_code_wiki()`。

### A5. llm_wiki 路径解析 + 迁移

**文件**：`skills/builtin/llm_wiki/scripts/core.py`

替换 import 区和 `get_wiki_path`：

```python
# 删掉：
# from config.features import SKILLS_TOOLING  （保留）
# def get_wiki_path(): return project_root / "src" / "data" / "wiki"

# 替换为：
import os, shutil
from config.features import SKILLS_TOOLING
from config.path import APP_HOME

_LEGACY_SUBDIR = SKILLS_TOOLING["wiki_subdir"]

def get_wiki_path() -> Path:
    override = str(
        SKILLS_TOOLING.get("llm_wiki_home") or os.getenv("SHERRY_WIKI_DIR", "")
    ).strip()
    if override:
        return Path(override).expanduser().resolve()
    return APP_HOME / "wikis" / "llm-wiki"

def migrate_legacy_llm_wiki() -> dict:
    result = {"moved": [], "conflicts": [], "skipped": []}
    new_root = get_wiki_path()
    legacy_root = project_root / "src" / "data" / _LEGACY_SUBDIR
    if not legacy_root.is_dir() or legacy_root.resolve() == new_root.resolve():
        return result
    new_root.mkdir(parents=True, exist_ok=True)
    for child in sorted(legacy_root.iterdir()):
        target = new_root / child.name
        if target.exists():
            result["conflicts"].append(str(child)); continue
        try:
            shutil.move(str(child), str(target))
            result["moved"].append(str(target))
        except Exception as exc:
            result["skipped"].append(f"{child}: {exc}")
    try: legacy_root.rmdir()
    except OSError: pass
    return result
```

在 `init_wiki()` 的 `result = {"created_dirs": ...}` 之前加 `migrate_legacy_llm_wiki()`。

### A6. llm_wiki 扫描排除 code_wiki 树

**文件**：`skills/builtin/llm_wiki/scripts/core.py`，在 `get_wiki_subdir` 之后加：

```python
_CODE_WIKI_MARKER = ".codewiki-state.json"

def is_code_wiki_tree(path, wiki_root=None) -> bool:
    candidate = Path(path)
    root = wiki_root if wiki_root is not None else get_wiki_path()
    try:
        rel = candidate.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    if not rel.parts:
        return False
    probe = candidate if candidate.is_dir() else candidate.parent
    try:
        probe = probe.resolve()
        root_resolved = root.resolve()
    except OSError:
        return False
    while True:
        if (probe / _CODE_WIKI_MARKER).is_file():
            return True
        if probe == root_resolved or probe.parent == probe:
            return False
        probe = probe.parent
```

**文件**：`skills/builtin/llm_wiki/scripts/search.py`

在 `get_wiki_path = _core.get_wiki_path` 后加 `is_code_wiki_tree = _core.is_code_wiki_tree`。

`search_wiki` 的 glob 循环加排除：
```python
for fpath in glob.glob(pattern, recursive=True):
    if is_code_wiki_tree(Path(fpath), wiki_root=wiki_root):
        continue
```

`lint_wiki` 把两个 glob 循环替换为一次性过滤：
```python
page_paths = [
    Path(fpath) for fpath in glob.glob(pattern, recursive=True)
    if not is_code_wiki_tree(Path(fpath), wiki_root=wiki_root)
]
```
后续两个循环都遍历 `page_paths` 而非重新 `glob.glob`。

**文件**：`skills/builtin/llm_wiki/scripts/graph.py`

在 `get_wiki_path = _core.get_wiki_path` 后加 `is_code_wiki_tree = _core.is_code_wiki_tree`。

`_iter_markdown` 的 `dirnames` 过滤改为：
```python
dirnames[:] = sorted(
    d for d in dirnames
    if d not in _EXCLUDED_DIRS and not is_code_wiki_tree(Path(dirpath) / d, wiki_root=wiki_root)
)
```

### A7. importlib 模块身份修复

**文件**：`search.py`、`graph.py`、`maintenance.py`（新建时）

三处 `_core` 加载块替换为：
```python
_core = importlib.util.module_from_spec(_core_spec)
_registered = sys.modules.setdefault("wiki_core", _core)
if _registered is not _core:
    _core = _registered
else:
    _core_spec.loader.exec_module(_core)
```

### A8. __init__.py 导出

**文件**：`skills/builtin/llm_wiki/scripts/__init__.py`

在 `_graph_query` 加载之后加：
```python
_maintenance = _load_module("wiki_maintenance", "maintenance.py")
```

导出区加：
```python
is_code_wiki_tree = _core.is_code_wiki_tree
migrate_legacy_llm_wiki = _core.migrate_legacy_llm_wiki
rebuild_index = _maintenance.rebuild_index
rotate_log = _maintenance.rotate_log
check_index_completeness = _maintenance.check_index_completeness
stale_sources = _maintenance.stale_sources
stale_pages = _maintenance.stale_pages
```

`__all__` 加以上名字。

---

## Part B：重写 code_wiki 确定性导出为人类可读

### B1. 删除旧函数

**文件**：`skills/builtin/code_wiki/scripts/core.py`

删除以下函数（整体删除）：
- `_connected_components(node_ids, edges)`
- `_partition_symbols(symbols, edges)`
- `_module_name(members, by_id, used)`

### B2. 新增 `_group_by_directory`

在删除位置加：

```python
def _top_dir(file_path: str) -> str:
    idx = file_path.find("/")
    return file_path[:idx] if idx > 0 else "(root)"

def _two_dir(file_path: str) -> str:
    parts = file_path.split("/")
    if len(parts) >= 3:
        return "/".join(parts[:2])
    return _top_dir(file_path)

def _group_by_directory(
    symbols: list[dict], max_modules: int
) -> list[tuple[str, list[int]]]:
    """Group symbols by directory path for human-readable module names."""
    threshold = max(5, len(symbols) // max_modules)
    top_groups: dict[str, list[int]] = {}
    for symbol in symbols:
        key = _top_dir(symbol["file_path"])
        top_groups.setdefault(key, []).append(int(symbol["id"]))

    modules: list[tuple[str, list[int]]] = []
    misc: list[int] = []
    for top, ids in sorted(top_groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(ids) > threshold:
            sub_groups: dict[str, list[int]] = {}
            for sid in ids:
                symbol = next(s for s in symbols if int(s["id"]) == sid)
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
        for _name, ids in modules[max_modules - 1:]:
            merged_misc.extend(ids)
        kept.append(("misc", sorted(merged_misc)))
        modules = kept

    modules.sort(key=lambda kv: (-len(kv[1]), kv[0]))
    return modules
```

### B3. 新增 `_extract_manifest`

在 `_group_by_directory` 之后加：

```python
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
        except Exception:
            pass
        manifest["commands"].append("`cd client && pnpm dev` — start frontend dev server")
        manifest["commands"].append("`cd client && pnpm test` — run frontend tests")
    if (root / "Dockerfile").is_file():
        manifest["dependencies"].append("Docker")
    return manifest
```

### B4. 新增 6 个 builder 函数

在 `_extract_manifest` 之后、`export_wiki_from_index` 之前加：

```python
def _build_readme(repo_name, repo_path, index, symbols, modules, degree, by_id,
                  generated_at, index_truncated, source_sha) -> str:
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
        lines += ["## Hub Symbols", "", "| Symbol | Kind | File | Degree |", "| --- | --- | --- | --- |"]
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
    lines += ["See [[architecture]] for the dependency diagram and [[getting-started]] for setup.", ""]
    fm = _page_frontmatter(
        title=f"{repo_name} — Overview", page_type="overview", date=date, tags=["overview"],
        sources=[], source_sha=source_sha, index_truncated=index_truncated)
    return fm + "\n".join(lines) + "\n"


def _build_architecture(modules, edges, module_of, by_id, degree,
                        date, source_sha, index_truncated) -> str:
    dep_counts: Counter[tuple[str, str]] = Counter()
    for src, dst, _label in edges:
        ms = module_of.get(src)
        md = module_of.get(dst)
        if ms and md and ms != md:
            dep_counts[(ms, md)] += 1
    module_names = [name for name, _ in modules]
    lines = ["# Architecture", "", "Module-level dependency graph (import/call edges > 5).", "",
             "```mermaid", "flowchart TD"]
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
        title="Architecture", page_type="architecture", date=date, tags=["architecture"],
        sources=[], source_sha=source_sha, index_truncated=index_truncated)
    return fm + "\n".join(lines) + "\n"


def _build_module_page(name, members, edges, module_of, degree, by_id,
                       date, source_sha, index_truncated, sibling) -> str:
    files = sorted({by_id[n]["file_path"] for n in members})
    classes = sorted({by_id[n]["name"] for n in members if by_id[n]["kind"] == "class"})
    lines = [
        f"# Module: {name}", "",
        f"Related: [[README]] · [[architecture]] · [[getting-started]] · [[{sibling}]]", "",
        f"**{len(members)} symbol(s)** across **{len(files)} file(s)**.", "",
    ]
    top = sorted(members, key=lambda n: (-degree[n], by_id[n]["name"]))[:10]
    if top:
        lines += ["## Key Symbols", "", "| Symbol | Kind | File | Degree |", "| --- | --- | --- | --- |"]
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
        title=f"Module: {name}", page_type="module", date=date, tags=["module"],
        sources=_module_sources(members, by_id), source_sha=source_sha, index_truncated=index_truncated)
    return fm + "\n".join(lines) + "\n"


def _build_class_diagram(inherits, mixins, scoped_names, degree, by_id,
                         edge_cap, date, source_sha, index_truncated) -> str:
    name_to_file: dict[str, str] = {
        s["name"]: s["file_path"] for s in by_id.values() if s["kind"] == "class"}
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
        lines = ["# Class Diagram", "",
                 "No resolved inheritance or mixin edges among indexed symbols."]
    lines += ["", "Related: [[architecture]] · [[README]] · [[getting-started]].", ""]
    fm = _page_frontmatter(
        title="Class Diagram", page_type="diagram", date=date, tags=["diagram"],
        sources=[], source_sha=source_sha, index_truncated=index_truncated)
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
        lines += ["## Environment", "", "Copy `.env.example` to `.env` and fill in the values.", ""]
    else:
        lines += ["## Environment", "",
                  "No `.env.example` found. Check the project README for required env vars.", ""]
    lines += ["See [[README]] for the tech stack and directory structure.", ""]
    fm = _page_frontmatter(
        title="Getting Started", page_type="getting-started", date=date, tags=["getting-started"],
        sources=[], source_sha=source_sha, index_truncated=index_truncated)
    return fm + "\n".join(lines) + "\n"
```

### B5. 重写 `export_wiki_from_index` 函数体

保留函数签名和 fallback 检查（migration + db_path + empty_index + unsupported_language），替换从 `by_id = ...` 到 `return {...}` 的全部代码体：

```python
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

    # README
    files.append(str(write_doc(repo_name, "README.md",
        _build_readme(repo_name, source_path, index, symbols, modules, degree, by_id,
                       generated_at, index_truncated, source_sha))))

    # architecture
    files.append(str(write_doc(repo_name, "architecture.md",
        _build_architecture(modules, index["edges"], module_of, by_id, degree,
                            date, source_sha, index_truncated))))

    # per-module
    for name, members in modules:
        sibling = next((other for other in module_names if other != name), "README")
        files.append(str(write_doc(repo_name, f"modules/{name}.md",
            _build_module_page(name, members, index["edges"], module_of, degree, by_id,
                               date, source_sha, index_truncated, sibling))))

    # class diagram
    files.append(str(write_doc(repo_name, "diagrams/class-diagram.md",
        _build_class_diagram(index["inherits"], index["mixins"], scoped_names, degree, by_id,
                             int(SKILLS_TOOLING["code_wiki_export_max_class_edges"]),
                             date, source_sha, index_truncated))))

    # sequences (LLM-owned stub)
    seq_fm = _page_frontmatter(title="Sequence Diagrams", page_type="diagram", date=date,
                               tags=["diagram"], sources=[], source_sha=source_sha,
                               index_truncated=index_truncated)
    files.append(str(write_doc(repo_name, "diagrams/sequences.md",
        seq_fm + "# Sequence Diagrams\n\n"
        "Runtime call flow is not representable from a static AST index.\n\n"
        "Related: [[architecture]] · [[README]] · [[getting-started]].\n")))

    # getting-started
    files.append(str(write_doc(repo_name, "getting-started.md",
        _build_getting_started(source_path, date, source_sha, index_truncated))))

    # state
    state = {
        "repo_name": repo_name, "generated_at": generated_at,
        "generator": "code_intel_export", "source_db": str(path),
        "source_path": source_path, "source_sha": source_sha,
        "symbols": len(symbols), "total_symbols": index["total_symbols"],
        "total_files": index["total_files"], "symbols_capped": index["symbols_capped"],
        "excluded_symbols": index["excluded_symbols"],
        "index_truncated": bool(index_truncated), "edges": len(index["edges"]),
        "grouping_engine": "directory", "modules_documented": module_names,
    }
    files.append(str(write_doc(repo_name, ".codewiki-state.json",
        json.dumps(state, ensure_ascii=False, indent=2))))

    # index/log/SCHEMA (保留现有 _write_index/_append_log/_write_schema 不变)
    files.append(str(_write_index(repo_name, modules=modules, by_id=by_id, degree=degree,
                                  generated_at=generated_at, source_sha=source_sha,
                                  index_truncated=index_truncated)))
    files.append(str(_append_log(repo_name, generated_at=generated_at, source_sha=source_sha,
                                 module_count=len(modules), symbol_count=len(symbols),
                                 index_truncated=index_truncated)))
    files.append(str(_write_schema(repo_name)))

    return {
        "fallback": False, "generator": "code_intel_export", "repo_name": repo_name,
        "db_path": str(path), "source_path": source_path, "source_sha": source_sha,
        "symbols": len(symbols), "total_symbols": index["total_symbols"],
        "total_files": index["total_files"], "symbols_capped": index["symbols_capped"],
        "excluded_symbols": index["excluded_symbols"],
        "index_truncated": bool(index_truncated), "edges": len(index["edges"]),
        "modules": module_names, "grouping_engine": "directory", "files": files,
    }
```

### B6. _write_index 更新

在 `_write_index` 的 Overview 节加 `getting-started` 行：

```python
# BEFORE:
"- [[README]] — Project overview, hub symbols and module map",

# AFTER:
"- [[README]] — Project overview, tech stack and directory map",
"- [[getting-started]] — Setup and commands",
```

### B7. SKILL.md step 0

**文件**：`skills/builtin/code_wiki/SKILL.md`

将 step 0 的描述从 "Prefer the deterministic export" 改为 "Build the structural wiki from the code_intel index"——产出结构骨架（目录图 + 模块摘要 + 类图 + 入门），零 LLM。step 0.5（可选）"Deepen with LLM"——agent 读结构 wiki + 源码，给关键模块页补散文叙述。

---

## Part C：llm_wiki 确定性维护

### C1. 新建 maintenance.py

**文件**：`skills/builtin/llm_wiki/scripts/maintenance.py`（新建）

加载 core 的 importlib 块用 A7 的修复模式。包含四个函数：

- `rebuild_index(wiki_root=None)`：遍历 `_iter_pages(wiki_root)` 的 frontmatter（type/title/summary），按 type 分节重建 `index.md`。保留 `<!-- manual -->` 段。用 `yaml.safe_load` 解析 frontmatter（fallback 纯文本）。summary 取 frontmatter `summary` 字段或 body 首行非标题文本（≤120 字符）。
- `rotate_log(wiki_root=None)`：读 `log.md`，统计 `## [` 开头行数，>500 时 rename 为 `log-YYYY.md`（YYYY 取最后一行的日期），写回 header。
- `check_index_completeness(wiki_root=None)`：读 `index.md` 的 `[[wikilink]]` 和 `](path.md)` 链接目标，对比 `_iter_pages` 的 stem 列表，返回 `{"missing_from_index": [...], "extra_in_index": [...]}`。
- `stale_pages(max_age_days=90, wiki_root=None)`：遍历页面 frontmatter `updated` 字段，解析为 date，<today-90 天的加入 stale 列表。

`_iter_pages(wiki_root, include_raw=False)`：`os.walk` 遍历 `.md` 文件，排除 `_EXCLUDED_DIRS` 和 `is_code_wiki_tree`，排除 root 级 `SCHEMA.md`/`index.md`/`log.md`（除非 `include_raw=True`）。

### C2. search.py lint 填充

在 `lint_wiki` 的 broken_links 循环之后、graph 指标之前加：

```python
    try:
        report["index_completeness"] = _maint.check_index_completeness(wiki_root=wiki_root)
    except Exception as exc:
        report["errors"].append(f"index_completeness unavailable: {exc}")
    try:
        report["stale_pages"] = _maint.stale_pages(wiki_root=wiki_root)
    except Exception as exc:
        report["errors"].append(f"stale_pages unavailable: {exc}")
```

report dict 初始化加 `"stale_pages": []`。

### C3. search.py 加载 maintenance

在 `_graph_query` 加载之后加（用 A7 的 importlib 修复模式）：
```python
_maint_spec = importlib.util.spec_from_file_location(
    "wiki_maintenance", str(_scripts_dir / "maintenance.py"))
_maint = importlib.util.module_from_spec(_maint_spec)
sys.modules.setdefault("wiki_maintenance", _maint)
_maint_spec.loader.exec_module(_maint)
```

### C4. Mermaid lint（KB 页面可含 Mermaid 图）

KB 页面本身是 markdown，用户可以写 ```mermaid 代码块（GitHub 原生渲染）。C4 给 lint 加静态校验，并在 SKILL.md 文档化。

> **前置确认**：`search.py` 已 `import re`（第 6 行）和 `from config.features import SKILLS_TOOLING`（第 14 行），`_mermaid_issues` 直接用，不需额外 import。

**文件**：`skills/builtin/llm_wiki/scripts/search.py`

**步骤 1**：在 `lint_wiki` 函数定义之前（`def lint_wiki()` 的上方）插入 `_mermaid_issues` 函数：

```python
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
                    line for line in block
                    if re.search(r"^\s*[A-Za-z_][\w-]*\s*[\[\(\{]", line)
                ]
                if len(node_lines) > max_nodes:
                    issues.append({
                        "file": rel_path, "issue": "too_many_nodes",
                        "nodes": len(node_lines), "max": max_nodes,
                    })
                for line in block:
                    if re.search(r"\w+\[[^\"\]]*/[^\"\]]*\]", line):
                        issues.append({
                            "file": rel_path, "issue": "unquoted_slash_label",
                            "line": line.strip()[:120],
                        })
        index += 1
    return issues
```

**步骤 2**：在 `lint_wiki` 的 report dict 初始化中加 `"mermaid_issues"` 键。

找到 report dict（`report = {` 开头的那个 dict），在 `"large_pages": [],` 之后加一行：

```python
        "large_pages": [],
        "mermaid_issues": [],      # ← 新增
```

**步骤 3**：在 `lint_wiki` 的页面循环内，`large_pages` 检查之后、`except` 之前，加 `_mermaid_issues` 调用。

找到这段代码（页面循环的末尾）：

```python
            lines = content.split("\n")
            if len(lines) > 200:
                report["large_pages"].append({"file": rel_path, "lines": len(lines)})

        except Exception as e:
```

在 `if len(lines) > 200:` 块和 `except` 之间插入：

```python
            lines = content.split("\n")
            if len(lines) > 200:
                report["large_pages"].append({"file": rel_path, "lines": len(lines)})

            for issue in _mermaid_issues(rel_path, content):
                report["mermaid_issues"].append(issue)

        except Exception as e:
```

**文件**：`skills/builtin/llm_wiki/SKILL.md`

在 "## Available Tools" 表格之后、"## Resuming an Existing Wiki" 之前插入：

```markdown
## Mermaid Diagrams

KB pages may contain Mermaid diagrams inside standard fenced code blocks.
GitHub renders them natively. Follow these rules:

- Use a 4-backtick outer fence when embedding Mermaid inside a page that also
  contains other code blocks (avoids fence nesting issues).
- Cap at ~50 nodes per diagram; split larger structures into sub-diagrams.
- Quote node labels containing special characters: `A["Tool / Agent"]` not
  `A[Tool / Agent]`.
- Shape semantics: `[]` component, `[()]` storage, `{{}}` external service,
  `(())` entry/terminal; `-->` sync, `-.->` async.

`lint_wiki()` checks fence balance, node count, and unquoted slash labels.
```

**测试**（`tests/skills/builtin/llm_wiki/test_maintenance.py`）：

```python
def test_lint_reports_mermaid_unterminated_fence(wiki: Path):
    (wiki / "entities" / "apple.md").write_text(
        "---\ntitle: Apple\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-01-01\ntags: [x]\n"
        "---\n\nApple.\n\n```mermaid\nflowchart TD\n  A --> B\n",
        encoding="utf-8",
    )

    report = search.lint_wiki()
    issues = [
        item for item in report["mermaid_issues"]
        if Path(item["file"]).as_posix() == "entities/apple.md"
    ]
    assert issues
    assert issues[0]["issue"] == "unterminated_mermaid_fence"
```

---

## 测试更新

### test_export_from_index.py

| 测试 | 改动 |
|---|---|
| `test_export_generates_the_full_document_tree` | 文件列表加 `"getting-started.md"`；`"Hub symbols"` → `"Hub Symbols"` |
| `test_module_names_use_the_deepest_half_covering_directory` | 删除（`_module_name` 已删）；替换为 `test_directory_grouping_produces_semantic_names`，调用 `_group_by_directory`，断言 `"fleet" in names` |
| `test_a_capped_index_samples_every_top_level_directory` | `"sampled across top-level directories"` → `"(sampled)"` |
| `test_a_truncated_index_build_is_labelled` | `"TRUNCATED by the indexer"` → `"truncated"` 小写匹配 |
| `test_the_wiki_scope_excludes_tests_and_vendored_copies` | `"Scope: tests, vendor and test files excluded (3 symbols)"` → `"Excluded (tests/vendor): 3 symbols"` |

### test_integration.py（新建或已有）

| 测试 | 断言 |
|---|---|
| `test_export_writes_frontmatter_index_log_schema_and_wikilinks` | README 含 frontmatter + `type: overview`；architecture 含 frontmatter；module 页含 frontmatter + `Related:` |
| `test_lint_code_wiki_passes_on_a_fresh_export` | errors/frontmatter/orphan/broken/stale/tag_audit 全空；index_completeness missing 为空 |
| `test_lint_flags_missing_frontmatter_and_broken_links` | 改一个 module 页去掉 frontmatter + 加 `[[ghost]]` → frontmatter_issues 和 broken_links 非空 |
| `test_default_path_uses_app_home` | `get_wiki_path() == APP_HOME / "wikis" / "code-wiki"` |
| `test_env_override` | `SHERRY_CODE_WIKI_DIR` env 覆盖 |
| `test_migrate_legacy_code_wiki_moves_a_state_marked_tree` | 旧 `src/data/wiki/<repo>/.codewiki-state.json` 移到新根；幂等 |

### test_scan_exclusions.py（新建）

| 测试 | 断言 |
|---|---|
| `test_lint_excludes_code_wiki_pages` | wiki 根下放 code_wiki 树（含 `.codewiki-state.json`）+ 2 个 KB 页 → `total_pages == 2`，orphan 不含 code_wiki 页 |
| `test_search_excludes_code_wiki_pages` | `search_wiki("orphan")` 不命中 code_wiki 的 `pkg.md` |
| `test_graph_excludes_code_wiki_pages` | `build_wiki_graph()` 的 nodes == 2 |

### test_maintenance.py（新建）

| 测试 | 断言 |
|---|---|
| `test_default_path_uses_app_home` | `get_wiki_path() == APP_HOME / "wikis" / "llm-wiki"` |
| `test_env_override` | `SHERRY_WIKI_DIR` env 覆盖 |
| `test_migrate_legacy_llm_wiki_moves_content` | 旧 `src/data/wiki/` 内容移到新根；幂等 |
| `test_rebuild_index_catalogs_pages` | 2 个页面 → index.md 含 `[[apple]]` 和 `[[battery]]` + summary |
| `test_rebuild_index_preserves_manual_blocks` | `<!-- manual -->curated note<!-- /manual -->` 保留 |
| `test_check_index_completeness_finds_missing_and_extra` | index 列 `[[apple]]` + `[[phantom]]`；文件有 apple + ghost → missing=`ghost`，extra=`phantom` |
| `test_rotate_log_is_a_noop_under_500` | 1 条 entry → rotated=False |
| `test_lint_reports_stale_pages` | `updated: 2000-01-01` → stale_pages 含该页 |
| `test_lint_reports_mermaid_unterminated_fence` | ```mermaid 无闭合 → mermaid_issues 非空 |
| `test_lint_reports_mermaid_unterminated_fence` | ```mermaid 无闭合 → mermaid_issues 非空 |
| `test_lint_reports_quality_and_contradiction_signals` | `confidence: low` + `contradictions: [ghost]` → quality_signals + contradictions 非空 |

> **已知坑**：Windows `os.path.relpath` 返回反斜杠，测试用 `Path(item["file"]).as_posix()` 做跨平台断言。

### 运行

```bash
python -m pytest -p no:randomly tests/skills/builtin/code_wiki/ tests/skills/builtin/llm_wiki/ tests/config/test_features_infra_side.py -q
```

---

## Hermes 对照

| | Hermes | Sherry（本计划后） |
|---|---|---|
| code_wiki 输出 | `~/.hermes/wikis/<repo>/` | `APP_HOME/wikis/code-wiki/<repo>/` |
| llm_wiki 输出 | `$WIKI_PATH`（默认 `~/wiki`） | `APP_HOME/wikis/llm-wiki/` |
| code_wiki 受众 | 人（LLM 散文） | 人（AST + 目录结构，零 LLM） |
| code_wiki 模块命名 | 人选（LLM step 3） | 目录路径（`agent/tools`→`agent-tools`） |
| 冲突 | 无（根分离） | 无（根分离 + 扫描排除） |
