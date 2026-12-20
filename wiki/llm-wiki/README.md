# 🧠 LLM Wiki Graph Layer

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> The design companion to the `llm_wiki` skill: how the explicit graph, the
> multimodal ingest path, and the graph-algorithm queries fit beside the
> markdown knowledge base without changing it.

Source of truth: `skills/builtin/llm_wiki/scripts/{core,ingest,search,graph,graph_query,maintenance,entities,contradictions,export}.py`,
`skills/builtin/llm_wiki/SKILL.md`, and
`config/features/infra_side/skills_tooling.py`.

## Markdown stays the source of truth

The wiki remains a directory of interlinked markdown files. The graph is
DERIVED: `scripts/graph.py` writes `wikis/llm-wiki/.wiki_graph.db` (disposable,
rebuilt from markdown) with four tables — `wiki_nodes`, `wiki_edges`,
`wiki_graph_meta`, and `wiki_node_vectors` for optional semantic recall. The default root is `APP_HOME/wikis/llm-wiki/`; path helpers
take an optional `tenant` — `default` keeps that legacy root, while other
tenants resolve to `APP_HOME/wikis/llm-wiki/<tenant>/` and are validated before
any file is read or written. `init_wiki()`
migrates legacy `src/data/wiki/` content and scans skip adjacent code_wiki trees
marked by `.codewiki-state.json`. `scripts/maintenance.py` adds deterministic
index rebuild, log rotation, completeness, and stale-page checks. `save_source`, `search_wiki`, `init_wiki` and `lint_wiki`
keep positional compatibility (L1) and only gained an optional trailing
`tenant` argument; the graph is an additive layer.

| Edge source | `edge_type` | Confidence |
|-------------|-------------|------------|
| `[[Wikilink]]` | `wikilink` | `EXTRACTED` |
| `[[Target|INFERRED]]` | `wikilink` | `INFERRED` |
| `[inline link](...)` | `inline_link` | `EXTRACTED` |
| `` `code span` `` mention | `mention` | `EXTRACTED` |
| frontmatter `extracted_relations` | the relation's `type` | the relation's `confidence` |

`build_wiki_graph(force=False)` is incremental by file `mtime`: unchanged files
are skipped, a changed file's edges are replaced, and deleting a file removes
its node and every edge that touches it. `|EXTRACTED` is accepted explicitly;
the suffix is optional (a plain wikilink is EXTRACTED). Optional
`extracted_entities` adds nodes; `extracted_relations` adds typed edges.

## Multimodal ingest

`scripts/ingest.py::save_binary_source(content_bytes, content_type, ...)` is
the additive binary path beside `save_source` (text only, unchanged):

| `content_type` | Extractor | `raw/` category |
|----------------|-----------|-----------------|
| `pdf` | pypdf → pdftotext → mineru | `papers` |
| `image` / `png` / `jpg` | `image_to_text` (`itt`) | `assets` |
| `audio` / `mp3` / `wav` | `speech_to_text` (`stt`) | `transcripts` |
| `video` / `mp4` / `mov` | `video_text_to_text` (`vtt`) | `transcripts` |
| `docx` | stdlib ZIP + `word/document.xml` | `articles` |
| `xlsx` | stdlib ZIP + sharedStrings/sheet XML | `articles` |
| `md` / `txt` | decode | `articles` |

One auxiliary-LLM semantic pass extracts entities/relations (fail-open — a
provider failure leaves empty lists), the markdown source is written with the
additive frontmatter, and the graph is refreshed. Missing `pypdf` /
`python-docx` / `openpyxl` never fails the call: the stdlib readers and the
pdftotext/mineru chain degrade instead (L5).

Both `save_source` and `save_binary_source` deduplicate by SHA-256 before
semantic extraction and expose `auto_maintain=True` to append `log.md`, rebuild
`index.md` and rotate logs fail-open. `save_search_result(url, content,
query=...)` stores web results with `source_url`, `research_query` and
`source_type: web_search` frontmatter, then follows the same ingest maintenance
path.

## Graph queries

`scripts/graph_query.py` exposes the read side:

| Function | What it returns |
|----------|-----------------|
| `path(a, b, max_depth=5)` | shortest undirected path + each hop's edge type/confidence |
| `god_nodes(limit=10, relevance_weighted=False)` | degree-ranked nodes; optional confidence-weighted ranking |
| `explain(name, relevance=False)` | neighbours with direction, edge type, confidence and source file |
| `communities()` | networkx Louvain clusters; connected components without networkx |
| `relevance_score(a, b)` | direct links, source overlap, Adamic-Adar and type affinity |
| `query_graph(question, sources_only=False, semantic=False)` | token recall plus opt-in source-only and vector recall |

`search_wiki(keyword)` is still the grep path and is recommended for literal
strings; `query_graph` is recommended when the question is about relationships.
Tokenization is dependency-free (no jieba); the wiki graph is intentionally not
merged with code_intel or graph_rag — each graph is optimized for its own
storage and query language.

## Search, lint and CLI

