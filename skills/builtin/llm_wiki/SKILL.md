---
name: llm-wiki
description: "Karpathy's LLM Wiki: build/query interlinked markdown KB."
when_to_use: "When the user wants to build, ingest into, query, or lint a persistent interlinked markdown knowledge base."
when_not_to_use: "For transient Q&A, one-off notes, code documentation (code-wiki), or when no curated wiki is wanted."
roles: [general, researcher, librarian]
version: 3.1.0
author: EMA AI Agent
license: MIT
metadata:
  tags: [wiki, knowledge-base, research, notes, markdown, rag-alternative]
  category: research
  related_skills: [obsidian, arxiv]
---

# Karpathy's LLM Wiki

Build and maintain a persistent, compounding knowledge base as interlinked markdown files.
Based on [Andrej Karpathy's LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).

Unlike traditional RAG (which rediscovers knowledge from scratch per query), the wiki
compiles knowledge once and keeps it current. Cross-references are already there.
Contradictions have already been flagged. Synthesis reflects everything ingested.

**Division of labor:** The human curates sources and directs analysis. The agent
summarizes, cross-references, files, and maintains consistency.

## When This Skill Activates

Use this skill when the user:
- Asks to create, build, or start a wiki or knowledge base
- Asks to ingest, add, or process a source into their wiki
- Asks a question and an existing wiki is present at the configured path
- Asks to lint, audit, or health-check their wiki
- References their wiki, knowledge base, or "notes" in a research context

## Wiki Directory Structure

All paths are computed dynamically by the scripts: `APP_HOME/wikis/llm-wiki/` by default
(`SHERRY_WIKI_DIR` or `SKILLS_TOOLING["llm_wiki_home"]` overrides it). Adding
`--name <wiki>` (or `set_wiki_namespace()`) resolves to
`APP_HOME/wikis/llm-wiki-<wiki>/`, so pages, graphs and logs stay isolated.
Legacy `src/data/wiki/` content is migrated automatically by `init_wiki()`.

```json
{
  "wiki": {
    "root": ["SCHEMA.md", "index.md", "log.md"],
    "raw": {
      "description": "Raw sources (read-only, never modified)",
      "articles": "Web articles / online sources",
      "papers": "Papers / research reports",
      "transcripts": "Transcripts / interviews",
      "assets": "Images / attachment resources"
    },
    "entities": "Entity profiles (people/orgs)",
    "concepts": "Concept/topic analyses",
    "comparisons": "Side-by-side comparisons",
    "queries": "Filed query results"
  }
}
```

## Quick Start

### Inspect the Wiki path and structure

```python
from skills.builtin.llm_wiki.scripts import get_wiki_path, print_structure

print(f"Wiki path: {get_wiki_path()}")
print(f"Directory structure: {print_structure()}")
```

### Initialize the Wiki

```python
from skills.builtin.llm_wiki.scripts import init_wiki

result = init_wiki()
print(result)
```

### Search the Wiki

```python
from skills.builtin.llm_wiki.scripts import search_wiki

results = search_wiki("keyword")
for r in results:
    print(f"{r['file']} — {r['matches']} matches")
```

### Health Check

```python
from skills.builtin.llm_wiki.scripts import lint_wiki

report = lint_wiki()
print(report)
```

### Save a Raw Source

```python
from skills.builtin.llm_wiki.scripts import save_source

result = save_source("source content", category="articles", filename="my-source.md")
print(result)
```

`save_source` is unchanged (text only). For PDF / image / audio / video / docx /
xlsx / markdown payloads use the additive binary path:

```python
from skills.builtin.llm_wiki.scripts import save_binary_source

result = save_binary_source(
    pdf_bytes, "pdf", source_url="https://example.test/paper.pdf", filename="paper.pdf"
)
```

It extracts text with the skill's own extractors (mineru / pypdf / pdftotext for
PDF, `image_to_text` for images, `speech_to_text` for audio,
`video_text_to_text` for video, stdlib ZIP/XML readers for docx/xlsx), runs one
auxiliary-LLM semantic pass (fail-open), writes `raw/<category>/<name>.md` with
the optional `extracted_entities` / `extracted_relations` frontmatter, and
refreshes the explicit graph.

