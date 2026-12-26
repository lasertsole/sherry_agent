# 🛡️ File Write Safety

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

> How concurrent writers — the main agent, up to 8 subagents, and a second Sherry process on the same project — are stopped from silently destroying each other's edits: an atomic write, a two-layer CAS, an in-process per-path lock, a cross-process `flock`, a read-before-write license for `write_file`, and opt-in isolated workspaces whose changes merge back under a lock.

Source of truth: `agent/tools/pub_base/atomic_write.py`, `agent/tools/pub_base/path_lock.py`, `agent/tools/pub_base/file_lock.py`, `agent/tools/pub_base/read_state.py`, `agent/tools/file_tools/write_file.py`, `agent/tools/file_tools/read_file.py`, `agent/tools/file_tools/patch_file.py`, `agent/tools/subagent/isolation/`, `agent/tools/subagent/announce/workspace_merge.py`, `agent/tools/code_intel/symbol_diff.py`. Every constant in this document was verified against that code.

## Table of Contents

- [Overview](#-overview)
- [The Layers](#-the-layers)
  - [1. Atomic write](#1-atomic-write)
  - [2. Two-layer CAS](#2-two-layer-cas)
  - [3. Per-path locks](#3-per-path-locks)
  - [4. Leftover sweep](#4-leftover-sweep)
- [Read-before-write license](#-read-before-write-license)
- [Multi-file patch mode](#-multi-file-patch-mode)
- [Line selectors, search modes and the write-time format](#-line-selectors-search-modes-and-the-write-time-format)
- [Shadow git checkpoints](#-shadow-git-checkpoints-the-git-readiness-gate-is-gone)
- [Isolated subagent workspaces (git worktrees)](#-isolated-subagent-workspaces-git-worktrees)
- [Subagent write scope (`writable_dirs`)](#-subagent-write-scope-writable_dirs)
- [Alternatives, measured](#%EF%B8%8F-alternatives-measured)
- [Resource files & encodings](#%EF%B8%8F-resource-files--encodings)
- [Boundaries](#-boundaries)
- [Testing](#-testing)
- [File Map](#%EF%B8%8F-file-map)

## 🎯 Overview

Every file tool shares one process with every subagent, and the tools are process-level singletons — so two writers on one path is a normal Tuesday, not a corner case. Without protection the failures are silent: the later writer overwrites the earlier edit and both report success, a reader catches a half-written file, a crash mid-write truncates the target.

Seven mechanisms answer that, in the order a write meets them:

1. `file_write_lock` — a per-path `threading.Lock`, then a cross-process `flock`.
2. `atomic_write_text_no_follow` — same-directory temporary file, `fsync`, mode preservation, `os.replace`.
3. `patch_file`'s two-layer CAS — a fingerprint at read time, `expected_revision` re-asserted just before the replace.
4. `write_file`'s read-before-write license — an existing file may only be overwritten by a session that has read it (§ next but one).
5. `sweep_stale_temp_files` — a `kill -9` leftover is swept by the next write into that directory.
6. Isolated subagent workspaces — an opt-in git worktree whose changes merge back under a lock, conflicts reported.
7. Shadow git checkpoints — the first write of each turn snapshots the project into the global `APP_HOME/checkpoints/store`; the user's `.git` is never touched.

## 🧱 The Layers

### 1. Atomic write

`atomic_write_text_no_follow` (and the byte-level `atomic_write_bytes_no_follow` under it) writes into a `.sherry-tmp-*.swp` file in the target's own directory, `fsync`s it, copies the target's mode onto it — a script's execute bit must survive — and then `os.replace`s it into place. A reader therefore sees the old content or the new content, never a torn file, and a crash mid-write cannot truncate the target.

Two deliberate edges:

- Symlinks are REFUSED at EVERY component: `_open_no_follow` walks the parent directory from `/` with `O_NOFOLLOW` + `dir_fd`, and the temp file, the `os.replace` and the in-place fallback all ride that ONE verified parent fd. A directory swapped for a symlink after validation therefore cannot redirect the read or the write (Linux may report `ENOTDIR` for an intermediate link). The helper cannot reuse `pub/func/atomic_replace.py`, which follows a link on purpose.
- When the filesystem refuses the rename, the helper degrades to an in-place write — availability over atomicity, logged at WARNING.

### 2. Two-layer CAS

`patch_file` reads the file, matches fuzzily, and then checks twice: a fingerprint taken at read time (`mtime_ns` + `size`, with a content-hash exemption so a no-op `touch` is not a conflict), and the `expected_revision` (`mtime:<int ms>:size:<bytes>`) that the atomic write re-asserts immediately before the `os.replace`. A change by anyone else is refused with a "re-read and retry" error instead of being overwritten.

The check-to-write window is not zero and this document does not claim otherwise; it is narrowed to the smallest interval that does not require a filesystem-level transaction.

### 3. Per-path locks

`path_lock.py` keeps a reference-counted registry of `threading.Lock`s — one per resolved path — around the whole read-modify-write cycle, so two agents in this process serialize instead of racing. `file_lock.py` then adds the cross-process half: an advisory `flock` on a sidecar file under `src/data/locks/`, with a timeout that answers `FileBusyError` (an actionable tool error, not a hang).

The rule that surprises people: **lock files are never deleted.** The lock lives on the inode, so unlinking a sidecar — even a stale-looking one — lets the next writer create a fresh file and take a lock nobody else is excluding against; a probe showed both holders inside the critical section. The 0-byte sidecars are inert, and `flock` is released by the kernel when a holder dies, so there is no dead-owner protocol to implement.

`terminal`, `python_repl` and ast-grep rewrites run in subprocesses and take no lock: the CAS is what catches them, and that boundary is deliberate.

### 4. Leftover sweep

Only a hard kill between the temporary file's creation and the replace can leave a `.sherry-tmp-*.swp` behind; every failure path unlinks it. The next write into the same directory sweeps those older than 1 hour (`sweep_stale_temp_files`): a live writer's temporary file is seconds old, so the age threshold is what keeps the sweep away from it. The sweep never raises — a scan that cannot read the directory must not fail the write it precedes.

## 🧩 Multi-file patch mode

`patch_file` accepts a `patch` document instead of `file_path`/`old_string`/`new_string` (the Codex format: `*** Begin Patch` … `*** End Patch` with `*** Add File`, `*** Update File` plus `@@` hunks, `*** Delete File`, `*** Move to`). It is ONE tool: patch mode rides the same HITL / parallel-safety / plan-mode / PTC gates and the same metadata as str_replace.

Three phases; a refusal in either of the first two changes NOTHING on disk:

1. **parse** (`file_tools/patch_parser.py`) — headers, hunks, path validation (relative only: absolute, drive-letter and `..` paths are refused) and caps (1 MB patch, 100 operations, 100 hunks/file, 20k added lines).
2. **preflight** (`file_tools/patch_apply.py`) — every path is resolved through `resolve_tool_path` (external / self-path gates), then the whole patch is SIMULATED in memory: file existence, binary refusal, destination collision, and each hunk through the same 11-strategy fuzzy matcher. A mismatch reports "Did you mean?" with the nearest sections.
3. **commit** — one operation at a time: `file_write_lock` + `atomic_write_bytes_no_follow` with the revision CAS (`absent` for a create), `_format_py_code` for `.py` targets, `note_edit`, `sync_edited_file`, `claim_notice_for`, and a per-path evidence-stale mark. `ensure_checkpoint` runs ONCE for the whole patch. A commit failure stops the run: already-applied operations stay, the rest are reported `skipped` — no rollback.

The str_replace mode is untouched (`patch` empty means the old path, same fields and the same `_core`). Patch mode does NOT require a read license — like str_replace, its contract is the two-layer CAS. Operations may target a path created/deleted earlier in the SAME patch (add → update, delete → add), and a move may carry hunks. `tests/agent/tools/file_tools/test_patch_parser.py` and `test_patch_file_patch_mode.py` pin the parser, preflight refusals, commit order, CAS, the per-op hooks and the "no partial write on refusal" rule.

## 🧾 Line selectors, search modes and the write-time format

Three model-facing upgrades to the file tools, all tested in both engines / both paths:

- **GJC line selectors on `read_file`** (`file_tools/line_selector.py`): `path:50-200` reads a range, `:50-200,960-973` several, `:42` one line, `:conflicts` the git conflict hunks, `:raw` the file without line numbers. A selector overrides offset/limit. A single range translates into the ordinary pagination machinery (token budget, streaming, and a complete single-range read still licenses a write); multi-range and conflict views are discontiguous (`...`-joined, `selected: true`), capped at twice the max page, clamped past EOF with a hint, and never license a write. The selector is only the LAST colon and only when the suffix matches the grammar — `C:\file.py` stays a path, `C:\file.py:50-200` splits — and the schema's binary check strips a selector first, so `archive.zip:10-20` is still refused.
- **`search_files` output modes**: `output_mode="count"` returns one `{"path", "count"}` per FILE (the page cuts over files), `multiline=true` lets the pattern span lines (rg `-U`; the walk reads with `newline=""` so both engines see the same bytes and report the starting line), and `type=<language>` maps a language name to filename globs both engines apply identically (21 languages; `file_glob` and `type` union; an unknown name is an error naming the set). Count aggregation runs over the usual `--json` match frames and both engines key paths the same way, so their answers agree.
- **`write_file`'s write-time LSP format**: a non-`.py` overwrite asks the ALREADY-ACQUIRED language server for `textDocument/formatting` and applies the edits (never a cold start — a write must not pay a server boot). No server / unsupported method / oversized file / transport failure leaves the file exactly as written, and the write-license revision is taken AFTER the pass so it describes the formatted bytes. `.py` keeps autopep8.

## 🔒 Shadow git checkpoints (the git-readiness gate is gone)

A bound project directory is **never** turned into a repository: there is no `git init`, `add`, `commit`, `reset`, `checkout` or worktree in the user's `.git`. The first write of each turn calls `shadow_git.ensure_checkpoint()` (write_file, patch_file, terminal, python_repl), which snapshots the project into the shared bare store `APP_HOME/checkpoints/store` (one `refs/sherry/<hash>` branch per project) with `GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE` isolation. The snapshot is fail-open: a broken store logs a warning and the write proceeds.

The shared store holds one `refs/sherry/<hash>` chain of `commit-tree` snapshots per project. Its `info/exclude` carries the deny patterns (secrets and bulky directories) before `git add -A`; each chain keeps the NEWEST `SHADOW_GIT["max_snapshots"]` (100) commits — a chain is per PROJECT ROOT and shared by every session including subagents, so a small budget collapsed to the last step or two during a concurrent fan-out. The cap is a soft cap on history: the first snapshot of a turn records that turn's FLOOR (the tip it replaced), pruning never cuts past an active floor (a fan-out or an edit-message rewind can own more than 100 commits), and the excess is released once the turn ends. The old end is dropped with `git replace --graft`, so every surviving hash — the tip included — stays stable. Editing a message rewinds the workspace to the edited turn's floor and deletes files that turn created; a turn with no snapshot has no floor, and the edit then proceeds with the files untouched. Restore takes a `pre-restore` snapshot first (undo the undo) and supports one file or the whole tree; it is internal only — the agent-facing `checkpoint` tool and the panel's reset route were removed. The git-graph panel reads this chain (branch label `checkpoint`); it no longer reads the user's history.

Reads are never gated, and a directory that is not a repository is a normal answer. The shadow store is global (it does NOT live in the project, so it does not follow a clone); `SHADOW_GIT["enabled"]=False` makes every hook a no-op. `SHADOW_GIT["store_dir"]` (or `SHERRY_SHADOW_GIT_DIR`) points the shared store elsewhere; the eval harness uses a run-scoped directory so instances never share snapshots. `wait_for_idle()` and `freeze()` are its teardown barrier: wait for in-flight snapshot writers, then block late ones before reverting.

## 📖 Read-before-write license

`write_file` is a blind overwrite: it never reads the target, so it had no revision to carry into the CAS and could destroy content this session had never seen. `read_state.py` supplies the missing precondition — an in-memory LRU map of `(session, resolved path) → revision`, backed by the `read_licenses` table in the shared `registry.db` and lazily hydrated on the first `licensed()` call after a restart. It is fed by two events only:

- a COMPLETE `read_file` (first page, nothing truncated; a partial read licenses nothing), whose revision comes from the open descriptor's `fstat`, so a path swapped mid-read cannot license bytes the session never saw;
- the session's own whole-file `write_file`, because the session authored that content.

A session's own `append` or `patch_file` ADVANCES a license it already holds and never invents one — a delta is not knowledge of the whole file. The license rides into the atomic write as `expected_revision`, so:

- an existing file the session never read is refused outright with a "read it first" error and a `read_file`/`patch_file` hint;
- a file that changed after the read is refused by the same assertion that catches a concurrent writer;
- a path that does not exist yet is licensed as `absent`, so a create raced by another writer is refused rather than clobbered;
- a directory or a symlinked target skips the gate — its write fails with its own error, and "read it first" would be nonsense.

The live registry is capped (4096 entries, LRU) and **persisted**: licenses are upserted into `registry.db` and hydrated lazily after a restart, so an unchanged file can be overwritten directly while a file changed while the process was down still fails CAS. Every DB operation is fail-open — an unreadable table degrades to the old "read it first" answer, never a lost edit. Eviction deletes the row too, so protection stays dropped; stale rows untouched for 30 days are swept at boot. Session deletion purges both the in-memory entries and the rows.

**Compression ends a license too.** When the summarization middleware discards a `read_file` result — the content is replaced by a summary that names a path and nothing else — the license that read granted is dropped as well, so a later `write_file` answers "read it first" instead of blind-overwriting from a stale memory. Only files whose LATEST read was discarded lose it: a later read in the preserved tail keeps its license. The scan is fail-open — an unreadable path argument, or a project directory switched since the read, degrades to the old behaviour (the license survives).

## 🌱 Isolated subagent workspaces (git worktrees)

`sessions_spawn(isolation=True)` gives a child its own **git worktree** of the project (`agent/tools/subagent/isolation/`, workspace under `src/data/isolated/`, the child's cwd is `<workspace>/tree`, its branch `sherry/<run8>`). The child works end to end there — its tools, its `terminal`, its tests — and the announce flow merges the tree back when the run turns terminal, before the completion message is delivered (a silent child's work merges too).

**One level only.** A spawn whose cwd already sits inside an isolated worktree reuses that tree: `isolation=True` is IGNORED there (one info log), never refused. With `max_spawn_depth` 2 that cwd belongs to the requesting ORCHESTRATOR, whose own tree already merges back to the project — a worktree of a worktree would add a second merge-back, a second conflict surface and a second CAS check without adding an isolation boundary. The check is a path test against `isolated_workspaces_dir()` (`_is_inside_isolated_worktree`, `spawn/core.py`), not a git probe, so it cannot depend on git being usable.

The baseline is the DIRTY working tree: `git stash create` turns the user's uncommitted edits into the revision the worktree is cut from (the stash stack is left alone), so a child sees what the user actually has — not the last commit, and never a silent rollback to it. A checkout carries committed content only, so the run materializes the rest from the `SUBAGENT_ISOLATION` tables (a project's `.worktreeinclude` extends them, `# wti=symlink|copy` after each path):

- **symlinked** — shared machine state: `src/`, `workspace/memory`, `workspace/sessions`, `cron_jobs.json`, `skills/auto`, `client/node_modules`. One inode serves every tree, which is what keeps SQLite's `-wal`/`-shm` consistent and makes a lock taken through the link exclude the parent's writer (correct);
- **copied** — live mutable state two trees must not share: `.omo` (task plans, progress);
- **untracked files** are copied individually: `git stash create` never carries them, so without this step the child would be blind to a file the user just created;
- only paths git actually IGNORES are materialized, and the caches (`node_modules`, `.git`, `.venv`, `__pycache__`, `dist`, `build`, …) are neither copied nor merged.

The baseline is the project's **shadow checkpoint**, not a user-repository commit: the deny patterns live in the shared store's `info/exclude`, the worktree is registered in the shadow store, and no `.git` or `.sherry-isolation-repo` marker is created. Sherry never pushes, never adds a remote and never rewrites the user's history.

A read that goes through a materialized link stays inside the run: `resolve_external_path` exempts exactly the paths the run's manifest recorded, so the HITL "external file" prompt does not fire on `src/…` inside the tree while an arbitrary symlink out of it still prompts.

The merge is the same rule as everywhere else, applied in the other direction, under a per-parent-root `flock`:

- the workspace manifest (`snapshot.json`) records every regular file's revision at creation (membership from the tree, revisions from the parent, mtimes aligned so an untouched file never reads as changed) plus the baseline revision and branch;
- a file the child changed is applied only while the parent still holds the snapshot revision — otherwise it is a CONFLICT, and the parent's file is left untouched;
- a new file is created into empty space only; a deletion requires the parent to still match; symlinks are never merged through (they are skipped and reported);
- every merged code file (Python / TS / TSX / JS / JSX / Rust / Go) is diffed at the **symbol level** before it is written — renames (same kind, same enclosing class, name distance ≤ `SUBAGENT_ISOLATION["interface_diff_rename_levenshtein"]`), removals and additions land in the completion reply as an **Interface changes** section, because another subagent's file may still call the OLD name. The diff is fail-open (an oversized or unparseable file is noted in the section, never fatal) and capped (10 files, 20 entries per kind).

### The symbol surface (and the shell, which bypasses it)

Text CAS protects bytes, not callers: `foo(a, b)` → `foo(a, b, *, timeout)` merges cleanly and breaks every import. Four additions close that gap — none of them blocks a write, all of them are fail-open:

- **Call-shape changes are reported.** A symbol whose `(kind, name, parent)` survives but whose parameter/return shape changed lands in the section as `changed: foo(a, b) → foo(a, b, *, timeout=1)` (Python today: the normalized parameter text plus whether a return annotation exists; whitespace collapses, so a pure reformat is not a change). Module-level assignments are surfaced as `variable` symbols too — a renamed module constant breaks its importers exactly like a renamed function. That surface is OPT-IN for the diff only: the code index (callers/explore) still lists functions, methods and classes.
- **The report names the callers.** The code index's `import_edges` answers "who imports this name?" through a READ-ONLY, capped lookup (`agent/tools/code_intel/indexer.py::importers_of_names`). A missing index answers empty — the merge never triggers an index build. The affected files are listed under `affected importers` AND marked stale in the evidence ledger, so a "pure import user" that never touched the changed module loses its green evidence; otherwise only path-level staleness existed and that session's PASS row survived.
- **An optional merge-time verdict.** `EVIDENCE_REGRESSION_GATE["merge_reverify_enabled"]` (default OFF) replays the parent session's passed commands that cover the affected importers once, capped by `merge_reverify_max_commands` (5), and appends broken/unmark — so "did the rename break a caller?" is answered at the merge instead of at a finish gate many turns later. Safety is the finish gate's: whitelisted executables, no shell, one attempt. The anti-loop invariant holds by construction: the replay reads ledger rows and appends events, and an appended event never triggers a replay or a merge.
- **Shell writes are accounted.** `terminal` / `python_repl` write through routes the file tools never see (no license, no CAS), and used to leave no ledger row at all, so their session's `modified_files` stayed empty. The pre-command state is already in the shadow store, so one `git diff --name-only` against it names what the command changed (content-compared, so `touch -d` cannot fake it) and each path goes through the same `mark_evidence_stale` pipe as `write_file`. Restricted builtins block `open` in the REPL, but class introspection can reach `os` — the diff sees the result either way.

**The replay gate refuses to run a rewriting formatter.** `black`, `prettier` and `ruff format` are allowlisted tools, and a recorded `black foo.py` (no `--check`) would have been replayed by the finish gate as a file rewrite outside the whole license/CAS stack. A formatter now counts as a verification command only in a report-only form (`--check` / `--diff`, or `ruff check`); a bare invocation is skipped, never failed, so an unusable row cannot pin a flow.

A clean merge unregisters the worktree, deletes its branch and removes the workspace; a conflicting one keeps `<workspace>/tree` for inspection and consumes the manifest, so nothing can ever merge the same tree twice. The completion reply the parent reads carries the report (`applied`, `created`, `deleted`, the interface changes, and every conflict by path), and the merged paths are marked stale in the parent's evidence ledger.

## 🤝 Cross-agent coordination (claims + findings board)

The layers above are MECHANICAL: they stop byte-level loss without knowing
anyone's intent. Two advisory, opt-in surfaces add the intent — both shipped OFF
(`COORDINATION`, env `SHERRY_COORDINATION_CLAIMS` / `SHERRY_COORDINATION_FINDINGS`),
both read-mostly, and neither can ever refuse a write:

- **Path claims** (`claim_scope`) — "I am about to write these paths". A peer
  that writes the same path gets ONE advisory line in its tool result
  (`claim_notice`) and the write still succeeds; the notice is deduped per
  (session, path) inside a 10-minute window (the agent layer cannot see a turn
  id — it lives in the server's turn scope — so the window delivers the same
  noise control without inventing a coupling). Claims expire after
  `COORDINATION["claim_ttl_seconds"]` (1800 s), `release=true` drops them at
  task end, and an expired row is swept on the next claim write.
- **Peer findings** (`share_finding` / `peers_findings`) — sibling agents share
  `FAIL` ("tried it, does not work"), `FACT` ("confirmed") and `PATCH` ("this
  file's interface changed") notes; the read side is a plain query (every
  whitespace-separated term must match text or file paths, optional kind
  filter, capped). A merge publishes a `PATCH` entry on its own when the board
  is on, so "who changed what, and did the interface move?" is answerable
  without asking the parent.

Storage is ONE per-project SQLite file, `<project>/.sherry/coordination.db`
(`claims` + `findings`, `busy_timeout` 30 s, WAL, current schema only). It is
created lazily and never by a read: a project without `.sherry/` simply answers
empty, so a lookup cannot litter a user's tree. **Nothing from the board is ever
rendered into the system prompt** — the content changes on every write, so
putting it there would break the provider prefix cache; it moves only through
tool calls.

With both switches off, `build_main_tools()` is byte-identical to a build
without this feature and `GET /agent/catalog` lists no coordination group: the
default tool face, its token cost and every preset payload are unchanged.

Subagents can use the board too: both merged modes share the full registered child tool face (including the coordination tools), and `executor` is the only mode that may call `claim_scope` — `share_finding` / `peers_findings` are available to both. Tools carry `metadata["subagent_roles"]` and `SubagentToolRoleGate` enforces the mode at runtime, so a read-only `explore` child cannot express write intent. They appear in a child's face only while the board is enabled, so with both switches off a child sees exactly what it did before.

## 🔒 Subagent write scope (`writable_dirs`)

`sessions_spawn(writable_dirs=[...])` freezes a directory allow-list on a child run record. Every write path — `write_file`, `patch_file` (single-file and multi-file patch), and `terminal` (`> `, `cp`, `mv`, `tee`) — resolves the caller by `session_id` and rejects a target outside that list **before** touching the filesystem, as a `ToolException` telling the agent to ask its parent for a wider scope. Reads are never restricted, and the OS sandbox stays the real barrier when enabled: this is the application-level complement that also works with `sandbox=False`. When `writable_dirs` is omitted, a main-session spawn defaults to its project root and a descendant inherits the requester's frozen scope (`b740c56a`); the inherited scope can only narrow, never widen.

A descendant may only request the same set or a subset (`validate_writable_dirs`); a redundant nested entry is rejected, and the first layer asking for a directory outside `project_root` goes through HITL (headless turns fail closed). The scope is never a tool argument the model can fake — it is looked up from the run record by `session_id`. A child that fails or is killed still gets a handoff: `build_fallback_handoff` records the `writable_dirs` constraint in `failed_branches`, and `build_continuation_task` feeds the previous child's `success_steps` / `failed_branches` to a replacement so it does not re-explore. TaskFlow steps map their `allowed_paths` to this scope at dispatch.

## ⚖️ Alternatives, measured

**Row-hash editing (omo's hashline)** is not built: it is finer than a whole-file CAS — only the lines an edit touches are compared — but it requires changing the read tool's own output format, and the four layers above already remove the silent-loss failures it targets.

**Directory `fsync` after the rename** is not enabled. Measured on this device (f2fs): a write costs 1.34 ms with the directory `fsync` and 0.52 ms without — 2.6× the write path, about 0.8 ms absolute per file. What it buys is narrow: the file's data is already `fsync`ed, so a power loss can never leave a torn file — only an edit that silently reverts to its previous content, which is also what every mainstream editor does. A process crash needs nothing at all: the page cache survives. It is one line behind a flag if a deployment ever promises power-loss durability for an acknowledged write.

## 📏 Oversized files

A whole-file `read_file` used to load every byte (then decode, then split into
lines) before windowing 500 of them out — a 200 MB log rode the heap in full and
only the FINISHED response met the token guards. Three gates now bound that, in
the order a call reaches them:

- **Schema gate** — the `file_path` validator refuses binary extensions
  (`.zip` / `.exe` / `.db` / …) and blocking device paths (`/dev/zero` …) before
  any `open`/`stat`; the refusal text reaches the model (a field-level error, so
  the agent's tool node keeps it rather than replacing it with a blank "fix the
  error" message).
- **Whole-read refusal** — a file at or above
  `TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]` (256 KiB) is refused when
  the caller did not ask for a range (`offset=1` + the default limit), with the
  size and an offset/limit hint. A RANGE read of the same file is never refused.
- **Streaming** — at or above `read_file_fast_path_threshold_bytes` (10 MiB) the
  reader scans `read_file_stream_chunk_bytes` (64 KiB) chunks with an incremental
  decoder, counts every newline for an exact `total_lines` and retains only the
  requested window (plus one clipped line head), so peak memory is
  O(chunk + window), not O(file size). The page is still token-budgeted by the
  same `_window` walk; the result carries `oversized: true` / `truncated: true`
  and grants NO write license (a paged view is not proof the whole file was
  seen). `truncated_by_token_cap` says whether the token budget or the line
  window ended the page.

## 🗂️ Resource files & encodings

The tools edit TEXT, and the license made that load-bearing: a read used to hand
the model a screenful of replacement characters for a PNG and then license an
overwrite, so an image could be replaced by mojibake. `file_utils.sniff_text_encoding`
now decides, from the BOM first and a NUL / UTF-8-decode check second:

- **UTF-8, UTF-8-with-BOM and UTF-16 (LE/BE)** are read and edited normally, and
  the license carries the codec forward — `write_file` and `patch_file` write
  back in the file's OWN encoding, so a UTF-16 config keeps its BOM and byte
  order instead of silently becoming UTF-8, and a big-endian file stays
  big-endian.
- **Anything else is a resource file**: `read_file` answers with the size and a
  `terminal` hint and grants NO license, `patch_file` refuses, and `write_file`
  refuses before the license is even consulted. That is what keeps an image or
  an archive from being replaced by text: a binary never holds a license, so
  nothing can text-write it.
- **Legacy codecs without a BOM (GBK/GB18030)** are refused, not guessed — a
  wrong guess that rewrites a file in the wrong codec is worse than an
  actionable refusal. `terminal` (cp / python) is the escape hatch.
- **`append` is UTF-8 only**: appending into a UTF-16 file would write UTF-8
  bytes into it or plant a second BOM mid-file, so it answers with "read it and
  write the whole file" instead.
- The isolated-workspace merge is byte-level throughout, so resource files merge
  exactly even though the text tools will not edit them.

## 🌐 Web file browser (`GET /project/file*`)

The read-only browser resolves paths inside the session's project directory and
opens them with the same `O_NOFOLLOW` primitive as the tools, but it is a HUMAN
surface and never routes through the agent's external-path HITL flow. Two
refusals close the credential path (2026-11-09 audit H1): a session with **no
project binding** cannot read files at all (its fallback root is the sherry
checkout itself, so `path=.env` used to return every model API key), and a bound
checkout still refuses sherry's own root config/credential files through the
same `_ROOT_SENSITIVE_FILES` list the agent tools use. The tree endpoint keeps
serving names for API parity; a bound USER project's own `.env` remains
browsable because it is the user's file.

## 🚧 Boundaries

- The cross-process lock is advisory: an external editor does not take it. The CAS layers are the answer there.
- `terminal`, `python_repl` and ast-grep rewrites bypass locks and licenses entirely (subprocesses), so an agent that writes files through a shell command is outside every guarantee here.
- Network filesystems: `flock` semantics are unreliable on NFS; local disks are the target.
- Hard links are broken by design: `os.replace` swaps the inode, so a hard link to the old content keeps the old content.

## 🧪 Testing

Selector/search/format coverage: `test_line_selector.py` (parser + tool integration, Windows drive letters, licensing), `test_search_modes.py` (count/multiline/type in BOTH engines), `test_lsp_write_format.py` (fail-open matrix + license ordering), `test_terminal_timeout_behavior.py` and `test_terminal_persistent_cwd.py` (timeout adoption + cwd/env persistence). 

Patch mode: `test_patch_parser.py` (headers, hunks, path/caps refusals) and `test_patch_file_patch_mode.py` (add/update/delete/move, multi-hunk, preflight refusals with no disk change, partial-commit stop, UTF-16, hooks). 

Write scope: `tests/agent/tools/subagent/test_writable_dirs.py` pins the subset/redundancy admission gate, `check_writable_dir` and the terminal `cp`/`mv`/redirect/tee interception, the prompt directive, and the fallback-handoff / continuation contract. 

`tests/agent/tools/file_tools/` pins the write path: `test_atomic_write.py` (atomicity, symlink refusal, both CAS layers, the sweep), `test_file_write_concurrency.py` (parallel patches, torn-read freedom), `test_file_lock_cross_process.py` (two real processes, `kill -9` release), `test_read_before_write.py` (the license matrix, including restart persistence), `tests/agent/tools/pub_base/test_read_state.py` (SQLite upsert, lazy hydration, eviction, purge and stale sweep), `tests/agent/middlewares/test_license_invalidation.py` (compression drops the license of the reads it discards). `tests/agent/tools/subagent/test_workspace_isolation.py` pins the dirty baseline, the auto-init deny list, the materialization (links, copies, untracked files), the external-path exemption, the merge CAS, conflicts, symlink skipping, the interface-change report and the per-root serialization; `tests/agent/tools/code_intel/test_symbol_diff.py` pins the symbol comparator (rename pairing, the group rule, creation/deletion, the error paths); `tests/server/test_project_files.py` pins the web browser's boundary plus the unbound-session and sherry-credential refusals.

## 🗺️ File Map

| Path | Role |
| --- | --- |
| `agent/tools/pub_base/atomic_write.py` | Atomic write, revision ids, the leftover sweep |
| `agent/tools/file_tools/patch_parser.py` | Multi-file patch parser: paths, hunks and caps |
| `agent/tools/file_tools/line_selector.py` | GJC line selector parser: ranges / conflicts / raw, Windows-safe |
| `agent/tools/file_tools/patch_apply.py` | Preflight simulation + per-operation commit (CAS, locks, hooks) |
| `agent/tools/pub_base/path_lock.py` | In-process per-path lock registry |
| `agent/tools/pub_base/file_lock.py` | `flock` sidecars, `file_write_lock`, `FileBusyError` |
| `agent/tools/pub_base/read_state.py` | The read-before-write license registry, persisted in `registry.db` |
| `agent/tools/pub_base/shadow_git.py` | Shared shadow store with per-project refs, auto snapshots and internal restore |
| `agent/tools/pub_base/path_utils.py` | `writable_dirs` scope lookup (`session_writable_dirs`) and pre-write `check_writable_dir` |
| `agent/tools/subagent/spawn/validation.py` | `validate_writable_dirs` subset / redundancy admission gate |
| `agent/tools/subagent/spawn/handoff.py` | Failed-run fallback handoff + `build_continuation_task` |
| `agent/tools/subagent/isolation/worktree.py` | Dirty baseline, auto-init + deny list, worktree lifecycle |
| `agent/tools/subagent/isolation/materialize.py` | Ignored / untracked path materialization |
| `agent/tools/subagent/isolation/tree.py` | Workspace worktree, manifest, discard |
| `agent/tools/subagent/isolation/merge.py` | The locked, CAS-checked merge-back |
| `agent/tools/subagent/announce/workspace_merge.py` | Merge hook + report in the completion reply |
| `agent/tools/code_intel/symbol_diff.py` | Symbol-level diff of one file between two revisions |
