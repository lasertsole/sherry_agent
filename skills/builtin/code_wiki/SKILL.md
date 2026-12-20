---
name: code-wiki
description: "Generate wiki docs + Mermaid diagrams for any codebase. Use when the user asks to document a codebase, generate architecture diagrams, or create a structured wiki for a repo."
when_to_use: "When the user asks for a repo overview, architecture diagrams, or an onboarding wiki for a local or remote codebase."
when_not_to_use: "For single-file/function docs, a quick API answer, strategic narrative, or code the user is actively changing."
---

# Code Wiki Skill

Generate a comprehensive wiki for any codebase — overview, architecture, per-module deep-dives, Mermaid class and sequence diagrams. Inspired by Google CodeWiki, but works on local repos, private repos, and any language. Uses only standard tools (shell, file reading/writing, search); no Docker, no external services, no extra dependencies.

This skill produces **reference documentation** (what/how). It does not produce strategic narrative (why — that's a different skill).

## When to Use

- User says "document this codebase", "generate a wiki", "make architecture diagrams"
- Onboarding to an unfamiliar repo and wants a structured reference
- User points at a GitHub URL and asks for documentation
- Need a stable artifact (markdown + Mermaid) that renders on GitHub

Do NOT use this for:
- Single-file or single-function documentation — just answer directly
- API reference for one specific endpoint — answer inline
- Strategic "why does this exist" narrative — different purpose
- Codebases the user is actively developing in this session — just answer questions as they come

## Quick Reference

| Step | Action |
|---|---|
| 0 | **Build the structural wiki from the code_intel index** (zero LLM); optionally deepen with LLM prose in 0.5, or fall back to the procedure below only when it reports `fallback` |
| 1 | Resolve target — local cwd, given path, or `git clone --depth 50 <url>` to a temp dir |
| 2 | Scan structure — `ls`, `find -maxdepth 3`, manifest files, README |
| 3 | Pick 8–10 modules to document |
| 4 | Write `README.md` (overview + module map) |
| 5 | Write `architecture.md` with Mermaid flowchart |
| 6 | Write per-module docs in `modules/` |
| 7 | Write `diagrams/class-diagram.md` (Mermaid classDiagram) |
| 8 | Write `diagrams/sequences.md` (Mermaid sequenceDiagram, 2–4 workflows) |
| 9 | Write `getting-started.md` |
| 10 | Write `api.md` if applicable, else skip |
| 11 | Write `.codewiki-state.json` |
| 12 | Report paths to user |

## Procedure

### 0. Build the structural wiki from the code_intel index

When the target repository is Python / TypeScript / TSX / JavaScript / Rust / Go,
build (or refresh) its code_intel index and export the wiki from it. This path is
deterministic, makes zero LLM calls, and produces the structural skeleton —
directory map, module summaries, class diagram, and getting-started guide —
in `README.md`, `getting-started.md`, `architecture.md`, `modules/*.md`,
`diagrams/class-diagram.md`, `diagrams/sequences.md`, plus `index.md`, `log.md`,
`SCHEMA.md`, and `.codewiki-state.json` with
`"generator": "code_intel_export"`.

```python
from pathlib import Path
from agent.tools.code_intel import CodeIndexer
from config.features.agent_side import CODE_INTEL
from skills.builtin.code_wiki.scripts.core import export_wiki_from_index

root = Path("<repo path>").resolve()
db_path = root / ".codeintel" / "index.db"  # honored only when SHERRY_CODE_INTEL_DB is unset
index = CodeIndexer(str(db_path), CODE_INTEL).index_directory(root)  # incremental
result = export_wiki_from_index(
    "<repo_name>",
    str(db_path),
    index_truncated=index.truncated,
    output_root=Path("<explicit output root>"),  # optional; None uses config/env
    link_style="markdown",  # or "wikilink" for legacy output
    chapter_mode=False,
    clean=False,
    incremental=False,
)
if result.get("fallback"):
    print(result["reason"])  # index_not_found / empty_index / unsupported_language
    # → continue with the LLM-driven procedure below
if index.truncated:
    print("WARNING: the indexer stopped at its time/file budget; the wiki is partial")
```

The same path is available as a CLI:

```bash
python -m skills.builtin.code_wiki --repo-root . --target wiki/demo \
  --link-style markdown --chapter-mode --clean --incremental
```

`--target` is an explicit output root and refuses to write inside the indexed
repository unless `--allow-repo-target` is passed. `--clean` removes module
pages that are no longer in the fresh export. `--incremental` keeps module
pages whose `sources` do not intersect the `git diff` from the previous
`source_sha`; README, diagrams, schema and state are always regenerated.

Module pages separate the exported symbol list from the analysis graph: the
list stays capped for size, while Overview, Typical Flow and Design Notes use a
larger full-index view. Hubs, call chains and module boundaries therefore come
from the whole scoped index, and the page says so explicitly when that view is
in use. Coverage metrics and export size are unchanged.

`export_wiki_from_index` never overwrites the existing path-management helpers
(`init_repo_wiki` / `get_repo_wiki_path` / ...); it is an independent entry point.
`diagrams/sequences.md` is intentionally a note: runtime call flow is not
representable from a static AST, so sequence diagrams stay LLM-generated.
An indexer timeout is NOT detectable from the DB alone, which is why
`index_truncated=index.truncated` matters: the README and
`.codewiki-state.json` then say the wiki is partial instead of implying full
coverage. For a large monorepo, rebuild with a larger
`code_intel_index_timeout_s` or index the subsystem you actually need.
Modules are grouped by directory path (semantic names like `agent-tools`),
recorded as `"grouping_engine": "directory"` in the state file.

### 0.5 Deepen with LLM (optional)

After the structural export, read the generated skeleton plus targeted source
files and improve the key pages with prose explanations. Keep the deterministic
directory/module structure and frontmatter; do not invent symbols that are not
in the code.

**Required pages** (edit only these unless the user expands scope):
`README.md`, `architecture.md`, `getting-started.md`, `modules/<name>/README.md`
(or `modules/<name>.md` in flat mode), `diagrams/class-diagram.md`, and
`diagrams/sequences.md`.

**Per-page prose schema** — every edited page must answer, in this order:

1. **Purpose** — what problem this module/page solves, in domain terms.
2. **Entry points** — exported functions, routes, CLI commands, or classes a reader can call.
3. **Mechanism** — the concrete control/data flow, including the names of real symbols.
4. **Pitfalls** — non-obvious constraints, failure modes, or ordering requirements.
5. **Related** — links to the other code_wiki pages that a reader should visit next.

**Evidence rule:** every claim that is not generated deterministically must carry
a `source:file:line` reference, e.g. `source:agent/tools/code_intel/indexer.py:257`.
Do not add a symbol, call path, or file that is absent from the code_intel index.

**Length cap:** keep each page under 200 lines (the lint gate flags larger
pages); keep LLM prose under 120 lines per module page so the export stays
skimmable.

**Required verification after edits:** run
`python scripts/checks/check_wiki_verify.py <wiki-dir> --strict` and
`python scripts/checks/check_mermaid.py --strict` from the repository root.
Fix every finding before reporting the wiki as complete.

### 1. Resolve the target

Capture this agent project's root first — it anchors where output is written. If
the host exports `REPO_ROOT`, use it; otherwise it is the cwd at skill entry
(never the repo being documented):

```bash
REPO_ROOT="${REPO_ROOT:-$PWD}"
```

For a GitHub URL:

```bash
WIKI_TMP=$(mktemp -d)
git clone --depth 50 <url> "$WIKI_TMP/repo"
cd "$WIKI_TMP/repo"
REPO_SHA=$(git rev-parse HEAD)
REPO_NAME=$(basename <url> .git)
```

For a local path (or cwd if none given):

```bash
cd <path>
REPO_SHA=$(git rev-parse HEAD 2>/dev/null || echo "uncommitted")
REPO_NAME=$(basename "$PWD")
```

Then set the output dir — under `APP_HOME/wikis/code-wiki` (in a checkout that is `${SHERRY_HOME:-$REPO_ROOT}/wikis/code-wiki`):

```bash
WIKI_ROOT="${WIKI_ROOT:-${SHERRY_HOME:-$REPO_ROOT}/wikis/code-wiki}"
OUTPUT_DIR="$WIKI_ROOT/$REPO_NAME"
mkdir -p "$OUTPUT_DIR/modules" "$OUTPUT_DIR/diagrams"
```

### 2. Scan repo structure

```bash
# Shallow tree first
ls -la

# Deeper tree, noise filtered
find . -type d \
  -not -path './wikis*' \
  -not -path './src/data/wiki*' \
  -not -path './wiki*' \
  -not -path './graphify-out*' \
  -not -path '*/\.*' \
  -not -path '*/node_modules*' \
  -not -path '*/venv*' \
  -not -path '*/__pycache__*' \
  -not -path '*/dist*' \
  -not -path '*/build*' \
  -not -path '*/target*' \
  -maxdepth 3 | sort
```

Then read the relevant manifests (`package.json`, `pyproject.toml`, `setup.py`, `Cargo.toml`, `go.mod`, `pom.xml`, `build.gradle`) and the project README.

The output tree MUST be pruned by every scan: `wikis/code-wiki/` (the generated wiki), legacy `src/data/wiki/` trees awaiting migration, root `wiki/`, and `graphify-out/`. If the documented repo is this agent project, those paths are inside the target; without the `-not -path` guards a rerun would document the previous wiki and nest it forever.


### 3. Pick modules to document

Cap initial pass at **8–10 modules**. Heuristics by language:

- Python: top-level packages (dirs with `__init__.py`), plus subsystem dirs
- JS/TS: `src/<subdir>`, top-level workspace dirs
- Rust: each crate in a workspace, or top-level `src/<module>` dirs
- Go: each top-level package directory
- Mixed/unfamiliar: top-level directories that contain source code (not config, not tests)

Prioritize by: imported-from count, LOC, mentions in README / top-level docs.

State the module list to the user before generating per-module docs on big repos. Never select the output tree (`$OUTPUT_DIR`, `wikis/code-wiki`, legacy `src/data/wiki`, root `wiki/`, `graphify-out/`) as a module or a scan source.

### 4. Write `README.md`

Read the actual project README plus the top 2–3 entry-point files. Use the `templates/README.md` template.

For link targets in local mode use relative paths. For cloned repos use `https://github.com/<owner>/<repo>/blob/<sha>/<path>` so links survive future commits.

### 5. Write `architecture.md`

Use the `templates/architecture.md` template.

**Mermaid shape semantics:**
- `[]` = component
- `[()]` = database / storage
- `{{}}` = external service
- `(())` = entry point or terminal
- `-->` = sync call, `-.->` = async/event

Cap at ~20 nodes per diagram. Split into sub-diagrams if larger.

### 6. Write per-module docs in `modules/`

For each selected module, inspect its layout with `ls`, identify 3–5 most important files, then read those files (use offset/limit to read only what you need; prefer search for specific symbols).

Use the `templates/module.md` template.

### 7. Write `diagrams/class-diagram.md`

Pick the 5–10 most important classes/types, read them, then write a Mermaid `classDiagram`.

For languages without classes (Go, C, Rust): use the diagram for struct relationships, or skip and explain in prose in architecture.md. Don't force-fit.

### 8. Write `diagrams/sequences.md`

Pick 2–4 of the most important workflows. Trace each call path through the code, then write a Mermaid `sequenceDiagram`.

Don't invent participants. Every box must correspond to a real component the reader can find in the code.

### 9. Write `getting-started.md`

Use the `templates/getting-started.md` template. Fill from manifest files + README.

### 10. Write `api.md` (skip if not applicable)

Only write this if the project is a library or API server. Document each public entry with signature, parameters, return type, one-line description. Group by category.

### 11. Write the state file

```json
{
  "repo_name": "<REPO_NAME>",
  "source_path": "<PWD>",
  "source_sha": "<REPO_SHA>",
  "generated_at": "<ISO timestamp>",
  "generator": "code-wiki skill v0.1.0",  // or "code_intel_export"
  "modules_documented": []
}
```

### 12. Report to user

State exactly what was generated and where:

```
Generated wiki at wikis/code-wiki/<repo-name>/:
  README.md                   project overview, module map
  architecture.md             system architecture + flowchart
  getting-started.md          setup, first run, workflows
  modules/<N files>           per-module deep-dives
  diagrams/class-diagram.md   Mermaid class diagram
  diagrams/sequences.md       Mermaid sequence diagrams
```

## Scope Control

- Initial scan: max depth 3 directories
- Per-module docs: cap at 10 modules unless user expands scope
- Per-file reads: prefer search for symbols + offset/limit over full reads
- Skip vendored code (`vendor/`, `third_party/`, generated code, `_pb2.py`, `.min.js`)
- Skip the output tree (`$OUTPUT_DIR` / `wikis/code-wiki` / legacy `src/data/wiki`), root `wiki/`, and `graphify-out/` in every scan and module pick

## Re-Run / Update

If `.codewiki-state.json` already exists at the target path:

- Read it for previous SHA and module list
- If source SHA matches: ask user if they want to regenerate or skip
- If SHA differs: run with `--incremental` to regenerate only modules whose
  `sources` intersect `git diff --name-only <old-sha> HEAD`; add `--clean` to
  remove modules that disappeared from the index
- Run `python scripts/checks/check_wiki_staleness.py <wiki-dir>` afterwards to
  report any exported page that still points at a changed source

## Pitfalls

- **Fabricating components.** Every diagram node and claimed function call must be in the source. Read before writing.
- **Generic AI prose.** "This module is responsible for..." is content-free. Say what it actually does in domain-specific terms.
- **Restating code as prose.** A doc that paraphrases function signatures is worse than just linking to the function.
- **Mermaid > 50 nodes** don't render legibly. Split them.
- **Documenting tests, generated code, or vendored deps** as if they were product code. Skip them.
- **Writing into the documented repo without asking.** Default output lives in this agent project under `APP_HOME/wikis/code-wiki/`. Only write into the target repo when explicitly requested.
- **Scanning the output tree.** A `find`/module pick that includes `wikis/code-wiki/`, legacy `src/data/wiki/`, root `wiki/`, or `graphify-out/` will document the previous wiki and nest it on every rerun. Always prune those paths.
- **Mermaid special chars need quotes:** `A["Tool / Agent"]` not `A[Tool / Agent]`. `<br>` for line breaks inside a node.
- **Nested code fences.** When writing markdown that contains a Mermaid block, use 4-backtick outer fences.
- **classDiagram generics** render as `~T~` (e.g. `List~Tool~`), not `<T>`.
- **GitHub Mermaid theme is fixed** — don't include `%%{init: ...}%%` blocks.

## Verification

After writing, verify:

1. Run `python scripts/checks/check_wiki_verify.py <wiki-dir> --strict`: sources
   resolve, Mermaid symbols exist, fences balance, and markdown mode has no
   `[[wikilink]]` leftovers.
2. Run `python scripts/checks/check_wiki_staleness.py <wiki-dir>`: changed
   sources are reflected in the exported pages.
3. Run `python scripts/checks/check_mermaid.py --strict`: Mermaid syntax parses
   without a browser.
4. Confirm the expected files exist — README.md, architecture.md,
   getting-started.md, .codewiki-state.json, modules/, diagrams/.
5. Confirm the module count matches the state file and 2–3 source links resolve.

## Degradation

`export_wiki_from_index()` never lets an optional layer abort the whole export:

- A missing or unreadable index returns a structured `fallback` report.
- Invalid export limits fall back to safe defaults from `_EXPORT_LIMIT_DEFAULTS`.
- `_clean_stale_modules()` records one failed delete and continues.
- A failed module page is skipped; a failed diagram/entry builder writes a placeholder.
- Auxiliary pages and `.codewiki-state.json` record failures in `errors`; the
  report sets `degraded: true`. Text-mode CLI prints the non-fatal error count.
- Every layer logs through the repository Loguru logger (`from loguru import
  logger`): entry, counts and success summaries at `debug`; recoverable skips
  and fallbacks at `warning`; setup or CLI hard failures at `error`.