### Graph queries

`search_wiki(keyword, *, type=None, tag=None, confidence=None, limit=20)` still
starts from grep, but filters by frontmatter and, when the graph DB is present,
ranks hits by degree and exposes neighbours. `query_graph` keeps the plain token
path by default; `sources_only=True`, `relevance=True` and `semantic=True` are
separate opt-ins (semantic recall needs embeddings and fails open otherwise).
Prefer the graph queries when the question is about structure, not matching lines:

```python
from skills.builtin.llm_wiki.scripts import (
    build_wiki_graph,
    path,
    god_nodes,
    explain,
    communities,
    query_graph,
)

build_wiki_graph()  # incremental (mtime); also runs automatically
result = path("Apple", "Battery")  # undirected shortest path + edge confidence
hubs = god_nodes(10)  # degree-ranked entities/concepts
node = explain("Apple")  # neighbours + confidence split + source files
clusters = communities()  # Louvain (networkx) or connected components
subgraph = query_graph("Apple and its suppliers")  # NL → nodes + 1-hop edges
```

The graph is derived from the markdown: `[[wikilinks]]`, `[inline links](...)`
and `` `code-span` `` mentions are EXTRACTED edges; `[[Target|INFERRED]]` and
frontmatter `extracted_relations` carry the stated confidence. The DB lives at
`wikis/llm-wiki/.wiki_graph.db`; it is disposable and rebuilt from markdown.
`networkx` is optional — without it, communities degrade to connected components.

## Namespaces, entity stubs and publishing

Every CLI subcommand accepts `--name <wiki>` in addition to `--tenant`; the
namespace is set once per command, so all path helpers, graph queries and
maintenance operations stay in the same isolated tree. The default root is
unchanged. Programmatic callers can use `set_wiki_namespace()` /
`reset_wiki_namespace()` (or pass `wiki_root=` explicitly).

Binary ingest also creates minimal `entities/` stubs from `extracted_entities`
(L11). Stubs carry frontmatter, a source backlink and a visible "verify me"
marker; existing pages are never overwritten.

Same-topic contradictory claims can be detected with an auxiliary LLM pass:

```python
from skills.builtin.llm_wiki.scripts import detect_contradictions

report = detect_contradictions()          # writes contradictions frontmatter
preview = detect_contradictions(dry_run=True)  # report only
```

The pass groups pages by `topic` frontmatter (falling back to directory),
writes symmetric `contradictions` / `contradiction_notes` frontmatter and is
idempotent. `lint_wiki()` already reports these targets.

Finally, `export_wiki()` publishes a deterministic snapshot:

```python
from skills.builtin.llm_wiki.scripts import export_wiki

export_wiki(target=path, mode="github")   # Home.md + flattened pages
export_wiki(target=path, mode="repo")     # preserved paths + README.md chapter entry
```

CLI equivalents: `python -m skills.builtin.llm_wiki contradictions detect
[--dry-run]` and `export --target DIR --mode {github,repo} [--clean]
[--include-raw]`. Export never writes inside the source wiki and rewrites
internal links to exported page names. Repository mode emits a `README.md`
that `scripts/sync_wiki.py::discover_chapters` can publish as a chapter.

Auto-generated entity pages can be expanded on demand with
`enrich_entity_pages()` (also `enrich --max-pages N`). It reads the source
documents already linked from each stub, asks the skill's auxiliary LLM for a
grounded summary and a verbatim evidence quote, and only rewrites pages still
carrying the auto-generated marker. Model failure is fail-open: the page stays
untouched and the run reports `failed`. This is opt-in; ingestion and the
no-model eval suites never call it.

## Architecture: Three Layers

