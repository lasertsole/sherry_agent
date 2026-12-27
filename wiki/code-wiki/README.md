# Code Wiki Export Layer

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> The design companion to the `code_wiki` skill: how a code_intel SQLite index
> becomes a stable markdown wiki without LLM calls.

Source of truth: `skills/builtin/code_wiki/scripts/core.py`,
`skills/builtin/code_wiki/scripts/__main__.py`, and
`skills/builtin/code_wiki/SKILL.md`.

## Deterministic export

`export_wiki_from_index()` writes the README, architecture, module pages,
diagrams, `index.md`, `log.md`, `SCHEMA.md` and `.codewiki-state.json` from
indexed symbols and edges.

| CLI flag | API kwarg | Effect |
| --- | --- | --- |
| `--target` | `output_root` | Explicit output root outside the indexed repository |
| `--clean` | `clean` | Remove module pages no longer in the fresh export |
| `--link-style` | `link_style` | `markdown` relative links or legacy `wikilink` |
| `--chapter-mode` | `chapter_mode` | Write `modules/<name>/README.md` instead of flat pages |
| `--incremental` | `incremental` | Regenerate only modules whose sources changed |
| `--allow-repo-target` | `allow_repo_target` | Permit writing inside the indexed repository |

```bash
python -m skills.builtin.code_wiki --repo-root . --target wiki/demo \
  --link-style markdown --chapter-mode --clean --incremental
```

## Module page readability

Module pages now include `## Overview`, `## Typical Flow` and `## Design Notes`.
`_module_kind_summary()` and `_module_call_chains()` derive them from symbol
kinds, module in/out edges and recorded call edges. `export_wiki_from_index()`
stays deterministic: when no intra-module call edge exists, the page says so
instead of inventing a flow, and `index_truncated` adds a sampling caveat.
Hubs and call chains use a separate full-index view (`_NARRATIVE_SYMBOL_CAP`),
so they are not limited by the capped export list; the page labels this with
`Graph source`.

## Link styles and chapter mode

The default `markdown` style emits relative links; `wikilink` preserves the
legacy `[[page]]` form. Chapter mode writes `modules/<name>/README.md` so
`scripts/sync_wiki.py::discover_chapters` can consume the export directly.

## Verification gates

| Gate | Advisory command | Strict behaviour |
| --- | --- | --- |
| `check_wiki_verify.py` | `python scripts/checks/check_wiki_verify.py wiki` | Fails on missing sources, unknown Mermaid symbols, unbalanced fences or wikilink residue |
| `check_wiki_staleness.py` | `python scripts/checks/check_wiki_staleness.py wiki` | Fails when `git diff` marks an exported source stale |
| `check_mermaid.py` | `python scripts/checks/check_mermaid.py` | Fails on Mermaid syntax errors |

## Incremental and staleness

`--incremental` reads the previous `source_sha`, computes changed paths with
`git diff --name-only`, and rewrites module pages whose `sources` intersect
that set. Entry pages, diagrams and `.codewiki-state.json` are always
regenerated. Without git history the export falls back to a full regeneration.

## LLM prose contract

Step 0.5 of `SKILL.md` requires Purpose, Entry points, Mechanism, Pitfalls and
Related in that order, a `source:file:line` citation for every non-deterministic
claim, a 200-line page cap, and both verification gates before reporting done.

## Degradation boundaries

`export_wiki_from_index` degrades instead of aborting: an unreadable index returns
`fallback: true` with `index_unreadable`, invalid export limits fall back to safe
defaults, and `_clean_stale_modules` records one failed deletion without stopping
the rest. A failed module page is skipped while the remaining pages are written;
failed diagram/entry-page builders emit a placeholder. Auxiliary pages
(`index.md`, `log.md`, `SCHEMA.md`) and `.codewiki-state.json` record failures in
`errors`, and the report sets `degraded: true`. The CLI keeps structured JSON
output and prints a non-fatal error count in text mode. Every layer logs through
the repository Loguru logger (`from loguru import logger`): entry, counts and
success summaries at `debug`, recoverable skips and fallbacks at `warning`, and
hard setup or CLI failures at `error`.