`search_wiki(keyword, *, type=None, tag=None, confidence=None, limit=20)` keeps
the grep path but ranks graph hits by degree and exposes neighbours when the
graph DB is available. `relevance_score` weights live in
`SKILLS_TOOLING["llm_wiki_relevance_weights"]`; default ranking stays unchanged.
`query_graph(..., sources_only=True)` keeps only source nodes, while
`semantic=True` recalls from `wiki_node_vectors` and merges with token hits via
RRF; both are opt-in and fail-open when embeddings are unavailable.
`python -m skills.builtin.llm_wiki` exposes `init`, `ingest`, `search`, `lint`,
`graph`, `index`, `log`, `contradictions detect` and `export`.
`lint_wiki(format="text"|"markdown")` renders
severity groups and `scripts/checks/check_llm_wiki.py` runs as an advisory CI
gate, with `--strict` failing on High findings.

## Lint graph metrics

`lint_wiki()` keeps its original report and appends one `graph` block:
connectivity (`components`, `largest_component`, `isolated_nodes`), the
`EXTRACTED` / `INFERRED` split, `low_confidence_pages` (a page whose edges are
at least `wiki_lint_low_confidence_ratio` inferred), and the `god_nodes` top 10.
The graph section is fail-open: a failed build reports `available: false`
instead of breaking the original ten checks (L7). Lint also validates inline
links, tag taxonomy, crossrefs (`crossref_issues`) and raw source provenance
(`provenance_issues`) while keeping the original report shape. Mermaid syntax
is validated separately by `scripts/checks/check_mermaid.py` using
`mermaid.parse()` (no browser); `--strict` fails on parse errors.

## Namespaces, stubs and publishing

Every CLI subcommand accepts `--name <wiki>` alongside `--tenant`. The namespace
resolves to `APP_HOME/wikis/llm-wiki-<wiki>/` (or `<override>/llm-wiki-<wiki>/`),
keeping pages, graph DB and logs isolated; the default root is unchanged.
Programmatic callers can use `set_wiki_namespace()` / `reset_wiki_namespace()`.

Binary ingest now creates idempotent `entities/` pages from
`extracted_entities` (L11): frontmatter with `entity_type` and a quoted
`summary`, `## Summary` and `## Evidence` sections built by `_one_line()`
from extracted fields, a source backlink and a visible "verify me" marker.
When the extraction has no summary or evidence, the fallback text is
deterministic and no model is called; existing pages are never overwritten.
`enrich_entity_pages()` (CLI `enrich --max-pages N`) expands only auto-generated
pages through the auxiliary LLM; manual edits are skipped and model failure is
fail-open. `detect_contradictions()`
groups pages by `topic` frontmatter (falling back to directory), asks the
auxiliary LLM for direct conflicts, writes symmetric `contradictions` /
`contradiction_notes` frontmatter and is idempotent; `dry_run=True` only reports.

`export_wiki(target, mode="github"|"repo", clean=False, include_raw=False)`
writes a deterministic snapshot outside the source wiki. GitHub mode emits
`Home.md` plus flattened page names; repo mode preserves paths and adds a
`README.md` chapter entry that `scripts/sync_wiki.py::discover_chapters` can
publish. Internal links are rewritten to exported page names.

## Degradation boundaries

`skills.builtin.llm_wiki.scripts` loads each module independently; a broken
module becomes a degraded stub instead of making the whole import fail. Optional
`numpy`, `yaml` and `atomic_write_text` dependencies have local fallbacks: vector
recall is disabled, frontmatter uses JSON, and writes use `Path.write_text`.
`ingest`, `entities`, `enrich`, `graph`, `graph_query`, `search`, `maintenance`,
`export` and `contradictions` keep one bad file or page from aborting the batch.
The CLI returns structured JSON with `success: false` on a bad namespace or
command failure. Every layer logs through the repository Loguru logger
(`from loguru import logger`): entry, counts and success summaries at `debug`,
recoverable skips and fallbacks at `warning`, and hard setup or CLI failures at
`error`.

## Tests

| Area | Tests |
|------|-------|
| Graph construction, confidence tags, incremental rebuild | `tests/skills/builtin/llm_wiki/test_graph_build.py` |
| Path, god nodes, explain, communities, NL query | `tests/skills/builtin/llm_wiki/test_graph_query.py` |
| Binary ingest + office readers | `tests/skills/builtin/llm_wiki/test_binary_ingest.py` |
| Lint graph metrics | `tests/skills/builtin/llm_wiki/test_lint_graph.py` |
| Graph-aware search and CLI | `tests/skills/builtin/llm_wiki/test_search.py`, `tests/skills/builtin/llm_wiki/test_cli.py` |
| Relevance, sources-only and semantic recall | `tests/skills/builtin/llm_wiki/test_graph_query.py`, `tests/skills/builtin/llm_wiki/test_embedding_recall.py` |
| Advisory lint gate | `tests/scripts/test_check_llm_wiki.py` |
| Namespaces and entity stubs | `tests/skills/builtin/llm_wiki/test_namespace_stubs.py` |
| Contradiction detection | `tests/skills/builtin/llm_wiki/test_contradictions.py` |
| Wiki export | `tests/skills/builtin/llm_wiki/test_export.py` |
| Layer degradation | `tests/skills/builtin/llm_wiki/test_degradation.py` |