```
wikis/llm-wiki/
├── SCHEMA.md           # Conventions, structure rules, domain config
├── index.md            # Sectioned content catalog with one-line summaries
├── log.md              # Chronological action log (append-only, rotated yearly)
├── raw/                # Layer 1: Immutable source material
│   ├── articles/       # Web articles, clippings
│   ├── papers/         # PDFs, arxiv papers
│   ├── transcripts/    # Meeting notes, interviews
│   └── assets/         # Images, diagrams referenced by sources
├── entities/           # Layer 2: Entity pages (people, orgs, products, models)
├── concepts/           # Layer 2: Concept/topic pages
├── comparisons/        # Layer 2: Side-by-side analyses
└── queries/            # Layer 2: Filed query results worth keeping
```

**Layer 1 — Raw Sources:** Immutable. The agent reads but never modifies these.
**Layer 2 — The Wiki:** Agent-owned markdown files. Created, updated, and cross-referenced by the agent.
**Layer 3 — The Schema:** `SCHEMA.md` defines structure, conventions, and tag taxonomy.

## Available Tools in This Project

| Operation | Available tool | Notes |
|-----------|----------------|-------|
| Read a file | `read_file` | Read any file's contents |
| Write a file | `write_file` | Create or overwrite a file |
| Append to a file | `write_file(append=true)` | Append content to the end of a file |
| Modify a file | `patch_file` | Replace specified content in a file |
| Run commands | `terminal` | Execute shell commands (create dirs, move files, ...) |
| Run Python | `terminal` | Execute Python code (call the scripts; `python_repl` cannot import) |
| Web search | `web(action="search")` | Search the web |
| Search memory | `_message_search_tool` | Search past conversation history |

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
For real syntax validation, `scripts/checks/check_mermaid.py` parses every
Mermaid block with `mermaid.parse()` through `client/scripts/check-mermaid.mjs`
(JSDOM shim, no browser/puppeteer needed) — run it as an advisory gate, or
add `--strict` to fail on parse errors. It checks syntax, not rendering.

## Resuming an Existing Wiki (CRITICAL — do this every session)

When the user has an existing wiki, **always orient yourself before doing anything**:

① **Read `SCHEMA.md`** — understand the domain, conventions, and tag taxonomy.
② **Read `index.md`** — learn what pages exist and their summaries.
③ **Scan recent `log.md`** — read the last 20-30 entries to understand recent activity.

```python
from skills.builtin.llm_wiki.scripts import get_wiki_path

wiki = get_wiki_path()
# Read using the read_file tool
# read_file(str(wiki / "SCHEMA.md"))
# read_file(str(wiki / "index.md"))
# read_file(str(wiki / "log.md"), offset=<last 30 lines>)
```

Only after orientation should you ingest, query, or lint. This prevents:
- Creating duplicate pages for entities that already exist
- Missing cross-references to existing content
- Contradicting the schema's conventions
- Repeating work already logged

## Initializing a New Wiki

When the user asks to create or start a wiki:

1. Call `init_wiki()` to create the directory structure
2. Ask the user what domain the wiki covers — be specific
3. Write `SCHEMA.md` customized to the domain (see template below)
4. Write initial `index.md` with sectioned header
5. Write initial `log.md` with creation entry
6. Confirm the wiki is ready and suggest first sources to ingest

### SCHEMA.md Template

Adapt to the user's domain. The schema constrains agent behavior and ensures consistency:

```markdown
# Wiki Schema

## Domain
[What this wiki covers — e.g., "witch-island-history", "AI/ML research", "personal health"]

## Conventions
- File names: lowercase, hyphens, no spaces (e.g., `witch-island-history.md`)
- Every wiki page starts with YAML frontmatter (see below)
- Use `[[wikilinks]]` to link between pages (minimum 2 outbound links per page)
- When updating a page, always bump the `updated` date
- Every new page must be added to `index.md` under the correct section
- Every action must be appended to `log.md`
- **Provenance markers:** On pages that synthesize 3+ sources, append `^[raw/articles/source-file.md]`
  at the end of paragraphs whose claims come from a specific source.

## Frontmatter
  ```yaml
  ---
  title: Page Title
  created: YYYY-MM-DD
  updated: YYYY-MM-DD
  type: entity | concept | comparison | query | summary
  tags: [from taxonomy below]
  sources: [raw/articles/source-name.md]
  # Optional quality signals:
  confidence: high | medium | low
  contested: true
  contradictions: [other-page-slug]
  ---
  ```

### raw/ Frontmatter

```yaml
---
source_url: https://example.com/article
ingested: YYYY-MM-DD
sha256: <hex digest of the raw content below the frontmatter>
---
```

## Tag Taxonomy
[Define 10-20 top-level tags for the domain. Add new tags here BEFORE using them.]

Rule: every tag on a page must appear in this taxonomy. If a new tag is needed,
add it here first, then use it. This prevents tag sprawl.

## Page Thresholds
- **Create a page** when an entity/concept appears in 2+ sources OR is central to one source
- **Add to existing page** when a source mentions something already covered
- **DON'T create a page** for passing mentions, minor details, or things outside the domain
- **Split a page** when it exceeds ~200 lines — break into sub-topics with cross-links
- **Archive a page** when its content is fully superseded — move to `_archive/`, remove from index

## Entity Pages
One page per notable entity. Include:
- Overview / what it is
- Key facts and dates
- Relationships to other entities ([[wikilinks]])
- Source references

## Concept Pages
One page per concept or topic. Include:
- Definition / explanation
- Current state of knowledge
- Open questions or debates
- Related concepts ([[wikilinks]])

## Comparison Pages
Side-by-side analyses. Include:
- What is being compared and why
- Dimensions of comparison (table format preferred)
- Verdict or synthesis
- Sources

## Update Policy
When new information conflicts with existing content:
1. Check the dates — newer sources generally supersede older ones
2. If genuinely contradictory, note both positions with dates and sources
3. Mark the contradiction in frontmatter: `contradictions: [page-name]`
4. Flag for user review in the lint report
```

### index.md Template

```markdown
# Wiki Index

> Content catalog. Every wiki page listed under its type with a one-line summary.
> Read this first to find relevant pages for any query.
> Last updated: YYYY-MM-DD | Total pages: N

## Entities
<!-- Alphabetical within section -->

## Concepts

## Comparisons

## Queries
```

### log.md Template

```markdown
# Wiki Log

> Chronological record of all wiki actions. Append-only.
> Format: `## [YYYY-MM-DD] action | subject`
> Actions: ingest, update, query, lint, create, archive, delete
> When this file exceeds 500 entries, rotate: rename to log-YYYY.md, start fresh.

## [YYYY-MM-DD] create | Wiki initialized
- Domain: [domain]
- Structure created with SCHEMA.md, index.md, log.md
```

## Core Operations

### 1. Ingest

When the user provides a source (URL, file, paste), integrate it into the wiki:

① **Capture the raw source:**
   - URL → use `web(action="fetch", url=…)` to get content, then `save_source()` to store
   - Pasted text → use `save_source()` to store
   - Name the file descriptively

② **Discuss takeaways** with the user.

③ **Check what already exists** — read `index.md` to find existing pages.

④ **Write or update wiki pages:**
   - **New entities/concepts:** Create pages only if they meet the Page Thresholds
   - **Existing pages:** Add new information, update facts, bump `updated` date
   - **Cross-reference:** Every page must link to at least 2 other pages via `[[wikilinks]]`
   - **Tags:** Only use tags from the taxonomy in SCHEMA.md

⑤ **Update navigation:**
   - `save_source()` / `save_binary_source()` already append to `log.md` and rebuild `index.md`
     by default (`auto_maintain=True`); only do this manually when that flag is disabled
   - Update "Total pages" count and "Last updated" date if maintaining the index by hand

⑥ **Report what changed.**

### 2. Query

When the user asks a question about the wiki's domain:

① **Read `index.md`** to identify relevant pages.
② **Read the relevant pages** using `read_file`.
③ **Synthesize an answer** from the compiled knowledge. Cite the wiki pages.
④ **File valuable answers** — create a page in `queries/` or `comparisons/`.
⑤ **Update log.md.**

### 3. Deep Research

When the user asks for a researched answer that needs fresh web material:

① **Decompose** the question into 3–5 focused search sub-queries.
② For each sub-query, call `web(action="search")` and pick 2–3 relevant results.
③ Call `web(action="fetch", url=…)` to retrieve each result's full text.
④ Store each result with `save_search_result(url, content, query=sub_query)`.
⑤ Continue the normal Ingest flow: write/update wiki pages, cross-reference, and append to `log.md`.
⑥ Ensure `log.md` records `deep_research | <original question>` with the number of sources ingested.

The script layer never imports the web tool. The agent performs web calls; scripts only
persist the fetched sources with `research_query` and `source_type: web_search` provenance.

### 4. Lint

When the user asks to lint, health-check, or audit the wiki:

```python
from skills.builtin.llm_wiki.scripts import lint_wiki

report = lint_wiki()
# Check orphan_pages, broken_links, frontmatter_issues, large_pages, etc.
# lint_wiki(format="markdown") renders severity groups for humans;
# scripts/checks/check_llm_wiki.py runs the same check as an advisory CI gate.
```

① **Orphan pages:** Pages with no inbound wikilinks or inline links.
② **Broken links:** `[[wikilinks]]` and `[inline links](...)` pointing to non-existent pages.
③ **Index completeness:** Compare filesystem against index entries.
④ **Frontmatter validation:** Check required fields.
⑤ **Stale content:** Pages with `updated` date >90 days old.
⑥ **Contradictions:** Pages with conflicting claims.
⑦ **Quality signals:** Pages with `confidence: low`.
⑧ **Page size:** Flag pages over 200 lines.
⑨ **Tag audit:** Flag tags not in SCHEMA.md taxonomy.
⑩ **Crossrefs and provenance:** `crossref_issues` flags non-raw pages with fewer than two outbound links; `provenance_issues` flags missing `raw/...` markers.
⑪ **Log rotation:** If log.md exceeds 500 entries, rotate it.
⑫ **Report findings** grouped by severity (High / Medium / Low).
⑬ **Append to log.md.**

## Pitfalls

- **Never modify files in `raw/`** — sources are immutable. Corrections go in wiki pages.
- **Always orient first** — read SCHEMA + index + recent log before any operation.
- **Always update index.md and log.md** — skipping this makes the wiki degrade.
- **Don't create pages for passing mentions** — follow the Page Thresholds.
- **Don't create pages without cross-references** — every page needs 2+ `[[wikilinks]]`.
- **Frontmatter is required** — enables search, filtering, and staleness detection.
- **Tags must come from the taxonomy** — freeform tags decay into noise.
- **Keep pages scannable** — split pages over 200 lines.
- **Rotate the log** — when log.md exceeds 500 entries.
- **Handle contradictions explicitly** — don't silently overwrite.

## Degradation

Every layer is local-failure tolerant:

- `scripts/__init__.py` imports each module independently; a broken module is
  replaced by a degraded empty-shell API instead of failing the whole package.
- Optional `numpy`, `yaml` and `atomic_write_text` have local fallbacks; vector
  recall disables itself, frontmatter falls back to JSON, and writes use
  `Path.write_text`.
- `ingest`, `entities`, `enrich`, `graph`, `graph_query`, `search`,
  `maintenance`, `export` and `contradictions` skip one bad page/file and keep
  the rest of the batch.
- The CLI always emits structured JSON for bad namespaces or command failures,
  never a raw traceback. Partial exports report `degraded: true` and `errors`.
- Every layer logs through the repository Loguru logger (`from loguru import
  logger`): entry, counts and success summaries at `debug`; recoverable skips
  and fallbacks at `warning`; setup or CLI hard failures at `error`.
