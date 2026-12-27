# Infrastructure & Configuration

Part of [AGENTS.md](../AGENTS.md) index.

Local model daemons, safety filter, extraction/session settings, auth, configuration files, cron, lanes and the repo-wide rules (import rules, test structure, conventions, pitfalls).

## Extraction Settings (`预设角色 → 高级`, `runtime/session/extraction.py`)

One user-facing surface controls four values at two scopes. The single reader is
`runtime/session/extraction.py::effective_extraction_config(session_id)`; every
gate calls it, and every read is fail-open.

| value | UI label | global | session | default |
|---|---|---|---|---|
| `skill_extraction_enabled` | 经验学习 / Experience Learning | yes | override | `True` |
| `flow_extraction_enabled` | 流程复用编译 / Flow Replay Compilation | yes | **read-only** | `True` |
| `iteration_budget_main` | 主智能体迭代上限 | yes | override | 210 |
| `iteration_budget_sub` | 子智能体迭代上限 | yes | override | 150 (a cap; floor 150) |

- **Global** lives in `sherry.jsonc`'s `extraction` group (`extraction.*` dotted
  keys registered in `config/sherry_settings.py`), is read LIVE on each call and
  written through `PUT /extraction/global` → `write_sherry_config` (typed,
  comment-preserving).
- **Session** lives in `StateKey.EXTRACTION` with the parked twin
  `EXTRACTION_PENDING` (promoted at the turn boundary by
  `promote_pending_settings_sync`), written through `PUT /sessions/extraction`.
  Only experience learning and the two ceilings are accepted; a payload naming
  `flow_extraction_enabled` is refused by name (global-only). The panel persists
  ONLY the fields that differ from the global values, so a field left alone
  keeps inheriting later global changes.
- Resolution is session → global → default. `skill_extraction_enabled=False`
  forces flow off (parent-off forces child-off); `iteration_budget_sub` is
  clamped to `iteration_budget_main`. Each ceiling has a default-based floor
  (210 main / 150 sub) and a 1000 ceiling; a lower hand-edited value is clamped
  on read and warned at startup.
- Gates: `maybe_trigger_skill_review` checks `skill_extraction_enabled` BEFORE
  the completion detector (a disabled pass never marks the plan extracted);
  `_compile_ptc_scripts`, `workflow_replay(action="compile")`,
  `replay_plan`'s compile-on-miss and the TaskFlow repair recompile check
  `flow_extraction_enabled`. Replaying an EXISTING script is never gated — the
  switch governs compilation, not playback.
- `IterationBudget` (main) takes a per-session `cap_resolver` and stores each
  turn's cap beside the counter in `before_agent`, so one process-level instance
  serves sessions with different ceilings. A child's role limit is
  `min(role_limit, iteration_budget_sub)` resolved from the child session's ROOT
  main session (`root_session_id` walks the recorded `REQUESTER_SESSION_KEY`
  chain — the child key's middle segment is the agent id, not the session id —
  and `_bind_child_run_context` runs before tool assembly so the root session's
  full-access choice is present when tools are built); the 150 sub ceiling
  leaves worker roles at 120 and the executor at 150.
- UI: `ExtractionSettingsPanel.vue` is the LAST tab of both the global persona
  panel (`PersonaPanel.vue`) and the session preset panel
  (`SessionPresetPanel.vue`); the session entry renders the flow row locked with
  a "controlled by global" hint. Labels are the central four-language
  `advanced.*` keys. API surface: `GET|PUT /extraction/global`,
  `GET|PUT /sessions/extraction`.
- Tests: `tests/runtime/test_extraction_settings.py`,
  `tests/server/trigger/http/test_extraction_api.py`,
  `test_iteration_budget.py`, `test_scaffolding.py` (child cap),
  `test_skill_review_trigger.py`, `test_skill_review_ptc_compile.py`,
  `tests/agent/tools/ldw/test_tool.py` / `test_replay.py`, and the client
  `extraction-bridge.test.ts` + `ExtractionSettingsPanel.integration.test.ts`.

## Live-Stream Safety Filter (`agent/middlewares/safety_filter/`)

Three layers, OFF by default (`sherry.jsonc` `safety_filter.*`, read LIVE through an mtime cache — the System Config → Live Safety tab flips them from a switch, so the cache is one `stat` in the steady state). The app ships **no word list**: the rules file (`safety_filter.keyword_file`, inside the workspace) is operator-maintained, because choosing one is a legal decision this project does not make.

- **Rules** (`rules.py`): `{pattern, type: exact|contains|regex, action: block|replace|warn, scope: input|output|both, replacement}`; validated (count / pattern / replacement caps, regex compiles) before writing, compiled with an mtime cache so an edit applies without a restart, and fail-open (a broken file reads as no rules).
- **Input** (`InputSafetyFilter`, `awrap_model_call`): a `block` hit returns `safe_refusal_message` WITHOUT calling the provider; `warn`/`replace` pass through and only notify (the input side never rewrites the user's own text).
- **LLM review** (`LLMModerationMiddleware`, inner to the keyword filter so a keyword block never pays for it): needs ALL THREE of the master switch, a non-`off` strategy (`on_keyword_hit` / `always`) and a model name — `safety_filter.llm_moderation_model` EMPTY keeps the review off whatever the strategy says, and the tab's switch is disabled until one is typed. The call reuses the auxiliary family's provider/credentials with the name overridden (`build_auxiliary_llm(model_name=…)`). Its failure policy follows the strategy: `always` fails CLOSED — a timeout (20 s), request failure or unparseable verdict blocks the turn with the safe refusal — while `on_keyword_hit` fails OPEN, because the keyword layer already produced a verdict.
- **Output** (`OutputSafetyFilter`, `aafter_model`): registered between `LLMRetry` and `Summarization`, so the reverse `after_model` chain runs it BEFORE `MessagePersistence` stores the row — `block` replaces the whole answer, `replace` substitutes the hit, `warn` only reports; the row is upserted with the same message id.
- **Streaming** (`stream_guard.py::StreamTextGuard`): holds the last `stream_buffer_window` (20) characters and releases ONLY scanned text. A `block` anywhere in the buffer latches (buffered text dropped, the replacement notice emitted once), a `replace` ending inside the releasable prefix is substituted, one the release point would cut in half holds the release back. A pattern longer than the window can only complete in the tail, so at most `len(match) - 1` characters can be visible before the end-of-stream flush cuts. A streamed answer therefore never reaches `OutputSafetyFilter` — the guard scrubs chunks before they become frames, so the client and the persisted row agree (`StreamTurn._safety_guard`, re-armed per phase).
- **Surface**: `GET|PUT /safety-filter/rules`, `POST /safety-filter/test`, `GET /safety-filter/log` (`server/trigger/http/safety_filter.py`); switches/model ride `PUT /sherry-config`. Every decision records one bounded per-session event and pushes a `safety_filter` WS frame; the client toasts it (block = error level). Tests: `tests/agent/middlewares/safety_filter/` + `SafetyFilterPanel.integration.test.ts`.

## Local Model Daemons (`models/daemon/base.py`)

The local GGUF models live in detached child processes, not in the orchestrator.
`models/daemon/base.py` owns the ONE lifecycle the four daemons share:
`DaemonSpec` (host/port/pid file/import target/budgets), `is_ready` (strict:
`/healthy` must answer `{"ready": true}`), `spawn` (detached, pid file, log file,
no duplicate when a recorded pid is alive), `wait_until_ready`, `ensure_ready`
(returns `ReadyState.READY | WARMING | UNAVAILABLE`), `kill` (SIGTERM → SIGKILL,
reaps its own child; it first verifies the recorded pid's command line names
this daemon through psutil and treats an uninspectable pid as FOREIGN — a stale
pid file plus PID reuse must never signal an unrelated process) and
`IdleWatchdog` (the daemon exits itself after its idle window). The STT daemon
was refactored onto it (same `.stt_daemon.pid` location in a checkout, now under
`APP_HOME` so a packaged build can write it); embed, reranker and local chat are
built on it.

Spawn is packaging-aware: a checkout runs `python -c "from <module> import main;
main()"`; a frozen build re-executes the packaged backend with
`--sherry-daemon <module>` and `packaging/backend_entry.py` dispatches to that
module's `main()` BEFORE booting the server (a daemon child must not initialise
logging/event-loop patching/LangSmith). `--sherry-home` and `--sherry-desktop`
are propagated so the child resolves the same writable home.

- **Embed** (`models/embed_model/text/daemon.py`, port 9012,
  `.embed_daemon.pid`): `GET /healthy`, `POST /embeddings {input: list[str]}`
  → `{"data":[{"index","embedding"}]}`. One warm `Llama(embedding=True)`,
  inference serialised by a lock. The client (`_LocalEmbeddingBackend`) keeps
  the L2 normalisation, sends the same batches the call sites already build
  (`memory_embeddings` 32/batch, the indexer 64/batch), retries once after a
  daemon error (an idle exit is invisible), and falls back to the historical
  in-process load/close only when no daemon process can be STARTED — a WARMING
  daemon is a retryable error, never a reason to load a second copy.
  Configuration errors are distinct: `try_build_embed_model()` returns `None`
  and records the cause in `last_embed_error()`; RAG fails fast, context-engine
  skips semantic indexing, and RAG eval drops embedding-dependent metrics.
- **Reranker** (`models/reranker_model/daemon.py`, port 9013,
  `.reranker_daemon.pid`): `POST /rerank|/filter|/predict`; one warm
  `CrossEncoderGGUF`. Its local scoring is BATCHED: up to 8 pairs share one
  `llama_encode` (bounded by the context's ubatch token budget), with a
  per-pair fallback when the native batch call fails. Measured 32 pairs
  12.0 s → 8.4 s; batched kernels can shift near-tie scores by ~0.04 while the
  0.5 filter decisions stayed identical in probes. `_LocalGgufBackend` sends the
  calls and keeps the in-process loader for `RERANKER_DAEMON_ENABLED=false` /
  unavailable spawns.
- **Local chat** (`models/LLMs/local_daemon/server.py`, port 9014,
  `.llm_daemon.pid`): `POST /v1/chat/completions`, a thin wrapper over
  `Llama.create_chat_completion`. The local path's tool calls and structured
  output are PROMPT-driven (`LocalToolBinder` / instructor), so the bridge is a
  client shim (`client.py`) implementing exactly
  `create_chat_completion` + `create_chat_completion_openai_v1`, not a new
  LangChain model. When the daemon cannot be started — or is still warming past
  its budget — `_LocalAuxiliaryChatModel` falls back to in-process `Llama`.
- **Vision chat** (same server, port 9015, `.vision_daemon.pid`): the daemon
  reads `SHERRY_LOCAL_LLM_MMPROJ_PATH` and adds `Qwen25VLChatHandler` with
  `n_batch = n_ubatch = n_ctx`, exactly mirroring the in-process
  `LocalMultimodalLlamaChatBase`. ITTT/VTTT resolve the same Qwen2.5-VL
  weights + mmproj, so both share the one vision daemon; a second distinct
  vision model would need its own port. The base tries the daemon first and
  falls back to the historical in-process client on an unavailable spawn.
- Config is `LOCAL_DAEMONS` (`config/features/infra_side/local_daemons.py`);
  every value has an env override (`EMBEDDING_DAEMON_PORT`,
  `*_DAEMON_IDLE_TIMEOUT_S`, `AUXILIARY_LLM_N_CTX`, `VISION_LLM_DAEMON_*`,
  `*_DAEMON_ENABLED`, …).
  `AUXILIARY_LLM_N_CTX` defaults to the historical 40 960; lowering it also caps
  the local `max_tokens` at half the window so a smaller KV cache cannot be
  paired with an oversized completion request.
- Measured on this host (bge-m3 q8_0): daemon first call 3.8 s (spawn + load),
  warm call 0.49 s vs 2.88 s in-process; main-process RSS during embedding
  46.5→47.3 MB while the daemon held 1 045 MB; cosine similarity to the
  in-process vectors 1.0. Reranker (bge-reranker-v2-m3 Q8_0): first call 32.8 s
  (spawn + 606 MB GGUF load), warm rank 1.33 s for 4 documents vs 31.5 s
  in-process (reload included), main RSS 46.6→46.9 MB / daemon 898 MB, scores
  and order identical. Local chat (Qwen2.5-0.5B-Instruct Q4, a real GGUF used
  to validate the bridge): first invoke 3.33 s (spawn + load), warm 0.77 s,
  main RSS 65.3→65.9 MB while the daemon held 600 MB, tool call and structured
  output both worked; loading the same model in-process added 538 MB to the
  main process. Vision (Qwen2.5-VL-3B Q4 + mmproj, 96 px red square): first
  invoke 13.61 s (CPU image encode + prompt), warm 7.44 s, main RSS
  67.3→20.2 MB while the port-9015 daemon held 3 571 MB; the answer was `Red`
  (correct). ITTT/VTTT share that daemon's weights. Direction 3 (lazy heavy imports) was skipped by its MEASURED
  kill criterion: the full boot import chain contains none of `torch` /
  `transformers` / `cv2` / `mineru_vl_utils` / `leidenalg` / `snkv` /
  `tree_sitter` / `gguf` / `llama_cpp`; importing them alone costs ~490 MB /
  5.9 s (`torch`) and ~41 MB / 9.9 s (`transformers`), so they are already
  where the optimization wants them. `tests/perf/test_boot_import_set.py`
  guards the absent set. Wiki: `wiki/local-model-daemons/`.

## Project Directory Binding (`runtime/session/project_dir.py`)

Every session has a **project directory**: the root its tools resolve relative
paths against. Precedence is session binding → `SHERRY_PROJECT_DIR` →
`sherry.jsonc`'s `project_dir` key → `ROOT_DIR`, so with nothing configured the
behaviour is byte-for-byte the old behavior. `PUT /sessions/project` binds (or
clears, with `null`) the session's own value; a choice made while a turn is
running is PARKED (`PROJECT_DIR_PENDING`) and promoted by
`turn_runner.on_turn_finished` at the turn boundary — the same park/promote pair
the thinking/model controls use, including the HITL deferral.

The agent is told about a change **at send time**, not at switch time:
`WorkspaceNoticeMiddleware` (`agent/middlewares/workspace_notice/`) runs one
comparison per turn over two facts — the effective root against
`StateKey.PROJECT_DIR_ANNOUNCED`, and that root's git branch + HEAD against
`StateKey.GIT_HEAD_ANNOUNCED` (`<branch>@<short-hash>`, one bounded
`git rev-parse`; a non-repository root reads as "nothing to announce") — and
splices ONE notice immediately before the turn's HumanMessage per fact that
differs. Any number of switches between two messages coalesce into the single
notice naming the FINAL state, a switch back to the announced state sends
nothing, and the first turn of a session only records the baselines (silently).
Both values are mirrored durably and re-warmed at boot
(`prime_mem_from_store()` / `prime_git_head_from_store()`), so a restart cannot
lose them. A directory switch re-bases the git token in the same turn and words
its notice as "the working directory moved to X, whose repository is on Y"
(the old token belonged to another repository). The notices are
**HumanMessages** — the injected-carrier role — carrying
`metadata={"origin": "project_dir"|"git_head", "internal": True,
"provenance": "workspace_notice"}`: the message store keeps that origin on the
row (both row builders), and the chat renders a non-`user` origin as a neutral
system card (labels Project directory switch / Branch switch, folder and branch glyphs) instead of a
user bubble. Because they are human rows, the scanners that walk human messages
skip them through `pub.func.message.workspace_notice.is_workspace_notice`:
`split_into_turns` (a notice is not a turn boundary), HITL's
`_is_headless_turn` (a trailing notice does not make a turn operator-less), and
the summarizer's serializer (labelled `[System notice]` /
`system`, never `[User]`).

The read rule that keeps this working: **resolve the root per call, never at
construction time.** Tool objects are process-level singletons
(`agent/core.py`), so a captured root would freeze every session onto the first
caller's directory; and a session can switch at a turn boundary, so even a
per-turn cache would go stale after a HITL resume. The single accessor is
`agent.tools.pub_base.session_workspace_root(session_id)` feeding
`resolve_workspace_path(path, root)`; `PathGuard`, the four file tools,
`terminal`, `python_repl`, `ptc` and the code-intel runners all read it (the
guard also moves its boundary). In-root is NOT the end of the story: because an
unconfigured session's root IS the checkout, the four file tools also meet the
sherry-self read/write allow-lists (`self_path_policy.py`, see the security
section), which is what stops `patch_file` from rewriting `agent/core.py` and
`read_file` from reading `.models`.

Derivation: a subagent inherits the parent's binding at spawn
(`resolve_spawned_workspace_inheritance`) and the value is persisted as the
CHILD session's own binding, so a child is frozen to the root it started with
and does not follow a later parent switch. `sessions_spawn(cwd=...)` overrides
it. The prompt gains a `## Current Working Directory` block naming the effective
root, and marks an unbound session with no project directory bound instead of quietly
pointing the model at the sherry checkout.

**The root is a small project-level config surface.** `.sherry/` is the ONE
hidden entry sherry creates inside a project:

```
<project>/.sherry/
└── codeintel/index.db    # per-project code index (was .codeintel/)
```

The write-snapshot store is NOT here: it is one global bare repo at
`APP_HOME/checkpoints/store` with a per-project `refs/sherry/<hash>` branch,
`indexes/<hash>` index and `projects/<hash>.json` metadata. A legacy
`<project>/.sherry/shadow-git/` is imported lazily on the first snapshot and
renamed `.sherry/shadow-git.migrated/` (never deleted).

It is created LAZILY by `runtime/session/project_dir.py::maybe_create_sherry_dir`,
called from `WorkspaceNoticeMiddleware` before it records the announced baseline:
only when `project_dir_source(session_id) == "session"` (a process default never
counts), the root is the first announced one or differs from it, and `.sherry/`
does not exist. Binding alone creates nothing; the first MESSAGE does. It creates
the shell only — FACTS.md stays global, see below. An existing shell is never
recreated, and a legacy `.sherry/memory/FACTS.md` from the short-lived
per-project experiment is left untouched but is not read. The code index and
shadow git create their own subtrees on first use, so a missing `.sherry/` is
never an error. `CODE_INTEL_DIR` (the ast-grep binary cache under SHERRY_HOME)
and `.sherry-tmp-*.swp` (same-filesystem atomic replace) are deliberately NOT
part of this directory.

**Project instructions**: the builder in `workspace/prompt_builder.py` reads
`<root>/AGENTS.md` and falls back to `CLAUDE.md`. It is
registered as the `project_instructions` reminder source
(`agent/middlewares/reminder_catalog/sources.py`, priority 62 between continuity
65 and the directory notice 60, `budget_chars` 8 000, `only_if_changed=True`,
`transient=True`) — never the cached system prompt, so a large file cannot
invalidate the provider prefix cache and a directory switch automatically
re-reads the new project's file. The reminder is visible only on the turn its
content changed (directory switch / first turn / post-compaction); the next
turn's whole-list rewrite strips the old reminder from `messages[:-1]`, so it
does not occupy every later context window. Only an EXPLICIT root contributes
these files: a session binding or a process default (`SHERRY_PROJECT_DIR` /
`sherry.jsonc`) counts, while the `project_dir_source == "default"` fallback to
the sherry checkout injects nothing — the checkout's own AGENTS.md is the
agent's developer guide, never the user's project rules. No nested traversal
(git root → cwd) yet, no file creation, no `.gitignore` edits.

**Long-term memory is SQLite-backed; FACTS is one global target.** The three
targets (`memory`, `user`, `facts`) live as rows in the MesMemory
`memory_entries` table (one row per `§`-entry), written through
`MemoryEntryRepository` (`context_engine/store/memory_entry_repository.py`).
The old `workspace/memory/{MEMORY,USER,FACTS}.md` files are LEGACY only:
`memory_migration.migrate_legacy_memory_files()` runs once from
`agent_core.init()`, imports them in a single transaction (created_at from the
file mtime, ids preserve file order, H1 headers stripped), and renames each
source to `*.md.bak` only after the commit. Any existing row — archived
included — makes the import a no-op, so a failed rename cannot duplicate data; a
failed transaction leaves the files untouched for the next boot. There is no
per-project FACTS path and `runtime/session/context.py` no longer exists.
FACTS holds only SYSTEM-LEVEL / CROSS-PROJECT pitfalls — things true in ANY
project on this machine (toolchain behavior, environment limits, generic command
gotchas), not project conventions (those go to `memory` or the project's
AGENTS.md). The memory review states this routing; the plan-completion skill review is
skill-only and does not write FACTS or knowledge, so it never migrates facts.

**Skill review (plan completion).** `_run_skill_review` first screens the plan
with a task-level pre-check (`_judge_task_generalizability`): one short
auxiliary call receiving only the goal + completed todo summaries (never the
handoff evidence) answers `{should_extract, reason}`. A false verdict returns
BEFORE the handoff tree and the review agent are built, and stores the snapshot
fingerprint as consumed in `skill_review_snapshot_hash` (the same key the
success path writes), so the same plan never re-runs the pre-check; a
malformed/unavailable/failed call fails OPEN to extraction. The pre-check judges
the TASK class — the gap the judge's `reusable` field (which scores the produced
skill) does not cover. It then reads the plan, compact success/failure evidence,
loaded skills and bounded user corrections, and
asks the auxiliary model to update a class-level skill. Its tool face is only
`skill_list` / `skill_view` / `skill_manage`; knowledge and memory are absent.
It snapshots `skills/auto`, runs the review, and sends the changed files plus the
evidence to `skill_review.judge_skill_update()` (grounded / reusable / trigger /
quality / scope_valid). On visibility the review prompt OMITS `scope` by default
(visible to the main agent and subagents), asks for `main_only` only when the
procedure depends on main-agent-only capabilities (delegation orchestration via
`sessions_spawn` / `taskflow_*` / `todo`, `skill_manage`) and for
`subagent_only` only on a pure worker playbook; the judge returns
`scope_valid` and a scope that contradicts the body fails the attempt with
feedback. A rejected attempt restores the snapshot and retries with judge feedback;
exhaustion records `skill_review_failed_hash` and leaves the success
fingerprint untouched. A no-op is allowed only when the judge accepts its reason: a JUSTIFIED no-op passes on `no_op_justified` ALONE (no files changed, so `reusable` / `trigger_quality` / `quality` / `scope_valid` have no content to score) and terminates the review after one judge call; only CHANGED content goes through the full quality chain.
`handoff-tree.json` remains the raw audit file; `task-*.json` / `wave-*.json` /
`plan-summary.json` are legacy; the `knowledge` callable tool is unregistered, while its prompt block and store remain active for LDW replay/repair, skill review and handoff.

`MemoryStore.load_from_store()` reads the active rows ordered
`created_at ASC, id ASC` (the old top-to-bottom file order) and freezes the
rendered block as the system-prompt snapshot; mid-session writes are durable but
do not re-render it, so the provider prefix cache stays stable. The snapshot is
reloaded on the next session start, after a compression rebuild, on the
model/thinking-switch path, and when a subagent completion drains. Every row
carries `origin_session` (provenance) plus `usage_count` / `last_used`; the
rendered block appends `[origin: <sid>, created: <date>, used: <n>x]` after an
entry only when its origin is known. `memory(action="read")` returns matching
entries and increments their usage. `facts` overflow archives the LEAST-ACTIVE
entries (`COALESCE(last_used, created_at)`, then `usage_count`) instead of the
oldest; every removal is a soft delete (`archived` + reason), restorable from
the panel. The panel talks to `/memory/entries*` (CRUD, stats, search,
restore), `/memory/settings` (the UI-editable caps, `max_unused_days` and the
semantic-recall switch, with the code defaults in `MEMORY_TOOL`), and
`/memory/consolidate` (an async aging + LLM consolidation task);
legacy `GET/PUT /memory` still renders/parses the old `§`-delimited shape without
a `session_id`. A legacy `<project>/.sherry/memory/FACTS.md` is ignored (left on
disk, never rewritten) — it is not migrated automatically.

**Semantic recall is an opt-in second injection mode.** The switch lives in
`MEMORY_TOOL["semantic_recall_*"]` (default off) and the settings panel persists
overrides in `memory_settings`. When on, `build_system_prompt` injects only the
compact index (`MemoryStore.format_index_for_system_prompt`) and the
`memory_recall` reminder source (priority 88, cooldown 3, async builder) injects
the per-turn hits; `context_engine/store/memory_recall.py` self-heals the
`memory_entries.embedding` vector index (`memory_embeddings.py`), embeds the
query with the same bge-m3 backend, re-ranks the cosine shortlist with
bge-reranker, applies `semantic_recall_char_budget`, skips entries stamped with
an older `context_epoch` baseline, and increments usage. `memory(action="recall")`
and `/memory/search` use the same path; `/memory/search` falls back to substring
when the switch is off.

**Consolidation is cost-gated and async.** `run_memory_consolidation` first runs
the deterministic `prune_unused` aging pass, then, only with at least
`consolidation_min_entries` (10) active entries, asks the main model to merge
duplicates / resolve contradictions / re-route / tighten through the memory tool
(15 turns). Compression runs it after the memory review, session-end salvage
after both waves (5 turns), and `POST /memory/consolidate` starts a detached task
(`GET /memory/consolidate/:task_id` reports it). Entries are stamped with the
writer session's `context_epoch` baseline; recall treats an older-epoch entry
with no later `last_used` as stale. All paths are fail-open.

The external-path HITL gate agrees with that root: `resolve_external_path`'s
first check is "inside `ROOT_DIR` **or inside the session's project directory**"
(state lookup only on the non-repo branch, so the repo fast path stays
state-free). Selecting a project directory therefore exempts it and every child
path from "external file" approvals — including when a caller arrives with the
process default as its root (cold mem tier right after a restart) — and the
approval prompt names the session's root, not the checkout.

File browsing (`GET /project/tree`, `GET /project/file`,
`server/service/project_files_service.py`) is read-only and hard-refused to the
session's root: `resolve_within(base, path)` runs the same gate order as the
tools, reads go through `_open_no_follow` (component-wise `O_NOFOLLOW` walk, so a
parent directory swapped for a symlink cannot redirect the read), and
`FILE_BROWSER` bounds size (413), non-UTF-8 (415), depth and entries per level. Since the 2026-11-09
audit (H1) an UNBOUND session cannot read files at all (its fallback root is the
sherry checkout, so `path=.env` used to return the model API keys), and a bound
checkout still refuses sherry's own root config/credential files through the
tools' `_ROOT_SENSITIVE_FILES` list (`self_path_policy.is_sensitive_root_file`,
case-folded on Windows); a bound USER project's own `.env` stays browsable. The
tree endpoint keeps serving names for API parity. Binary previews
(PDF / docx / image) ride the sibling `GET /project/file/blob` — the same
boundary and error protocol with the wider `max_blob_bytes` (20 MiB) cap and a
`mimetypes` Content-Type instead of the 415 no-UTF-8 rule — and the viewer tab
renders them client-side: pdf.js page-by-page onto one canvas (`PdfViewer`,
200-page cap, worker from the bundled `?url` asset), mammoth → HTML → the
`v-safe-html.fragment` DOMPurify path (`DocxViewer`), and images through an
object URL with the global click-to-zoom overlay; the format classifier
(`app/utils/file-format.ts`) is the one branch point and unknown suffixes
(legacy `.doc` included) degrade to plain text. It deliberately does
NOT use the agent's `resolve_external_path` HITL flow. The client shows the chip
(`ProjectDirectoryChip`), the lazy tree (`ProjectFileTree`) and the viewer tab
(`FileViewerPanel`, a SESSION-scoped tab: a file of the session's directory belongs
to that session, so it opens under Current session like the commit diff). The tree stays
READ-ONLY but its rows are actionable (ZCode's workspace-file-tree parity): one
`<ContextMenu>` per tree (rows emit their right-click upward — a per-row popup
would mount one hidden menu per file) offers Open / Open with (viewer, plus the
system default app on the desktop build) / Open in the built-in browser (HTML
files; the page is served from the read-only endpoint as a blob URL, so relative
references inside it do not resolve) / Reveal in the file manager (desktop only,
`@tauri-apps/plugin-opener`; the label follows the platform, and the web build
hides the entry because a browser cannot reach the OS) / Copy absolute path /
Copy relative path / Add to chat. A row is also `draggable`, and a file-viewer
TAB is too: both publish a `text/x-sherry-file` JSON payload plus the plain-text
`@./path`, and the composer's drop handler turns either into a mention chip
(`use-file-mention.ts`: an atomic `<span contenteditable="false">` whose visible
label is the icon + file name while `data-file-path` holds the `@path` the send
extracts — `extractTextForSend` also feeds the draft model, so chips never leak
their label into a message). "Add to chat" travels the app-wide mitt bus
(`chat:file-mention` with the session id) from the left sidebar to the chat page,
which relays it to the composer it owns; the agent learns the convention from a
stable `## File References` block in the system prompt. The sidebar's Working directory body stacks TWO collapsible sections —
File tree and the read-only **Shadow Git Graph** (`GET /git/graph`,
`server/service/git_graph_service.py`; `config/features/infra_side/git_graph.py`
bounds the page size, the served text and the git timeout): one
`git log --all --date-order` page (newest first, `limit`/`skip`, one extra commit
to report `has_more`; the panel appends the next page when the list is scrolled
near its end — there is no load-more button, and a page that fails offers a retry
in the same row) plus the current branch and a capped dirty count, with
refs parsed to `head`/`branch`/`tag`/`remote` chips. A directory that is not a
repository (or a host without git) answers `available: false` with a reason
instead of an error, so the panel renders its own empty state. `GitGraphPanel.vue`
lays the commits into lanes and draws one SVG per row (merges and HEAD get their
own node shapes), and it is the client's only consumer of that route. The two
sidebar section headers (File tree / Shadow Git Graph) share one row.
The panel is READ-ONLY: the row's context menu offers Copy hash / Copy subject
(the reset / checkout routes and the branch switcher were removed — shadow
checkpoints are an internal write snapshot, not a user-facing rollback surface),
and clicking a row opens a DRAWER of the files that commit touched directly
under that row (an accordion, never a block
parked at the end of the list — a click elsewhere in that drawer replays the row's
own contextmenu, so the SAME action menu opens anchored at the row's right edge; `GET /git/commit`: metadata plus `--name-status -M -z`,
NUL-framed so a non-ASCII path is never quoted and the entry lookup behind the
diff still matches). Clicking one of those files opens its diff in a right-sidebar
tab (`GET /git/commit/file`, `GitDiffPanel.vue`, one tab per file): both sides come
from the commit's own blobs (`<parent>:<old_path>` / `<hash>:<path>`) and are aligned
by `difflib` opcodes, so a change reads as remove-left / add-right (red / green
tints), an added or deleted file is a SINGLE column, a rename follows its old path,
and a binary or oversized blob (2 MB / 4000-row caps) is flagged instead of decoded.
A path that is not part of the commit is a 404, never an empty diff. On the
client side every git READ THROWS on failure (`bridge/git.ts`): a failed read
rejects rather than resolving the shared client's null payload — a null
assigned to the panel's page threw on every later render, which left the panel
visibly dead (no row expansion) until a reload. The header renders the branch
label as plain text; the graph payload pins `branches: []` (shadow history is
one chain). A checkout or commit made OUTSIDE the session (a terminal, another
tool) still reaches the AGENT as the git notice described under Project
Directory Binding: the next turn's transcript gets one `git_head` card before
the human message.

The taskbar's **hammer button opens a three-entry toolbox** (Browser / Terminal /
Whiteboard) as the same dialog shape the settings menu uses. The browser and the
terminal open a right-sidebar tab in the SESSION group PER CLICK (a fresh
`instance` key in the tab payload — the strip numbers the twins Browser 1 /
Browser 2, and each panel keeps its own history / scrollback under
`<sessionId>::<instance>`); the whiteboard is deliberately NOT a twin (one board
per session tab: a second click must show the same drawing), and the settings
entries keep deduping on their empty payload (`toolboxTools` in
`pages/home/config.ts`, wired through the same `HOME_TOOLBAR_EVENTS` registry as
the settings grid — a pinned test keeps the grids and the commands in step). The browser is an address bar over an iframe with
a per-session history (back / forward / reload; sites that refuse framing stay
blank, which the empty state says), a **free-size mode** that emulates a mobile
device viewport (resizable frame with edge/corner handles), and Open DevTools,
which opens the page in a real window because an iframe cannot hand out devtools;
the terminal is a console for commands the
OPERATOR types: `GET /terminal/info` names the directory (the session's project
directory — the selected Working directory wins) and `POST /terminal/run` executes one line
through `/bin/sh -c` there with a scrubbed environment, bounded by
`TOOLS_TIMEOUTS["user_terminal_timeout_seconds"]` and an output cap, answering the
exit code instead of raising. It is a one-shot console, not a PTY — an interactive
full-screen program has nothing to attach to — and it is NOT the agent's
`terminal` tool (that one keeps its HITL gate and sandbox wrapper; this one is the
human's own shell, loopback-only via the gateway). **The whiteboard** (`WhiteboardPanel.vue`) is a freehand Canvas2D board:
`composables/use-whiteboard-canvas.ts` owns the drawing math (a stroke is a
polyline of points NORMALIZED to the fixed 1280×800 logical canvas, so CSS size
changes never alter the drawing; one point paints a dot; the eraser paints the
paper colour; the PNG export always renders at the logical size on an offscreen
canvas) and `stores/whiteboard.ts` owns the boards (in memory, keyed by the
tab's `boardId`, undo/redo as two stacks — a new stroke clears the redo stack —
plus a 5 000-stroke cap; closing the tab does not delete the board). The tab is
SESSION-scoped and opened at the wide 640px width; there are no text/shape tools
and no persistence (a reload starts empty). **Add to conversation** exports the board to a
PNG, strips the data-URL prefix and emits `chat:add-image` with
`{sessionId, payload: {base64, name}}` — the SAME mitt relay shape as
`chat:file-mention`; `[sid].vue` pushes it into the pending `selectedImages`
tray (its frozen `mySid` filter keeps KeepAlive-cached pages from stealing the
drawing, and it enforces the 10-image cap), and the send path then carries it
like any pasted image. The board must never build a `MultiModalMessage`
directly: `handleSend` re-reads the tray and would drop it. A browser without
Canvas2D shows a fallback line instead of crashing.

The browser panel's address bar
suggests the persistent VISIT HISTORY: every navigation (iframe mode from
`stores/toolbox.ts::navigate`, CDP mode from the `page` frame the server reports —
the devtools frontend is excluded) records one row in the Dexie `browserVisits`
table (`composables/use-browser-history.ts`, schema version 3), so the list
survives a reload and an app restart. A repeat visit inside 30 s UPDATEs the
newest row instead of appending (CDP reports several frames per navigation), the
table is capped at 500 rows (oldest pruned), and the dropdown
(`BrowserHistoryDropdown.vue`) matches URL or title case-insensitively, newest
first, showing a favicon (hidden when it 404s), the relative age in the active
language and a Current session mark, with a clear action for the whole history.
Both panels keep their state in
`stores/toolbox.ts` because the sidebar unmounts an inactive panel.

Choosing a directory is one action with two runtimes: the desktop build (Tauri)
opens the OS folder dialog (`app/utils/project-directory.ts` →
`@tauri-apps/plugin-dialog`), the browser build opens the in-app picker
(`ProjectDirectoryPicker.vue`) — a browser cannot hand out an absolute path, so
there is no typing channel. That picker is the one deliberate exception to the
in-root rule (`GET /system/dirs`, `server/service/system_folders_service.py`):
it lists the direct **subdirectories** of one absolute path (names only, no
files, no contents; `FILE_BROWSER` caps the level) and sits behind the same
gateway auth/CORS/CSRF middleware as every other route. The path must be inside
an allowed browse root — the server user's home, the process default project
directory and `TEMP_DIR`, extended by `SHERRY_DIR_PICKER_ROOTS`
(os.pathsep-separated) — so the endpoint is not a whole-disk enumeration
oracle; ``parent`` is omitted when the go-up target would be refused. The toolbar's files
button (`pages/home/index.vue`) exists only while a session is open AND its
project directory is bound — the tree it opens is scoped to both, so an unbound
session shows no control at all (nothing to press, no empty picker) — and the
persisted sidebar body falls back to the session list whenever the button goes
away (last session closed, binding cleared).

## Configuration Files (`.env` / `.models` / `.network`)

The backend's user configuration is split by sensitivity into three project-root
files (`APP_HOME`, so a packaged app keeps them in its app-data dir):

- **`.env`** — TRACKED in git. Non-secret application configuration only
  (`SANDBOX_*`, `SHERRY_GATEWAY_*`, `SHERRY_AUTH_*`). Never put a key here.
- **`.models`** (gitignored; template `.models.example`) — the model families:
  provider / endpoint / key / local-model switch for main, auxiliary, TaskFlow
  decisions, compression, the four per-role subagent families, ITTT, VTTT, TTI,
  reranker, embedding and STT, plus the scanner's LLM selection. Loaded by
  `config/models_settings.py`.
- **`.network`** (gitignored; template `.network.example`) — network services:
  `TAVILY_API_KEY` + the `SEARXNG_*` backends, the `SHERRY_BROWSER_*` switches
  and `LANGSMITH_*` tracing (moved out of `sherry.jsonc`, which is tracked and
  must not hold a key). Loaded by `config/network_settings.py`.

Both files are JSON5 (flat `"KEY": value,` lines; comments and trailing commas
allowed). The loaders SEED a missing file from its template, overlaying the
values still found in a legacy `.env` (and, for the tracing keys, in
sherry.jsonc's old `LANGSMITH` object), then `hydrate` every key into
`os.environ` so the existing readers (`os.getenv`, the import-time feature
snapshots, subprocess scrubbing) are unchanged. Precedence is **explicit process
variable → `.models` / `.network` → legacy `.env` → registry default**: the
hydration skips an already-set key, and `config.path` hydrates BEFORE it
(re)loads the environment file — `config.path.load_env()` is the single reload
seam (bare `load_dotenv(..., override=True)` calls were replaced by it).

Two OPTIONAL internal families are configured here too, both system-level (they
are deliberately NOT part of the per-session agent config):

- `TASKFLOW_LLM_*` — the TaskFlow decision model. It serves the four internal
  calls `taskflow(action="plan")` / `taskflow(action="replan")` / the opt-in
  1–10 `self_eval.judge_step_self_eval` / `taskflow(action="finish")`
  (temperature 0). Non-taskflow callers stay on auxiliary: the subagent
  completion judge, the spawn/steer branches and the skill review.
- `COMPRESSION_LLM_*` — the summarization middleware's own model: the LLM
  summary (`_create_summary` / `_acreate_summary`). It does NOT serve memory
  review (the MAIN model, cache-warm by design) or the skill review (the
  auxiliary model).
- `SUBAGENT_LLM_*` — one shared family for both functional subagent modes
  (`executor` / `explore`). Legacy `EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` /
  `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*` names are read as fallbacks through
  `LLM_ENV_FAMILY_MIGRATION` and must be renamed to `SUBAGENT_LLM_*`; no
  per-role family remains. A CONFIGURED family (provider or api_base, or
  `MODEL_LOCAL=true`) serves every child mode and outranks the role's
  `model_tier`; an EMPTY family keeps the shipped `model_tier: auxiliary`
  fallback. `_RoleFamilyResolver` sits after the session per-mode profile and
  the named model override, before the tier/depth resolvers, and the output-cap resolver
  (`output_caps.resolve_child_max_output_tokens`) plus the structured-output
  identity (`_child_model_identity`) mirror that precedence — a configured
  family's `MAX_OUTPUT_TOKEN` drives the result-text caps and its
  `(provider, model)` keys the persisted degradation rung. The selected source
  (`role_profile` / `model_override` / `role_family` / `tier_main` /
  `tier_auxiliary` / `depth_main` / `depth_auxiliary`) is logged at spawn and
  recorded as one `subagent_model` trajectory event, and
  `GET /sherry-config/model-roles` answers every judge/role's
  `{family, configured, local, source, effective_provider, effective_model,
  max_output_tokens}` for the panel's inheritance labels. The opt-in self-eval
  stays on `TASKFLOW_LLM_*`; the CompletionJudge reuses `AUXILIARY_LLM_*` (no
  CJ_LLM family) — making the judge a different family from the executor is the
  heterogeneous-judge setup, and the Model Config tab says so.

Both are built by `models/LLMs/family_llm.py::build_family_llm` (exposed as
`build_taskflow_llm` / `build_compression_llm`): an empty provider + api_base
falls back to `build_auxiliary_llm()` (an existing deployment is unchanged), a
remote configuration builds the same client shape as auxiliary (bounded
timeout / retries / per-provider max-output), and `*_MODEL_LOCAL=true` reuses
the auxiliary GGUF — there is no second local model to download. A configured
`*_MAX_TOKEN` must be >= 200000 (200K) and `*_MAX_OUTPUT_TOKEN` empty or
>= 8192 (8K): the save path refuses a smaller value and the boot/runtime gates
abort, exactly like the main/auxiliary keys. ALL EIGHT role families share these
floors: `_CONTEXT_WINDOW_KEYS` migrates the legacy 131072 value for every key,
and `config.features.assert_agent_windows_valid()` is the one boot/runtime/spawn
gate — every SET role key is checked, and no subagent role may exceed the main
agent's context or output window (an unset family follows auxiliary, whose own
check owns it; an unset main output means the provider default, so there is
nothing explicit to compare). The expert spawn override
(`context_window_override` / `max_output_tokens_override`) is CLAMPED to the
main agent's windows with a warning instead of failing the spawn. The Model Config tab renders every
family as a model-profile card (the internal families' local entry reports the
aux family's download progress, the per-role families' reports the main
model's; the Test button probes the role families too), and an empty role
family shows a "keeps the role default tier" badge plus the backend's
effective-model/source line. A pre-existing `.models` gains a wholly missing
family block
on import (`ensure_models_config_file`), because the panel only renders keys the
file contains. A configured-but-unbuildable remote model (unknown provider)
logs a warning and falls back to auxiliary instead of stranding TaskFlow or
compression. An existing `.models` that still carries the previous `131072`
default is migrated to `200000` when the file is loaded
(`models_settings._ensure_context_window_floor`); any other below-floor value is
left for the boot gate to reject.

Drift is refused, not merged: `server/service/config/env.py` treats the moved keys as
`SPLIT_OUT_KEYS` (the two registries are the source of truth) — a legacy `.env`
line is neither shown by `GET /env` nor accepted by `PUT /env` (the error names
the file to edit). `GET/PUT /models-config` and `GET/PUT /network-config`
(mirroring `/sherry-config`) are the writers; the Model Config tab merges the three
sources and routes each group's save back to its own endpoint, while the
Model Network tab writes Tavily / SearXNG through `PUT /network-config`.
`.env` no longer gets a `.env.bak` (it is tracked — git is the backup);
`.models` / `.network` keep one. `GET /models-config` NEVER returns an
`*_API_KEY` value: each such entry is `{value: "", secret: true,
configured: bool}`, the panel renders a write-only password field, a blank
field on save/apply means "keep the stored key", and the connectivity probe
fills a blank key server-side from `.models` (the browser never holds it).

The Model Config panel's built-in local entry (embedding, reranker, ITTT / VTTT,
auxiliary) prefetches the same GGUFs the runtime would download lazily, with a
live progress bar. `config/features/infra_side/model_downloads.py` (`MODEL_DOWNLOADS`)
lists each family's files and their `model_weight` target; `models/downloader.py`
does the HEAD size probe plus a streaming `.part` write and atomic replace;
`server/service/models/downloads.py` runs one background worker per
family (HEAD/no-Content-Length files report bytes rather than a bogus percent,
an ITTT/VTTT GGUF already under `auxiliary_llm` is copied locally instead of
re-downloaded) and `GET /model-downloads/status` / `POST /model-downloads/download`
(family in the body) expose it. Live progress is PUSHED, not polled:
`server/service/models/download_events.py` sends `model_download_updated` through
`runtime/session/ws_push.py::broadcast_to_all` to every live socket (a download
is process-level, not session state), throttled per family by
`MODEL_DOWNLOADS["progress_push_interval_s"]` (0.25 s) with state transitions
forced, and the worker thread schedules onto the loop captured by the start
handler. The panel takes ONE status snapshot when opened or when a socket
reconnects, then applies frames; there is no polling interval. The code
embedder publishes the same event with `kind: "code_embedder"` and keeps its own
`/code-embedder/*` snapshot pair.

## Per-Session Agent Config (`server/service/config/agent.py`)

The Preset Character panel (the Menu entry renamed from Preset; it sits immediately after the System Config entry, which leads the nine-grid, and the right
sidebar's tab label — global and **Current session** alike — carries the same name) covers one JSON payload
per session in its last two tabs (Agent model / Skills), stored under
`StateKey.AGENT_CONFIG` (parked twin `AGENT_CONFIG_PENDING`, promoted at the turn boundary like
the model/thinking controls)::

    {"subagent_models": {"<role>": {profile}|null}, "skills": [...]|null}

The built-in TOOL set and the middleware chain are build-time contracts now — every main tool
is always available and every registered middleware always runs — so the payload carries
neither `tools`, `middlewares_disabled` nor `middleware_options`. A preset saved by an older
client still holding them re-applies: the sanitizer DROPS those keys instead of 400ing, and
`get_agent_config_state` strips them from a stored value so a reader never mistakes them for
live switches.

- `GET /agent/catalog` is the client's only source of role / skill names
  (`roles/loader.py`, `skills/loader.py::skills_catalog`; the `tools` and `middlewares` lists
  were removed with the configuration surface); the skill list carries the ACTIVE skills
  visible to main plus the Built-in / Third-party split (`builtin: false` = under
  `skills/plugins/`). `GET|PUT /sessions/agent_config` reads/writes the payload; the service
  rejects an unknown skill / role with a 400 that names it.
- **Tools** are not configurable: `ToolSelectionMiddleware` and `agent/tools/catalog.py` were
  deleted, so `build_main_tools()`' full list is what every session's model sees. The only
  remaining narrowing is plan mode's `PlanModeToolGate`.
- **Skills** (`AGENT_CONFIG["skills"]`): the names whose `<available_skills>` index entries enter
  the system prompt — `null`/absent = every skill (today's behaviour), an explicit list is EXACT
  (an empty list means only the required chain). `skills/loader.py::REQUIRED_SKILLS` is the
  multimedia chain (`image_to_text` / `speech_to_text` / `video_text_to_text` / `text_to_image`):
  the catalogue marks it `required`, serves it FIRST (the Skills tab renders those rows as locked
  chips with no checkbox), the service 400s on a payload that drops one, and
  `build_system_prompt` unions them back for a stale register value. `workspace/prompt_builder.build_system_prompt` reads the
  session's selection through `runtime/session/agent_config_view.py::session_skill_names` and
  passes `exact=` to `skills.loader.get_skills_text`; an explicit argument still outranks it.
  Because the index lives INSIDE the cached system prompt (`system_prompt_injection`'s three-tier
  cache), `agent_config_service.invalidate_session_prompt` clears that cache whenever a payload
  lands — at the live write and at the turn-boundary promotion for a parked one
  (`session_settings_service.promote_pending_settings_sync`) — and it deletes only
  `StateKey.SYSTEM_PROMPT`, never the frozen persona snapshot.
- **Session-end memory salvage**: MAIN-session deletion (`purge_session` →
  `background_reviews.salvage_session_memory`) snapshots the post-compaction checkpoint
  transcript, the session model, the system prompt and the tool face BEFORE any
  destructive step, computes the normal compression cutoff READ-ONLY (no
  summary/pruning/offload/state write), then schedules a detached two-wave
  memory review and lets the delete proceed immediately. Wave 1 reviews the
  prefix a compression would have discarded with the captured model/prompt/tool
  face (cache-warm); after it writes memory entries (stamped with the deleted
  session's id, not the derived wave key), wave 2 reloads
  memory, rebuilds the system prompt non-persistently, and reviews the preserved
  tail with a `memory`-only face. Both waves run under the BACKGROUND_REVIEW lane with
  per-wave derived session keys and no checkpointer; `_BackgroundReviewLimitTool` admits
  only `memory` (`metadata["background_review_memory"]`). The snapshot has a 5 s budget and
  every step is fail-open; side chats/subagent children do not run this path, and
  a process exit may abandon an unfinished background wave. Config:
  `BACKGROUND_REVIEW_CONFIG["session_end_review_enabled"]` / `session_end_review_timeout_s`.
- **Subagent models**: `subagent_models[role]` is a profile descriptor (the same shape as the
  session main-model override); at spawn `resolve_role_model_profile` reads it for the
  requester session and the child LLM is built with `build_main_llm_for_profile` (provider /
  key / base_url can change), with the role's `model_tier` as the fallback. `steer` re-reads the
  same profile so a steered run keeps its model.
- **Agent model** is the Sub-agent model tab renamed, split into **Main Agent** (the main agent's model — a profile
  picker whose "follow the environment config" entry maps to `null`) and **Sub-agent** (the per-role
  pickers). It is a PRESET-level field (`PersonaPreset.main_model`, applied through
  `PUT /sessions/model` so the session-model control stays the single owner of that key) rather
  than part of the agent payload. The Current Session Preset viewer puts Agent model FIRST (the session's own
  model pair is what it is opened for), and BOTH of its sub-tabs write through the
  session-model store — **Main Agent** is literally the same control as the toolbar's model switch
  (one store, one endpoint, so the two can never disagree; the toolbar shows the parked
  change with its "Takes effect next turn" badge) and Sub-agent keeps the role pickers.
- Presets carry the block (`PersonaPreset.agent`, no Dexie version bump); **Save preset** stores it,
  **Apply** writes it to the open session (the new-session dialog writes it for the session it just
  created), and the read-only Current Session Preset tab summarises it (skills read-only there, the
  subagent-model picker editable).
- **The agent-config tabs split into sub-tabs** where the catalogue has two natures: Tools =
  Built-in / MCP (`group === 'mcp'`), Skills = Built-in / Third-party (`builtin` flag), Agent model = Main agent /
  Sub-agent. The pills are a VIEW filter — the preset's draft stays whole, and the count (selected n/m) spans the whole catalogue.
- **Two built-in presets**, in display order
  (`client/app/composables/persona-catalog.ts::BUILTIN_PRESETS`): **Pure** (the full Operating
  Rules, a blank SOUL/USER/ROLE, nobody named) and **橘雪莉** (the DEFAULT — the same rules plus
  SOUL and the shipped character). Both return `{}` from `builtinAgentConfig`, so they share every
  skill, tool and middleware; the ONLY differences are SOUL and the character block. Neither ships
  a USER profile. The `sherry` id is unchanged (sessions already bound keep it); only its label
  became 橘雪莉. The old Emotional-companion preset, its strip helpers (`stripTaskSections`,
  `stripRelationshipLines`, `COMPANION_*`) and `builtinSkills` are gone.
- **AGENTS.md is not user-editable.** The persona panel's 运行守则 tab and the preset preview's
  AGENTS tab are removed; `EDITABLE_SYSTEM_FILE_NAMES` is the community set
  (`COMMUNITY_SYSTEM_FILE_NAMES` = SOUL/USER/ROLE), so the ordinary `PUT|PATCH /system_prompt`
  refuses AGENTS.md. `GET /system_prompt` still returns it (template loading needs it), and only
  preset creation writes it, through the creation-only `PUT /system_prompt/preset`
  (`write_preset_system_prompt_file`, backed by `_PresetFileStore`); `createSessionFromPreset`
  routes an AGENTS-bearing payload there and an ordinary apply through the community write.

## User Login (`server/service/auth_service.py`)

Opt-in login protection in front of the API, shipped OFF: a default install has
no account and `auth_settings.enabled = 0`, so nothing changes until someone
configures it.

**Two independent auth layers.** `gateway_auth_middleware` (Origin allowlist +
per-boot token) is unchanged and still the outermost gate;
`server/trigger/auth_user.py::user_auth_middleware` is the login gate and runs
last, so an unlisted Origin or a hostile page is refused before a session is
even looked at. The per-boot token is re-fetched by the CLIENT before every
socket (re)connect (`requestApi.refreshGatewayToken`, called from
`ws-ticket.ts::prepareWsTicket`), so a page that survives a backend restart
heals within one reconnect cycle instead of replaying a dead token until a
manual reload. The token is NOT a global response header: only the
`/auth/token` bootstrap returns it (body + one-shot `token` header); ordinary
responses carry no credential, so an unrelated fetch cannot hand a same-origin
script the token (2026-11-09 audit M3). The Origin allowlist defaults to the
Tauri webview origins ONLY; the Nuxt dev-server origins are an explicit
`SHERRY_ALLOWED_ORIGINS` opt-in (start.sh and the Tauri checkout auto-start
export them), so a local page or compromised dev server on :3000 cannot fetch
`/auth/token` or call the API in a packaged install (audit M4).
`server/trigger/cors.py::cors_origin_echo` (an `after_request`
handler) reflects the caller's Origin for allowlisted origins — credentialed
cross-origin fetches are refused by the browser when the response says `*`.

**ONE account, password only.** There is no username anywhere: the single
`auth_account` row (`CHECK (id = 1)` — the schema cannot hold a second) is
identified by nothing and login takes just the password. The JWT carries only
`sub`/`jti`/`typ` — no personal data.

**Inbound rate limits (design concept #28).** Two fail-open token buckets in
`server/trigger/rate_limit.py` (`WS_RATE_LIMIT`): one inbound `/sessions/ws`
frame per connection (burst 50, 10 frames/s; a starved burst is answered with
ONE `rate_limited` frame — the transition edge, never per dropped frame), and
`/auth/ws-ticket` mints per client address (30/minute). `enabled: false`
restores unlimited behavior; a limiter crash allows everything.

**Brute force is throttled, injection has no surface.** `_LoginThrottle`
(`server/service/auth_service.py`) counts consecutive failures per CLIENT
SOCKET ADDRESS and escalates: `AUTH["login_max_attempts"]` free tries, then
`login_lockout_base_seconds` doubling to `login_lockout_max_seconds`
(a locked client is refused BEFORE any hashing, 429 + `retry_after`), and a
success clears the streak. Every query in the store is parameterized
(`?` placeholders only — never string-built SQL), which the test suite pins
with SQL-shaped passwords, and a missing account still pays one dummy scrypt
verify so timing says nothing.

**Who must log in.** Loopback clients never do (`request.ip_addr`, the socket
address, not a header) unless `SHERRY_AUTH_REQUIRE_NON_LOOPBACK=0`; enforcement
requires BOTH the runtime switch in SQLite AND an existing account, so an enabled
switch can never lock a deployment out of itself. `/auth/status` reports the same
rule the middleware applies.

**Session.** scrypt-hashed password (`server/utils/password.py`, stdlib only,
parameters carried in the stored string), HS256 JWT (`server/utils/jwt_utils.py`,
`algorithms` pinned, `typ` claim separating access/refresh) in two HttpOnly
cookies: `sherry_session` (Path=/, 12h) and `sherry_refresh` (Path=/auth/refresh,
7d). The client never sees a token string; `/auth/login` and `/auth/refresh`
answer `{expires_in, user}` and the browser keeps the cookies. Refresh ROTATES
(the presented `jti` is blacklisted — a replay gets 401); logout blacklists both
`jti`s; `auth_service.start_blacklist_cleanup()` prunes expired entries on a
private event loop — NOT ``asyncio.run`` (see the Known Pitfalls entry: the
nest_asyncio patch plus Robyn's uvloop policy made the global run raise in the
janitor THREAD before awaiting, so every pass leaked a "never awaited"
RuntimeWarning and pruned nothing).

**WebSockets** carry no peer address in Robyn, so their gate is a ticket:
`GET /auth/ws-ticket` makes the loopback decision over HTTP and the handshake
spends the single-use ticket (`?ticket=`). The client prefetches one per connect
(`client/app/composables/ws-ticket.ts`, a lazy import so the socket layer does
not pull the whole auth bridge into every page).

**An expired session cannot strand the app.** A 401 that survives the transport's
rotate-and-replay (`requestApi.rotateSession()` → `'refused'`, i.e. the backend
ANSWERED and rejected; an unreachable backend never signs anyone out) emits
`auth:session-lost`; the auth-guard plugin clears the stale user and routes to
`/login`, so the form appears without waiting for the next navigation. The
scheduled rotation does the same on a refusal. Two related rules keep the guard
honest: a `/auth/status` probe that fails leaves the verdict UNKNOWN (never
"no login required") and stays retryable — the guard must not bounce a user away
from `/login` on a failed probe — and the connectivity banner reports a dead
socket as "backend unreachable" (the `navigator.onLine` hint is unreliable in
containers/webviews; it only fills in when there is no WS verdict yet) and stays
silent while nobody is signed in (the socket cannot connect by design then).

**Storage** is `src/data/auth.db` (`server/DAO/auth_store.py`): `auth_account`
(the single row: scrypt hash), `auth_settings` (single row = the runtime
switch; `SHERRY_AUTH_ENABLED` only _seeds_ a fresh row) and
`auth_jwt_blacklist` (`expires_at` in JWT seconds). Server tests isolate it with
the autouse `isolated_auth_store` fixture — no test may touch the real file.

**Client**: `pages/login.vue`, `middleware/auth.global.ts` (per-navigation
`/auth/status` decision), `stores/auth.ts`, `pages/home/components/AccountSettingsPanel.vue`
(menu → Account, a right-sidebar tab), `composables/bridge/auth.ts` (raw transport:
codes in, no generic toasts) and the transport's own 401 → refresh-once → replay
(`requestApi.refreshSessionOnce`, single-flight).

## Cron Jobs & Skill Binding (`skills/builtin/core/cron/`)

The cron engine is a builtin skill (`scripts/base.py::CronService`, jobs persisted to
`cron_jobs.json`), with the agent-facing facade in `scripts/core.py`, REST wrappers in
`server/trigger/http/cron.py`, and the panel in `client/…/CronPanel.vue`. A job can bind an
ordered list of skill names (`payload.skills`): on every run `_assemble_skill_prompt()` loads
each SKILL.md through `_skill_view(name, caller_scope="background")` and prepends it (wrapped
in an `[IMPORTANT: …]` header) ahead of the job message, counts the use (`bump_use`), and scans
the assembled prompt for injection patterns (warning only). The cron agent keeps its minimal
background tool set — skills arrive by pre-load, not by a `skill_view` tool.

Reference maintenance lives in `scripts/skill_refs.py` and keeps bindings honest when skills
move: `rewrite_skill_refs()` follows consolidation into an umbrella or drops pruned names (called
by the curator right after archiving and by `skill_manage(action="delete")`), and
`referenced_skill_names()` makes the curator's 90-day transition refuse to archive a skill that
some job still loads. Documented in the four-language `scripts/README*.md`.

## Concurrency Lanes (`runtime/lane/`)

Four process-level lanes, each an `asyncio.Semaphore` + active/queued counters, gate concurrent work instead of rejecting it: over-limit work waits FIFO.

| Lane       | Constrains                                                   | Default                                                               | Config key                               |
| ---------- | ------------------------------------------------------------ | --------------------------------------------------------------------- | ---------------------------------------- |
| `MAIN`     | main-agent turn (`_run_executor`)                            | `min(16, max(8, CPU))`, clamped up to `SUBAGENT + BACKGROUND_REVIEW` (12) → 12–16 | `LANE_SYSTEM["main_max_concurrent"]`     |
| `SUBAGENT` | child-agent executions (spawn + steer)                       | 8                                                                     | `LANE_SYSTEM["subagent_max_concurrent"]` |
| `BACKGROUND_REVIEW`    | background-review calls (`summarization/{memory_review,skill_review_runner,compression_todo,ptc_compile}.py`, 4 sites) | 4                                                                     | `LANE_SYSTEM["background_review_max_concurrent"]`    |
| `NESTED`   | `sessions_send` reply turns (serial)                         | 1                                                                     | `LANE_SYSTEM["nested_max_concurrent"]`   |

- Config: `config/features/infra_side/lane_system.py`; `validate_lane_config()` runs at server startup and enforces `main >= subagent + background_review` (all limits ≥ 1); `install_lane_lifecycle()` in `server/service/lane_lifecycle.py` validates, prewarms the manager, registers `set_drain_check(is_gateway_draining)`, and installs a bounded exit drain (`atexit`, `drain_all(timeout=0)` — never blocks exit).
- Queueing: a spawn that passes per-parent admission but exceeds the SUBAGENT lane is registered `PENDING` (no `forbidden`); `PENDING → RUNNING` happens inside the lane slot and only then is `started_at` stamped (queue wait is not run time). `PENDING` counts as active in registry queries and is killable; restore finalizes restart-leftover PENDING runs the same way at startup (silently — no announce), and orphan recovery covers same-lifetime lost tasks with `ended_reason="pending_orphaned"`.
- Drain mode: `set_drain_check(fn)` makes `Lane.acquire()` refuse (without consuming a permit) while the subagent gateway reports draining.
- Observability: `GET /lane-status` → `{main|subagent|background_review|nested: {name, max_concurrent, active, queued}}`.
- Hot updates (`LaneManager.set_concurrency`) only affect new acquires; in-flight slots keep their permits.

## Key Configuration

| File                          | Contents                                                                                                                                                                                                                    |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `config/features/agent_side/` | 63 per-object TypedDicts (summarization, guardrails, tool_result_eviction, iteration, execution_advisor, taskflow_infra, todolist_infra, tools_timeouts, completion_judge, evidence_ledger, evidence_cross_session, evidence_regression_gate, subagent_isolation, tool_parallel, image_gen, high_risk_guard, worktree_drift, ...) |
| `config/features/infra_side/` | 33 per-object TypedDicts (gateway, auth, bus, http_upload, retry_backoff, server_http, ws_stream, input_queue, heartbeat, cron, skill_scanner, mes_memory, curator, web_search, model_pricing, model_downloads, local_daemons, ...)                         |
| `config/features/__init__.py` | Aggregator — all 96 TypedDicts + instances re-exported                                                                                                                                                                      |
| `config/path.py`              | All filesystem paths (ROOT_DIR, SKILLS_DIR, WORKSPACE_DIR, ...)                                                                                                                                                             |
| `config/schema.py`            | Pydantic Config (SHERRY_ env prefix, mostly unused at runtime)                                                                                                                                                              |
| `config/sherry_settings.py`   | sherry.jsonc loader (TOOL_CALL_TIMEOUT_MINUTES, LOG_LEVEL, curator._; LangSmith moved to `.network` / `config/network_settings.py`)                                                                                                                                          |

## Import Rules

- `server/**` layering: trigger → service → queue|DAO → utils (enforced by import-linter)
- Cross-package bans (enforced by `uv run --no-sync lint-imports`, `[tool.importlinter]` in `pyproject.toml`; grimp counts function-level imports, so a lazy import does NOT satisfy them):
  - `agent/**` MUST NOT import `server/**`
  - `config/**` MUST NOT import `models/**`
  - `context_engine/**` MUST NOT import `agent/**`
  - `workspace/**` MUST NOT import `agent/**` or `context_engine/**`
  - `skills/**` MUST NOT import `server/**`
  - `skills/builtin/**` user scripts may still import `models`/`bus`/`channels`/`workspace`/`runtime` (one-way, by design) — this ban covers `server/**` only; whether to tighten those directions is evaluated separately and is not currently enforced
- Cross-boundary seams: `runtime/hooks.py` (callback registry) and `runtime/data_provider.py` (`PromptDataProvider`/`SkillWriteProvider`) are leaf modules importable from both sides — owners register at assembly time (server boot / `agent.core.init()`), consumers resolve at call time. Never reintroduce a direct import to cross a forbidden boundary. The transcript port is the third seam, in the agent's own direction: `agent/state_port.py` (`read_messages` / `read_interrupt` / `heal_interrupted_turn`) is the ONLY place the LangGraph checkpoint shape is read or rewritten — `server/` drives turns through it and never touches `snapshot.values["messages"]` or `aupdate_state` itself (a turn's INPUT messages and the auxiliary heartbeat agent stay the server's own business).
- `config/features/**` MUST NOT import from `agent/`, `server/`, or `models/` — config is dependency-free
- `config/**` is importable from ALL layers (no restriction)
- `pub/**` may import `config/**` only; `runtime/**` may import `config/**` and `pub/**`. Both MUST NOT import `agent`/`server`/`models`/`workspace`/`context_engine`/`skills`/`bus`/`channels`/`logs`. The read-only shadow HEAD reader lives in `pub/git_head.py`, so `runtime.session.git_head` never reaches into `agent`.
- `logs/**` may import `config/**` and `pub/**` only; every logic package may import `logs`, but `logs` must never import a logic package (the loguru redaction patcher lives in `pub/security/redact_formatter.py`, not under `agent/`)
- every numeric constant lives in a `config/features/**` per-object module (e.g. `SUMMARIZATION` in `config/features/agent_side/summarization.py`), never in a shared `num.py`

## Test Structure

```
tests/
├── agent/
│   ├── middlewares/          # one test file per middleware (summarization, task_intent, ...)
│   ├── tools/
│   │   ├── taskflow/         # test_dag_e2e.py, test_token_budget.py, test_deadline.py, ...
│   │   ├── todolist/         # test_todolist_e2e.py, test_store_sqlite.py, ...
│   │   └── subagent/         # test_spawn_direct_e2e.py, test_queue_e2e.py, ...
│   └── core/                 # test_built_agent_wrappers.py
├── workspace/                # test_prompt_builder.py, test_prompt_builder_todos.py, ...
├── config/                   # test_features_agent_side.py, test_features_infra_side.py, ...
├── server/                   # mirror of server/ source
├── context_engine/           # mirror of context_engine/ source
├── checks/                   # unit tests for the five-dimension ratchet gates
├── property/                 # hypothesis invariant tests (boundary shard)
└── run_tests_split.py        # CI gate: 3-process runner (A=unit, B=integration, C=regression)
```

Markers: `unit`, `integration`, `module`, `system`, `regression`, `llm_e2e` (deselected by default), `fsm`, `recovery`, `perf`, plus the five-dimension coverage markers `scenario`, `boundary`, `combination`, `property` (the marker recorder is global via `tests/conftest.py`).

Five-dimension ratchets (all baselines under `scripts/checks/`, all nightly workflows except the CI assertion step):

| Dimension | Gate | Shards | Baseline | Workflow |
|---|---|---|---|---|
| assertion | `check_assertion_coverage.py` | AST scan | `assertion_coverage_baseline.json` | `ci.yml` |
| mutation (experimental, not a gate) | `check_mutation_coverage.py` | `temp/mutation/stats.json` | `mutation_coverage_baseline.json` (uninitialized) | `mutation-coverage.yml` |
| scenario | `check_scenario_coverage.py` | `temp/scenario-coverage/` | `scenario_coverage_baseline.json` | `coverage-ratchets.yml` |
| boundary | `check_boundary_coverage.py` | `temp/boundary-coverage/` | `boundary_coverage_baseline.json` | `coverage-ratchets.yml` |
| combination | `check_combination_coverage.py` | `temp/combination-coverage/` | `combination_coverage_baseline.json` | `coverage-ratchets.yml` |

`ratchet_common.py` is the shared shard loader/merger/comparator. A baseline may only be rewritten by `scripts/checks/<gate>.py --update` in a reviewed commit; normal runs fail on coverage drops, metadata drift, or unregistered cells. The mutation gate is experimental and NOT wired into CI (`mutation-coverage.yml` is a best-effort diagnostic); `check_mutation_coverage.py` rejects an all-zero baseline so zero mutants can never be locked in as a floor, and the assertion gate in `ci.yml` enforces dimension 1.

`tests/full/` is excluded from the split runner (`--ignore`) and every live-LLM file there is tagged `llm_e2e`, so a bare `pytest` run never collects them. Run one explicitly with `uv run --no-sync pytest -m llm_e2e tests/full/<file>` — addopts default to `not llm_e2e`, so the explicit `-m` is required. Because process startup/teardown dominates the wall clock, run `tests/full/` **one file per process under an external watchdog** (e.g. `timeout 1500 uv run --no-sync pytest -m llm_e2e tests/full/<file>`); measured: 47 cases ≈ 10.8 min of net test time but ≈ 73.7 min wall clock when batched. Hermetic tests belong in the standard tree, not `tests/full/`.

`evals/` sits beside the pytest tree: a homegrown, sandboxed framework with
ten registered suites (`uv run python evals/evals.py [suite]`; the `graph_rag`
suite
needs the eval-only dependency group — `uv run --group evals python
evals/evals.py graph_rag` — because `ragas` (and the `langchain-community` it
hard-imports) is the harness's only consumer and stays out of the shipped
runtime closure). The external benchmarks are `deepswe`
(DeepSWE tasks: the host checkout is bind-mounted into the task's own Docker
image, only the `terminal` tool is replaced by a `docker exec` bridge, and the
task's separate verifier image grades the agent's `git diff`),
`terminal_bench` (Terminal-Bench tasks: the task image is built, the agent works
inside it through the same bridge, and the task's `run-tests.sh` pytest verdict
judges the run; multi-service compose tasks are reported unsupported),
`agentbench` (AgentBench's official DBBench test set —
https://github.com/THUDM/AgentBench, `data/dbbench/standard.jsonl` from a pinned
checkout, its official table rows materialised in SQLite, the official
`execute_sql` / `commit_final_answer` function names, and AgentBench's own
comparison rules; INSERT/DELETE/UPDATE rows are reported unsupported), and
`toolbench` (ToolBench's official test instructions + official
`test_query_ids` — https://github.com/OpenBMB/ToolBench, with the data mirror
https://huggingface.co/datasets/Adorg/ToolBench pinned for reproducibility — tool
execution through the official RapidAPI proxy, the
official answer format, and the official ToolEval evaluator imported from the
pinned repository). No suite invents its own questions: the container suites
clone their task trees into `~/.cache/sherry_evals` (never the repo); the two
new suites download the benchmarks' own data into the same cache and need
their own keys (`TOOLBENCH_KEY`, `MAIN_LLM_API_KEY`, an OpenAI-compatible
ToolEval judge key); every external suite has a `--dry-run` and SKIPS loudly
with a non-zero exit when its prerequisites are absent.
`coding_capability` is the coding baseline — it drives the REAL main
agent (`server.service.messages.async_generate`) over a self-designed task set,
judges every task with that repository's own `python -m pytest`, fails a task
whose diff touched the tests, pins the thinking switch, and reports provider
failures as invalid runs (excluded from the pass rate) instead of capability.
External-bench binding also honours `SHERRY_EVAL_SLIM_PROMPT=true`
(`evals/external_bench.py::bind_external_session`): the session is marked with
`StateKey.WORKSPACE_SKIP_SKILLS` and `workspace/prompt_builder.py` drops the
skills index AND the `## Skill References` block from the cached prompt (the
tools' own schemas describe the benchmark work). Opt-in, read only at binding,
fail-open; the persona and the file-reference block stay.
The suites that repoint `config.path.WORKSPACE_DIR` through
`SHERRY_WORKSPACE_DIR` (coding_capability, deepswe, terminal_bench,
agentbench, toolbench) re-exec in their own process; `baseline.json` next to
each suite is the version-controlled reference (threshold + model id).

**IMPORTANT**: `tests/agent/tools/subagent/conftest.py` installs sys.modules stubs at collection time. When running multiple test dirs in one process, use the stub-tolerant loading pattern from `tests/agent/tools/taskflow/conftest.py`. The split runner (`tests/run_tests_split.py`) avoids this by running groups in separate processes.

## Conventions

- **Python 3.13** (StrEnum, PEP 695 type aliases, typing.override)
- **Config**: one TypedDict + one instance per feature in `config/features/<side>/<name>.py`, re-exported via `__init__.py` — NEVER use bare dict literals for feature config
- **Middleware hooks**: `abefore_model(self, state, runtime=None)`, `aafter_agent(self, state, runtime=None)` — LangChain 1.3.9 signatures; after_agent runs in REVERSE list order
- **Tool registration**: `@tool("name")` + `build_*_tools()` factory + `_MAIN_TOOLS_BUILDERS` list in `agent/tools/__init__.py`
- **Test fixtures**: `isolated_db` (tmp SQLite), `build_main_tools_real` (stub-tolerant), `scan_skills_real`
- **Docs language** (`scripts/check_doc_language.py`): the parity gate compares
  STRUCTURE across the four languages and the link gate only resolves targets, so a
  label from ANOTHER language used to pass every gate — live-verified twice: Chinese UI
  labels inside English sentences (Model Config, Continue generation … in the README's Runtime section
  and six wiki pages) and the localized Model Config label inside the Japanese/Korean
  READMEs. The rules are per document language, in ONE table: ENGLISH documents
  (`README.md` plus every `wiki/**/README.md`, nested pages included) may carry no CJK
  ideographs at all, while the JAPANESE / KOREAN documents (`README.ja.md` /
  `README.ko.md` and their wiki siblings) may carry no SIMPLIFIED-CHINESE-ONLY character
  from the shared list in `scripts/data/simplified_chinese_only.txt` — a Simplified-only
  form (for example, the simplified character for "time", "figure" or "ask") is a
  Chinese leak, while kanji Japanese also uses is fine. That list is curated, not
  exhaustive: characters whose simplified form is ordinary Japanese (shared numerals
  and everyday characters) are deliberately absent, so a label built only from shared
  characters (Model Config, Fork) is NOT detectable — the gate targets mixed-language
  prose, not every possible label. It ignores what is not prose: fenced blocks, inline
  code spans, HTML comments and markdown link TARGETS (a link may point at a
  Chinese-named file); the four language names in their native scripts are allow-listed
  for the language switcher. The Chinese source pages are never scanned (they are the
  source language); `AGENTS.md` is outside the parity set. A genuine label goes in a
  code span, never the allowlist. The SAME list backs the client gate:
  `client/scripts/i18n-align-core.mjs` (CJK runs / Simplified-only detection /
  leaf walker) is called by both the vitest gate and the pre-commit hook — an `en`
  value may carry no CJK, a `ja`/`ko` value no Simplified-only character, in both
  the four central dictionaries and every SFC `<i18n>` block (that gate caught the
  same Menu → Preset Character label leak in `en.json` and five inline blocks).
  `tests/scripts/test_check_doc_language.py` pins prose findings, the per-language
  rules, the non-prose exemptions, the allowlist and the file selection.
- **Docs parity** (`scripts/check_docs_parity.py`): gates every four-language README group on structure plus semantic metrics — link-target sets with per-target language variants (a translation that links a foreign README the EN reference does not link fails, while the language switcher and own-language links pass), per-section body-length ratio plus a non-empty check for even the smallest EN sections, a language-independent heading-marker sequence (inline code spans + link targets, order-canonicalized) that fails a heading reordered under an unchanged level sequence, and a per-section invariant-token multiset (code spans + file paths + ENV names + numbers, matched by substring so dropped backticks are not drift) that fails a long but stale translation which lost ≥2 code-span/path tokens or all of them. Section pairing matches headings by marker fingerprint first, then occurrence index (the index-fallback count and the marker-less-reorder residual limitation are printed in the summary). The ratio band is a calibration snapshot: `--calibrate` prints the per-language distribution and its margin, and `tests/scripts/test_check_docs_parity.py` pins the smallest legitimate ratio at ≥1.15× the band so a denser legitimate section turns the test red before the band silently narrows — re-run `--calibrate` and update the constants' comment before changing any band. Exempting a group via `ALLOWLIST` is a last resort: the reason must contain an explicit "Fixing the document(s) is wrong because …" clause followed by a substantive rationale, be ≥40 chars, and may not open with placeholder text; stale entries fail the gate, and tests pin the mapping empty so every addition requires an explicit test edit
- **Client i18n alignment (single gate)**: `client/scripts/i18n-align-core.mjs` is the single source of truth; the `i18n-align` hook (`scripts/hooks/i18n-align.sh` → `client/scripts/check-i18n-align.mjs`, also `pnpm run check:i18n`) and `i18n-align.test.ts` both call it. It always checks (1) the four central locale files share the exact flattened key set, interpolation placeholders and root namespaces; (2) central values are in the right language; (3) every SFC `<i18n lang="json">` block declares all four languages with identical key structure and right-language values; (4) every static `t()`/`tm()`/`safeT()`/`$t()` key in an SFC resolves against the central locales or that file's inline blocks. The static-key regex keeps the old lookbehind (no `emit('send')` false positives; dynamic keys out of scope). Test evidence lives in `client/scripts/check-i18n-align.test-report.md`.
- **Commits**: angular conventional (commitlint enforced), pathspec-only (`git commit -- <files>`)
- **File naming**: snake_case enforced by pre-commit hook
- **Line length**: 100 chars (ruff)

## Command Interception (`agent/security/command_interception/`)

`evaluate_command(command, ctx)` is the one pure engine for shell-command policy
(no imports from middlewares/tools/server). `SafeShellTool._run/_arun` calls it at
execution time; `HumanInTheLoop`'s `ApprovalPipeline.check_command` consumes the
same result on the main chain; subagent / PTC / LDW inherit it through the
terminal tool.

- **Parser**: quote-aware POSIX segmentation; wrappers `sudo/env/nohup/command/exec/time`
  (depth ≤8); `sh|bash|zsh|dash|fish -c` and `cmd /c` recursion (depth ≤3,
  variants ≤32); suspicious constructs (`$(...)`, backticks, `eval`, heredoc,
  ANSI-C quoting, `base64 -d | sh`, PowerShell `-EncodedCommand`). Past the
  32-segment cap the skipped raw text is kept as `truncated_tail`: the engine
  adds `truncated_command` (PROMPT_USER on main / FORBIDDEN non-main) and runs
  the legacy danger + hardline regex fallbacks on that tail only. Windows is
  narrow: cmd `&` splitting under a cmd shell, PowerShell `-Command` literal
  recursion. The parser is a mitigation, not a shell interpreter — the OS sandbox
  stays the boundary.
- **Hardline**: FORBIDDEN in every scope and mode (never overridable): force `rm`
  on absolute/root targets or `--no-preserve-root`, `mkfs`, `dd of=/dev/*` in any
  argument order, `shutdown`/`reboot`/`halt`/`poweroff`, fork bombs, `chmod`/`chown`
  on absolute roots, block-device redirects, `sysctl -w`, `iptables -F`.
- **Severity**: CRITICAL findings (recursive-force rm, git destructive
  push/reset/checkout/restore/clean, remote pipe to shell, destructive SQL,
  publish, cloud-metadata/loopback-write SSRF, Windows force-delete/URL-exec)
  prompt on the main chain and are FORBIDDEN for non-main callers (unless
  `sandbox_operator` inherited). Preserved existing DANGEROUS patterns
  (`pip install`, `rm -r`, docker/kubectl, …) still prompt on main; unmatched
  commands stay sandbox-first ALLOW. Quoted local text (`git commit -m "explain
  rm -rf /"`) no longer false-positives hardline.
- **Suspicious**: PROMPT_USER on main (SMART cannot auto-approve), FORBIDDEN
  non-main; YOLO/inherited operator still allows everything except hardline.
- **User rules**: optional `SRC_DIR/data/command_rules.json` (override
  `SHERRY_COMMAND_RULES_PATH`), schema v1 prefix rules with `alts` and
  `allow|prompt|forbidden`, mtime-cached, malformed file disables only that layer.
  No project rules (there is no project-trust model). `allow` may lift main-chain
  normal prompts, never hardline/CRITICAL/suspicious, and never bypasses the OS
  sandbox — `bypass_sandbox` is always False by design.
- **Audit**: `audit.record_decision` writes a fail-open `command_interception`
  trajectory event (`decision/risk/rule_id/heuristic_id/segment/scope/platform/source`).
- **Compatibility**: `humanInTheLoop/detection.py` re-exports `HARDLINE_PATTERNS`,
  `DANGEROUS_PATTERNS`, `detect_hardline_command`, `detect_dangerous_command`;
  terminal keeps `DANGEROUS_COMMAND_REGEX` and the `_check_dangerous` /
  `_check_hitl_danger` method names. Tests: `tests/security/command_interception/`,
  `tests/perf/test_command_interception_perf.py`.

## Known Pitfalls

- **`asyncio.run` is unusable in a server worker thread.** `server/__main__`
  applies `nest_asyncio`, whose replacement `run` first asks the CURRENT event
  loop policy for a loop; Robyn then calls `uvloop.install()`, replacing the
  policy class nest had patched. In any non-main thread that lookup raises
  `RuntimeError: There is no current event loop in thread …` BEFORE the
  coroutine is awaited — the coroutine is garbage-collected with "never
  awaited" and the work never runs (measured in the packaged backend
  2026-12-05, every 300 s). Background threads must create a private
  `asyncio.new_event_loop()`, close the coroutine on failure and close the
  loop; `server/service/auth_service.py::_prune_expired_blacklist_once` is the
  worked example.
- `workspace/` in `.gitignore` is anchored (`/workspace/`) — live persona files are NOT tracked
- `tests/agent/tools/subagent/conftest.py` pollutes `sys.modules` globally — use stub-tolerant imports in cross-suite tests
- `agent/core.py::init()` imports `skills` lazily and calls `build_skills_snapshot()` at assembly time (server boot); a process that never calls `init()` still gets a live disk scan from `scan_skills(use_cache=True)`
- `Summarization` has both sync (`_apply_compression`) and async (`_aapply_compression`) paths — changes must cover both
- the subagent registry, TaskFlow, todolist, evidence ledger and board queue share ONE SQLite file (`src/data/registry.db`, tables `subagent_runs`/`task_flows`/`todos`/`evidence_events`/`kanban_*`/`task_attachments`); `server/service/session/registry_migration.py` copies the legacy per-store DBs into it at boot (column-intersection, type-checked, `*.bak` backup, idempotent). Tests isolate through each store's `_DB_PATH`/`EvidenceLedger.LEDGER_PATH`
- the background-review jobs are split into `summarization/{memory_review,session_end_salvage,handoff_tree,skill_review_runner,ptc_compile,compression_todo}.py` with shared `background_scaffold.py` / `_common.py` and the `skill_review.py` gate; `background_reviews.py` is a re-export facade whose module proxy forwards attribute writes to those modules, preserving the historical test monkeypatch seams
- `taskflow(action="resume")` and `taskflow(action="run_task")` both dispatch via `_dispatch.dispatch_child` — the seam is monkeypatchable
- after_agent hooks run in REVERSE list order — first registered = last executed
- lanes are an explicit FIFO waiter queue with a LIVE limit (no semaphore swap): `set_max` applies immediately even while the lane is saturated — raising admits parked waiters, lowering stops new grants until releases free capacity — and a waiter cancelled after its grant returns that slot. A cross-loop `acquire()` logs a warning and drops the old loop's parked futures.
- a session's BOUND project directory is snapshotted into the GLOBAL bare
  store `APP_HOME/checkpoints/store` before the first write of each turn
  (`agent/tools/pub_base/shadow_git.py::ensure_checkpoint`): write_file,
  patch_file, terminal and python_repl all call it, and it is fail-open — a
  broken store logs a warning and the write proceeds. The user's `.git` is
  NEVER initialized, staged, committed, reset, checked out or worktree'd; the
  shadow store uses `GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE` isolation with
  one `refs/sherry/<hash>` chain per project (the shared repo's default HEAD is
  `refs/heads/_default`). The shared `info/exclude` carries the deny patterns
  (secrets, bulk dirs) before `git add -A`; each project's chain keeps the
  NEWEST `SHADOW_GIT["max_snapshots"]` (100) commits — every session including
  subagents shares one project's chain, so a small budget collapsed the restore
  window to the last step or two once a fan-out ran concurrently;
  `ensure_checkpoint` dedupes per session per turn, and the bare store's delta
  compression keeps the window small. The cap is a SOFT cap on HISTORY: the
  first snapshot of a turn records that turn's FLOOR (the tip it replaced) in
  `projects/<hash>.json`, the prune never cuts past an ACTIVE floor (one turn
  may legitimately own more than 100 commits — one per fan-out child, plus the
  edit-message restore pair) and the excess is released when the turn ends and
  its floor stops matching; pruning drops the OLD end with `git replace --graft`
  on the oldest kept commit (moving the ref backwards would discard the NEWEST
  snapshots instead), so every surviving hash — the tip included — stays stable.
  A floor persisted by a previous process is discarded on load (turn numbers are
  process-relative, and a collision must not roll back an older turn).
  Restore takes a pre-restore snapshot
  and supports one file or the whole tree — internal only: the agent-facing
  `checkpoint` tool and the panel's reset route were removed, so no user- or
  model-reachable rollback surface remains. `SHADOW_GIT["store_dir"]` (or `SHERRY_SHADOW_GIT_DIR`)
  points the shared store at a run-scoped directory — the eval harness uses it so
  instances never share snapshots — and
  `freeze()` / `wait_for_idle()` are the write barrier a harness uses to stop
  snapshot writers before it reverts. The git-graph panel reads the shadow chain (branch label
  `checkpoint`), and `git_head` announces `checkpoint@<hash>`. An UNBOUND
  session is untouched, and reads are never gated.
- the three tool classes that used to inherit from the archived
  `langchain-community` / `langchain-experimental` base classes
  (``FormattedWriteFileTool``, ``SafeShellTool``, ``TimedPythonREPLTool``) are
  re-based on plain `BaseTool` with the schemas reproduced locally — the field
  names, descriptions, required sets and the `str -> [str]` commands
  normalization are byte-identical, pinned by
  `tests/agent/tools/test_tool_schema_goldens.py` (which also asserts those
  modules no longer import the archived packages at all)
- file writes go through `file_write_lock` (`agent/tools/pub_base/file_lock.py`: in-process per-path `threading.Lock` → cross-process `flock`) plus `atomic_write_text_no_follow` (`atomic_write.py`); `patch_file` adds a two-layer CAS (fingerprint at read, `expected_revision` re-asserted just before the `os.replace`). Its fuzzy ladder (`pub_base/text_matcher.py`, 11 strategies, first match wins) strips a copied snippet's line numbers (`N|` / `N: ` / `N<tab>`) and unescapes `\uXXXX` before the fuzzy ones, refuses `replace_all=True` for the lossy `BROAD_MATCHERS` (a global replace must not land on a lookalike), re-indents a fuzzy replacement to the file's own indentation and rewrites its straight quotes into the region's curly ones (only when the region uses that kind exclusively — mixed code/prose keeps straight quotes).
  The same tool also carries a MULTI-FILE patch mode: a non-empty `patch` argument selects it (`*** Begin Patch` … `*** End Patch` with `*** Add File` / `*** Update File` + `@@` hunks / `*** Delete File` / `*** Move to`, Codex-compatible), while an empty one keeps str_replace byte-identical. `file_tools/patch_parser.py` validates headers/hunks/paths (relative only; `..`, absolute and drive-letter paths refused) with caps (1 MB, 100 ops, 100 hunks/file, 20k lines); `file_tools/patch_apply.py` runs preflight on every path through `resolve_tool_path` (external/self gates) and SIMULATES the whole patch in memory (existence, binary refusal, destination collision, the same 11-strategy matcher) so a refusal changes nothing, then commits op-by-op under `file_write_lock` + `atomic_write_bytes_no_follow` with the revision CAS (`absent` for a create), `_format_py_code` for `.py`, `note_edit`, `sync_edited_file`, `claim_notice_for`, a per-path evidence-stale mark and ONE `ensure_checkpoint` for the patch; a commit failure stops the run (applied ops stay, the rest report `skipped`, no rollback). Patch mode deliberately has NO read-license gate (same CAS-only contract as str_replace); add→update and delete→add inside one patch are supported and a move may carry hunks. Tests: `tests/agent/tools/file_tools/test_patch_parser.py` and `test_patch_file_patch_mode.py`.
- `write_file` needs a READ-BEFORE-WRITE LICENSE to overwrite an existing file: a complete `read_file`, or this session's own earlier whole-file write (`agent/tools/pub_base/read_state.py` — process-local, keyed by session + resolved path, advanced by the session's own append/patch, lost on restart). `read_file` itself is the first context cut: the window is bounded by BOTH `TOOLS_TIMEOUTS["read_file_token_budget"]` (4 000, CJK-aware — the same budget means the same context cost in every language) and the caller's line `limit` (the stricter wins, truncation always at a line boundary), and a re-read of an unchanged file the session READ in full answers with a pointer instead of the content. A single line whose cost alone exceeds `TOOLS_TIMEOUTS["read_file_max_line_tokens"]` (4 000) is clipped inside itself (`...[N chars clipped]...`) and reported `truncated: true` (no write license off it) — WHEREVER the line sits in the page and even when the page budget is switched off, so one minified line can never ride the response whole. Because `offset` counts LINES there is no read_file address for the rest of a clipped line: the hint names the tools that reach it (`search_files` with context, `terminal` / `python_repl`).
- `search_files` gained ZCode's output modes: `output_mode="count"` returns one `{"path", "count"}` entry per FILE (the page is cut over files; the number is the match count — rg's `--count-matches` distinction) in BOTH engines, `multiline=true` lets the pattern span lines (rg `-U --multiline-dotall`; the walk reads the file with `newline=""` and scans the text with `re.DOTALL`, so both engines see the same bytes and matches report their STARTING line), and `type=<language>` maps a language name to filename globs both engines apply identically (21 languages in `_TYPE_GLOBS` — no dependence on rg's own `--type` table; unknown names are a tool error listing the set; `file_glob` and `type` union). Count aggregation runs over the usual `--json` match frames rather than rg's own count frames (frame contract stability), and both engines' counts key paths through `display_path(resolved)` so they agree. Tests: `tests/agent/tools/file_tools/test_search_modes.py` (both engines compared).
- `write_file` / `patch_file` no longer run LSP write-time formatting or sync hooks (removed with the agent-facing LSP integration; `.py` keeps autopep8). Oversized files add three gates: the input schema refuses binary extensions and blocking device paths before any syscall (a FIELD validator, so the tool node keeps the refusal text instead of a blank "fix the error"); a WHOLE read (offset=1 + the default limit) of a file at or above `TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]` (256 KiB) is refused with its size and an offset/limit hint (a range read is never refused); and at or above `read_file_fast_path_threshold_bytes` (10 MiB) the reader streams `read_file_stream_chunk_bytes` (64 KiB) chunks — incremental decoding, an exact `total_lines`, only the window retained (one clipped line head at most) — returning `oversized: true` + `truncated: true` and NO write license, with `truncated_by_token_cap` separating the token budget from the line window. `_line_token_cost` short-circuits past the per-line cap, so a 500 MB single line costs ~13 600 chars, not 500 million. Its revision rides into the atomic write as `expected_revision`, so a file the session never read is refused and a change landing after the read is refused too; a partial read licenses nothing, `append` alone licenses nothing, a summarized-away read loses its license (`agent/middlewares/summarization/compression.py` drops the license of every read whose `read_file` result the compression discards — the preserved tail's later reads keep theirs, and the scan is fail-open), and a directory/symlink target skips the gate (its write fails with its own error). A GJC LINE SELECTOR rides the `file_path` argument instead (`file_tools/line_selector.py`): `src/app.py:50-200` reads those lines, `:50-200,960-973` several ranges, `:42` one line, `:conflicts` the git conflict hunks (from `<<<<<<<` to its `>>>>>>>`), `:raw` the file without the `N|` numbering — the selector wins over offset/limit, a single range translates into the ordinary pagination machinery (token budget, streaming, whole-read refusal bypass all keep working, and a complete single-range read still licenses), while multi-range/conflict views are discontiguous (`...`-joined, `selected: true`), capped at 2×`file_tools_read_max_limit` lines, clamped past EOF with a hint, and NEVER license a write; the Windows drive-letter colon is safe (the selector is only the LAST colon and only when the suffix matches the grammar, so `C:\file.py` stays a path and `C:\file.py:50-200` splits) and the schema's binary/device check strips a selector first (`archive.zip:10-20` is still refused).
- `terminal` / `python_repl` / ast-grep rewrites bypass all of it (subprocesses take no lock) — that boundary is deliberate, not an oversight.
- the skills index (`<available_skills>`, built by `skills/loader.py::get_skills_text`) renders each skill's `description` plus two frontmatter signals — `when_to_use` (**required** on every skill the skill review / curator create or patch, and now carried by every shipped built-in) and `when_not_to_use` (also present on the built-ins) — all three token-bounded CJK-aware (60/50/50 tokens, `truncate_by_tokens`) and XML-escaped; the client's skill tooltip shows the same fields. The curator writes a second, narrower level into the umbrella BODY: every `##` sub-capability section opens with its own `**When to use:**` line (plus `**When NOT to use:**` when a real exclusion exists), and its deterministic fallback extracts both from the merge reasons.
- a taskflow step may bind skills (`skills: ["browser"]`): `build_task_with_dep_results` (TaskFlow dispatch) and LDW's `compiler.build_step_prompt` prepend each SKILL.md via `_skill_prepend.prepend_skills`, mirroring cron's `[IMPORTANT: …]` header + fail-open binding + `bump_use` + injection scan — so the child receives the skill directly and the orchestrator never relays it through its own context. `taskflow(action="plan")`'s planner may emit the field and `taskflow(action="update_steps")` may change it.
- `terminal` accepts a per-call `timeout` (seconds; default `TOOLS_TIMEOUTS["terminal_timeout_seconds"]` = 120, ceiling `terminal_max_timeout_seconds` = 600 via `_resolve_timeout` — 0/negative means 'unset') and a `run_in_background` flag: a backgrounded command returns immediately with a `bg-<hex>` task id, its output goes to a RETAINED file under the session's `evicted/` (`terminal-bg-<task-id>.log`, never a sweepable temp file) and STAYS there after the command exits — the log is the durable record (`terminal_bg(action="output")` reads it while running AND afterwards; only session deletion removes it), the watcher on the server loop announces the exit (WS frame `terminal_bg_exit` + a `background_task` auto-turn). `terminal_bg(action="list"|"output", task_id=...)` (`scope=main_only`, catalogue group `terminal`) is how the agent reads status and a bounded 8 KiB TAIL; the per-session live task count is capped by `TERMINAL_BG` (10), and `purge_session` SIGTERMs a deleted session's running tasks before its folder goes.
- terminal HITL cards can offer **Allow for this session** (`decision: "session"`): it writes the command's two-word pattern to `HITL_SESSION_APPROVED_KEY`, while `approve` stays one-shot. The option is sent only for cacheable ordinary commands; dangerous commands, confirm-all and clawhub never write it, and `check_command` moves dangerous detection BEFORE Layer 6 so a stored pattern can never auto-approve a dangerous command (permanent Layer 5 ALWAYS still wins). The card labels are four-language.
- on Windows the UNSANDBOXED spawn prefers a Git-for-Windows `bash.exe` (`pub_base/shell_resolver.py`, standard paths then inferred from `git.exe`, cached per process): the tool promises a POSIX shell, and `cmd.exe` would quietly change what `&` / `&&` / `$()` / `2>&1` mean. The SANDBOXED shell is owned by the backend (`SandboxBackend.sandbox_shell(cmd_str)`, default `/bin/sh -c`): the Windows override answers `cmd.exe /c` while AppContainer is active — MSYS2/Git Bash cannot initialise inside an AppContainer (its runtime needs global named objects, a process dies with `STATUS_DLL_INIT_FAILED` before `main`) — and Git Bash (COMSPEC when no bash exists) when `SHERRY_WIN_SANDBOX_APPCONTAINER=0`. POSIX-only syntax (`;`, `$()`, `export`) therefore does not work in the confined Windows shell.
- the Windows sandbox backend (`pub_base/sandbox_win.py`, registered lazily for `platform.system() == "Windows"`) is a launcher, not a wrapper: `wrap()` returns `[sys.executable, "-c", <zlib+base64 launcher>]` because process-creation attributes cannot be changed after the fact (compression is load-bearing: the AppContainer code pushed plain base64 past the 32 767-char argv limit, ~8 KB compressed now). The launcher (1) creates a per-user **AppContainer** profile (`CreateAppContainerProfile`, else `DeriveAppContainerSidFromAppContainerName`), grants the package SID an inheritable allow ACE on every `writable_roots` entry plus read+execute on the command's executable, a venv's base interpreter (`pyvenv.cfg` `home` + `Lib`/`DLLs`/`python*.dll`) and the launcher's own interpreter, then creates the child with `PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES` (0x20009 — the 0x20000 input bit is part of the identifier) + `EXTENDED_STARTUPINFO_PRESENT` and only the `internetClient` capability when the network is allowed; `%SystemRoot%`/`%ProgramFiles%` are skipped (they already grant `ALL APPLICATION PACKAGES`), and Windows reroutes the child's `%TEMP%`/`%TMP%` to the profile's writable `AC\Temp`. (2) It creates a **restricted token** (`CreateRestrictedToken(DISABLE_MAX_PRIVILEGE)` on the caller's own token — every privilege except `SeChangeNotifyPrivilege` removed, no administrator needed), (3) binds a **Job Object** (`ActiveProcessLimit` from `SHERRY_WIN_SANDBOX_MAX_PROCESSES`, default 50; `JobMemoryLimit` from `SHERRY_WIN_SANDBOX_MAX_MEMORY_MB`, default 4096; `KILL_ON_JOB_CLOSE`) to a SUSPENDED child before resuming it, and (4) hands inheritable stdout/stderr duplicates to the child (`STARTF_USESTDHANDLES` + `bInheritHandles`) so a sandboxed command's output reaches the tool. `cmd.exe /c <command>` is serialized with the command appended RAW (list2cmdline's backslash-escaped quotes break cmd's own parser). Every layer fails open independently (AppContainer profile/creation → restricted-token path; `CreateProcessAsUserW` → `CreateProcessW`; token failure → full privileges; job failure → token only) and reports its Win32 error code on stderr. `probe()` requires `OpenProcessToken` + `CreateRestrictedToken` + `CreateJobObject` to all succeed (AppContainer is optional — a host that forbids the profile still gets layers 1+3). `SHERRY_WIN_SANDBOX_APPCONTAINER=0` disables layer 2 (and restores Git Bash as the sandboxed shell); `SHERRY_WIN_SANDBOX_BLOCK_NETWORK=1` removes `internetClient` so outbound sockets fail at connect. The DACL grants and profile are persistent. `tests/agent/tools/pub_base/test_sandbox_win.py` covers the payload/config paths everywhere and, on Windows, real stdout/stderr/exit-code/cwd/env propagation, the process cap, the memory cap, kill-on-close, AppContainer write/read confinement, the network switch and the AppContainer-off fallback; `test_terminal_tool.py::TestSandboxShell` pins the shell selection (base `/bin/sh`, AppContainer `cmd.exe`, AppContainer-off Git Bash / COMSPEC).
- `python_repl` inherits the Windows backend unchanged (its interpreter argv is wrapped like any command, and the venv base tree is granted so its launcher re-exec works); PTC's `execute_code` does too (executor-only; `allow_network=True` maps to the AppContainer's `internetClient` capability).
- **High-risk operation guard** (`pub_base/high_risk_guard_store.py` + `pub_base/high_risk_policy.py` + `tools/high_risk_guard.py` + `middlewares/humanInTheLoop/strategies.py::HighRiskKeywordApprovalHandler`): two independent protections share one SQLite file (`src/data/high_risk_guard.db`, `SHERRY_HIGH_RISK_GUARD_PATH` overrides). (1) The **executed-operation ledger** only tracks tools with `metadata.high_risk=True` AND `idempotent != True` — PTC `execute_code` and every `mcp__*` tool (the MCP builder `setdefault`s high_risk/idempotent/side_effect_scope) — keyed by ROOT session (`StateKey.APPROVAL_SCOPE_PARENT`, stamped on every child) + tool + sorted-JSON `args_hash`; a repeat is refused before execution with the first `result_summary`, rows expire after `HIGH_RISK_GUARD["retention_hours"]` (24 h, lazy hourly sweep) and are purged with the session. (2) The **keyword registry** (`high_risk_keywords`: `policy` block/allow, `source`, `executed` + `result_summary`) is scanned as a **case-insensitive substring** over the call's JSON args by `ToolGuardrails._high_risk_gate` (after the loop precheck, before the handler) for terminal/python_repl/execute_code/MCP; built-ins cover credentials, financial IDs, destructive shell/SQL. A hit returns `[NEEDS_APPROVAL: keyword=…, tool=…]` (child) or is consumed by the main-agent HITL handler, which interrupts for approve/reject and records `KEYWORD_APPROVALS` (keyword + tool + args_hash, capped 50); after any successful hit the keyword is `mark_executed` and every later call containing it is refused until the panel/tool resets it. YOLO skips the card for reversible tools but PTC/MCP still ask; a full_access child skips the scan (the ledger still blocks); a confirm_all child refuses with `[BLOCKED: confirm_all mode]`. Every HITL interrupt now freezes the session heartbeat (`humanInTheLoop/interrupts.py::freeze_heartbeat` / `unfreeze_heartbeat`, set around `interrupt`, cleared on the resumed pass and at the end of `after_model`) so a slow approval is never a stall. **Bubbling**: the child's completion message (`announce/completion_message.py`) appends a `[SYSTEM: …]` guide when the result contains `[NEEDS_APPROVAL`; the parent asks via `question`, then `taskflow(action="resume", step_outcome="approved", step_id=…, approval_context={keyword, tool})` re-dispatches the step (`taskflow_resume._approve_and_redispatch`: new child via `spawn_replacement`, `step_spawn_kwargs` carries `approval_context` only when set, the step keeps it for schema retries); `sessions_spawn(approval_context=…)` covers a direct spawn. `SpawnRequest.approval_context` → `_stamp_approval_context` writes the approval into the NEW child's `KEYWORD_APPROVALS` only, so it is per-spawn. The child also inherits the parent's access-mode flags in `_bind_child_run_context` (`HITL_SESSION_YOLO` / `HITL_SESSION_CONFIRM_ALL`). API: `GET|POST|PUT|DELETE /sessions/:sid/high-risk-keywords*`, `POST .../reset`, `DELETE /sessions/:sid/high-risk-ops/:id`, `GET /high-risk-keywords/builtin`; the toolbar shield opens `HighRiskGuardPanel.vue`. Tool metadata: terminal/python_repl carry `scan_keywords=True` (not high-risk); `high_risk_guard` is idempotent and available to children. **Replay paths (2026-11-24):** the decision table is extracted to `pub_base/high_risk_gate.py::check_high_risk_call` and applied by THREE call sites — `ToolGuardrails`, `PtcRpcServer._dispatch` (PTC script-inner calls; `run_ptc(..., scope=…)` carries the root session because the prefill runs BEFORE `_build_child_agent` stamps `APPROVAL_SCOPE_PARENT`) and `ldw/guarded_face.py` (the leaf graph is a bare `create_agent`, so its tool face is wrapped with the same gate; the wrapper preserves name/description/args_schema/metadata, returns a refusal as result text, and the PTC prefill still receives the RAW list because its calls go through the RPC dispatch instead). An ordinary tool short-circuits on metadata and never opens the ledger; the new call sites fail open when the guard itself raises. A keyword hit inside a script becomes `ok: false` in its `calls_log`, so the prefill falls back to React and the normal approval flow runs. `high_risk_guard` actions from a CHILD may only tighten (add block, switch allow→block, delete an allow row); `add_keyword(allow)`/`set_policy(allow)`/deleting a block or built-in/`remove_op` are refused, and `reset_keyword` requires a matching `KEYWORD_APPROVALS` entry. The ledger row now has a lifecycle: `record_intent` writes `in_flight` BEFORE the handler (never clobbering `committed`), then `committed` or `failed`; `check_blocking` refuses `committed`, a same-boot `in_flight` ("still in progress") and a PREVIOUS-boot `in_flight` ("outcome unknown — the call may have taken effect"), while `failed` never blocks; a raising handler marks `failed` before re-raising; `list_ops` hides `failed` and returns `status`. The ops table gains `status/boot_id/pid` through a PRAGMA-guarded additive `ALTER` (old files keep their rows). `_step_evidence_hits_blocker` keeps a PTC step whose evidence params match a live blocker from being compiled. The missing-result placeholder uses `MISSING_HIGH_RISK_TOOL_RESULT` for terminal/python_repl/execute_code/`mcp__*` (heal seam, `should_scan_keywords_by_name`). Two switches: `HIGH_RISK_GUARD["enabled"]` (whole guard, now actually read) and `replay_path_gate_enabled` (only the three replay paths; false restores the pre-change behaviour). Tests: `test_high_risk_guard_store.py`, `test_high_risk_gate.py`, `test_high_risk_guard.py`, `test_high_risk_keyword_handler.py`, `test_high_risk_guard_tool.py`, `test_rpc_guard.py`, `test_guarded_face.py`, `test_skill_review_ptc_compile.py`, `test_state_port_high_risk_placeholder.py`, `test_ptc_prefill.py`, `test_approval_resume.py`, `test_child_access_inheritance.py`, `test_high_risk_guard_api.py`, `HighRiskGuardPanel.integration.test.ts`; docs in `wiki/high-risk-guard/` (+ `wiki/ptc/`, `wiki/ldw/`).
- the eviction PREVIEW marks a mid-line cut instead of letting it read as a line ending: the in-memory renderer appends `\u2026`, the file-on-disk reader detects the cut by peeking past `_PREVIEW_LINE_MAX_BYTES` (and, for the tail window, by checking whether the byte before the walk's stop is a newline), and either path appends one note naming the same fallback tools — a normal preview is byte-identical to before (the note is absent, never empty).
- `terminal`'s stdout is fd-direct-written: BOTH spawn sites (`_execute_sync` and `_arun`) hand the child a FILE for `stdout` (stderr merged into it via `STDOUT`, unchanged) opened as `.sherry-tmp-stdout-*.log` in the session directory, then wait on the process instead of draining a pipe. Under `TOOLS_TIMEOUTS["fd_write_threshold_bytes"]` (100 000 bytes) the file is read whole and unlinked; at or above it, it is renamed to `SESSIONS_DIR/<session_id>/evicted/terminal-<sha256(first 64 KiB)[:16]>.log` and only a head/tail preview comes back (`pub/func/message/eviction.py::build_file_preview` → `_read_head_tail`, byte-budgeted: 8 KiB per side and 2 KiB per line, so a newline-free 500 MB output is still a few KB — the total is `stat().st_size` BYTES, lines are never counted). A timed-out/cancelled/failed run discards its temp file — after `_discard_after_kill` retries once past a surviving handle, and `_kill_tmp_holders` kills the MSYS orphan that the `taskkill /T` tree walk missed (`open_files` scan bounded to the bash/sleep/sh family, so the sweep costs milliseconds); leftovers from a hard kill are swept by the shared `.sherry-tmp-` + `.swp`/`.log` contract in `atomic_write.py` (sweeping runs on the way into the next `_open_stdout_tmp`). A 0-byte result becomes `(no output)` before the tool returns — never an empty ToolMessage, which the pairing sanitizer would otherwise turn into a misleading missing placeholder — and the eviction preview starts with `[evicted to: <path>]` plus an explicit `read_file` hint.
- `terminal`'s timeout behavior is adopt-or-report (the ZCode-inspired rework): the default is `TOOLS_TIMEOUTS["terminal_timeout_seconds"]` = **120 s** (was 30 — `npm test` / `pytest` died mid-run) with `TERMINAL_DEFAULT_TIMEOUT_SECONDS` / `TERMINAL_MAX_TIMEOUT_SECONDS` env overrides read at import like every other `TOOLS_TIMEOUTS` value. On a timeout the bytes the command ALREADY wrote are READ (head 2 500 + marker + tail 2 500 chars, `_read_partial_stdout`) and reported with the timeout notice instead of being discarded; and on the ASYNC path a live command (anything but a bare `sleep`, `_should_auto_background`) is ADOPTED into the background registry (`_adopt_timed_out_background`: the child keeps running, its output keeps streaming into the SAME tmp file the child still holds an fd to, the task carries `retained_path` and the watcher moves the file into `evicted/` once the child exits — a mid-run rename would fail on Windows and diverge on POSIX) instead of being killed; a `sleep` or a refused adoption (no retained output file) takes the kill path. The sync path keeps kill+partial (a watcher needs the event loop). `tests/agent/tools/test_terminal_timeout_behavior.py` pins all of it.
- `terminal` also persists cwd + exported env ACROSS commands on the local path (`_wrap_persistent_shell`): the foreground spawn wraps the command in a POSIX-sh script that sources `SESSIONS_DIR/<session_id>/terminal-state/env`, `cd`s to the saved `cwd` file, runs the command, then persists `pwd` + `export -p` and exits with the command's own code — the eval harness's DockerBridge mechanism brought home, so `cd`/`export`/`source .venv/bin/activate` survive between calls. Applied on POSIX for both the sandboxed and the bare path, and on Windows only when Git Bash exists (the cmd.exe sandbox shell cannot run it); background tasks and session-less calls stay unwrapped, every state write is `2>/dev/null` (a broken state file degrades to the historical fresh-shell behavior, never to a failed command). `tests/agent/tools/test_terminal_persistent_cwd.py` pins it end to end through a real shell.
- both spawn sites build the child environment through `_child_env(session_id)`: the scrubbed environment PLUS `SHERRY_SESSION_ID` (the session the tool resolved for this call). A scripted skill reaches the session-scoped artifact store through it (the `text_to_image` script is the first consumer); the variable is not a secret, so `scrub_env` still owns every other filter, and a background command inherits the same env.
- the sandbox IS the write barrier for `terminal` / `python_repl` / `execute_code`
  (they never call `resolve_external_path`): `SandboxBackend.wrap(cmd, env,
writable_roots)` takes the caller's write surface, which each tool resolves from
  the SESSION's project directory (so a project bound outside the checkout is
  writable and the checkout itself is not); `terminal` / `python_repl` append the
  session's OWN `SESSIONS_DIR/<session_id>` tree (`with_own_session_root`, created
  on demand — it lets a session create/modify/delete its private files with `rm`
  even when the project is bound elsewhere, and adds exactly one session
  directory, never the shared root or another session); `TEMP_DIR` is appended
  centrally, and an empty list raises. The tracked `.env` ships
  `SANDBOX_POLICY=auto` (the same
  as the unset fallback: a host whose backend probe fails — a hardened macOS
  profile, a Windows account that cannot create a restricted token — degrades
  to unsandboxed instead of refusing every command; a server deployment that
  wants the hard guarantee sets `required` itself). On Linux the dispatch is a
  composite: bwrap when the binary works, else the kernel-level landlock
  backend (`pub_base/sandbox_landlock.py`, ctypes, no external binary, Linux
  5.13+) — an ALLOW-LIST ruleset (system read trees + the writable roots +
  `/dev/null`; `~/.ssh` and friends are denied by omission, stronger than
  bwrap's mask) applied through an `python -I -c` launcher that restricts
  itself then `execvp`s the real command; an init failure exits 126 (fail
  closed), frozen builds and non-x86_64/aarch64 machines report unsupported.
  Tests: `tests/agent/tools/pub_base/test_sandbox_landlock.py`) — boot logs
  the effective policy +
  backend, an unusable `required` logs an ERROR with fix commands,
  `SANDBOX_STRICT_BOOT=1` refuses to start, and `GET /sandbox/status` reports the
  same state. Every bare run is recorded: the evidence-ledger row carries
  `sandboxed: false` and the bypass approval card is marked `⚠ UNSANDBOXED`.
  On an `auto` policy with NO usable backend, a `sandbox=True` terminal /
  python_repl call is routed through the existing sandbox-bypass HITL card
  BEFORE the tool runs (`sandbox_degraded()`; the card says OS sandbox
  unavailable); confirm-all keeps its own card and appends the note; a headless
  turn auto-denies; YOLO keeps bypassing by design and `set_access_mode` logs a
  warning when full access is activated without a sandbox. `off` keeps its
  no-approval semantics and `required` still refuses in the tool layer. The
  child chain, background graphs and PTC carry no HITL middleware, so under
  `auto` without a backend they now REFUSE before the spawn
  (`_deny_unsandboxed_degrade`; PTC returns `status: sandbox_unavailable`); only
  an explicit `off` keeps the unsandboxed path.
  The `sandbox` switch is SERVER-owned since the 2026-11-09 audit (H2): it is
  NOT in the model-facing `SafeShellInput` / `PythonReplInput` schemas (a forged
  argument is dropped by validation), while internal `_run(sandbox=False)`
  callers keep the scope/policy guard and the HITL card. `python_repl` and PTC
  also refuse class-introspection escapes statically
  (`pub_base/safe_exec.py::validate_restricted_code`: no dunder attributes,
  no `__builtins__`, and a literal `str.format`/`format_map` field that reaches a
  dunder is refused too — a non-literal template can only ever yield a string), and their restricted builtins omit
  `getattr`/`type`/`dir`/`vars` (H4).
  `PathGuard` additionally screens the command-string arguments (`commands` /
  `query`) against the hard-deny floor AND the sherry-self policy — read-looking
  tokens against the read allow-list, extracted write targets (`>` / `>>` /
  `tee` / `truncate` / `shred` / `sed -i`) against the write allow-list, so
  `cat .models` and `echo x > agent/core.py` are refused. Relative targets
  resolve against the effective project root (an unbound session defaults to
  `resolve_default_project_dir()`, i.e. `SHERRY_PROJECT_DIR`) and the command is
  split on `&&` / `||` / `;` / newline with literal `cd` targets updating the
  root per segment — `cd other_repo && >> app/core.py` passes while
  `cd <ROOT_DIR> && > app/core.py` is still refused. base64, shell variables and
  runtime-built paths escape that static scan, which is why the file tools'
  gate and the OS sandbox remain the real ones. The read-surface whitelist
  (`SANDBOX_READ_ALLOWLIST`, system trees + `SANDBOX_READ_EXTRA`, else the whole
  fs is readable) is OFF until `scripts/sandbox_smoke.py` passes on a host whose
  sandbox actually runs — the bwrap/seatbelt constructions have never been
  verified on one, while the Windows backend is (its end-to-end tests run on
  Windows).
- **Sandbox hardening (2026-12-14):** `SandboxBackend.wrap(..., read_only_subpaths=..., network_policy=...)` is additive (legacy `allow_network` preserved; `wrap_backend` filters kwargs for older backend stubs). `protected_subpaths_for(root)` always protects `.git/hooks`, `.git/config`, `.sherry` inside each writable root and appends validated relative `SANDBOX_PROTECTED_SUBPATHS` entries (absolute/`..`/escaping raise `ValueError`); bwrap re-mounts them with a later `--ro-bind`, Seatbelt adds `(deny file-write* (subpath ...))` after the writable allows, Landlock/Windows log one warning and set `supports_read_only_subpaths = False`. `SANDBOX_NETWORK=inherit|deny|allow|ask` (strict, default `inherit`; `ask` denies by default and a `network_access=true` request needs a one-shot main-session approval) maps to: bwrap `--share-net` on allow / private namespace on deny, Seatbelt `(deny network*)` on deny, Windows `block_network` forced on deny / suppressed on allow, Landlock warning only; `inherit` keeps each backend's current behavior; PTC keeps `allow_network=True` for its loopback RPC bridge. A sandboxed failed network command under `deny` appends `network disabled by SANDBOX_NETWORK=deny` to the tool error. **Per-call grants (2026-12-14):** `network_access` and `extra_writable_roots` are model-visible request fields on terminal/python_repl schemas; `NetworkAccessApprovalHandler` / `ExtraWritableRootsApprovalHandler` (before `TerminalApprovalHandler`) issue one-shot HITL cards and record `args_approval_digest` tokens consumed by `resolve_sandbox_grants`; `SANDBOX_NETWORK=ask` denies by default, approved network passes `ALLOW` for that call only; extra roots (max 3, existing absolute dirs) are validated against `/`, home, credential trees, `.git` and protected paths, rejected for subagents/`SANDBOX_POLICY=off`, merged into that call's writable roots and protected-subpath screened; `PathGuard._screen_command_paths` statically refuses command write targets under `.git/hooks`, `.git/config`, `.sherry` as the no-sandbox fallback.
- **Cross-agent coordination is advisory and opt-in** (`COORDINATION`, env
  `SHERRY_COORDINATION_CLAIMS` / `SHERRY_COORDINATION_FINDINGS`, both OFF):
  `claim_scope` records a per-path intent for this session and `write_file` /
  `patch_file` attach ONE `claim_notice` line when a peer holds a claim on the
  written path — the write always succeeds (no refusal path: claim → license →
  CAS would stack three decisions into one). The notice is deduped per
  (session, path) in a 10-minute window because the agent layer cannot see a
  turn id, and claims expire after `claim_ttl_seconds` (1800). The findings
  board adds `share_finding` (FAIL / FACT / PATCH) and the read-only
  `peers_findings` query (every whitespace term must match text or file paths,
  optional kind, capped); a merge publishes a PATCH entry on its own when the
  board is on. Storage is ONE file, `<project>/.sherry/coordination.db`
  (`claims` + `findings`, busy_timeout, WAL, current schema only), lazily
  created and NEVER created by a read — a project without `.sherry/` answers
  empty. Board content never enters the system prompt (it changes on every
  write, so it would break the prefix cache); it moves only through tool calls.
  A functional role's `tools:` list is an allow-list, so the specialized
  definitions name the tools — a child would otherwise never see them however
  the main agent is configured (pinned by `tests/agent/tools/test_coordination.py`).
  The executor, the only writer, names all three (it is the only role that
  claims a path); `explore` names only the sharing/reading pair (plus the
  runtime gate refuses executor-only tools), so the read-only mode never
  expresses write intent. Both
  switches off ⇒ `build_main_tools()`, the child tool face and
  `GET /agent/catalog` are byte-identical to a build without the feature.
- **Cross-card board comments are separate from project coordination**
  (`agent/tools/board/`, `wiki/multi-agent-board/README.md`): `board_comment`
  appends a card-scoped event in `registry.db` and `board_show` reads a card
  in the same board; the persistent board queue shares `registry.db` with
  `subagent_runs` / `task_flows` / `todos` / `evidence_events`, but neither
  board comments nor attachments sync with `<project>/.sherry/coordination.db`.
  Project-level findings use `share_finding` / `peers_findings` as the single
  findings channel; board comments are card-scoped handoff only and a root card
  is not a separate findings board. Private per-session scratchpads stay in
  `plan_notes` (`notes` / `notes_inspect`), indexed by the session, with fork
  copy and compression thread-hint restore.
  The dispatcher only reuses the existing `spawn_subagent_direct` path and
  `LaneManager` / load gate; board context is injected into the worker task
  prompt (never the system prompt) with water-filled caps.
- **Agent-facing CodeIntel/LSP/ast-grep/semantic tools are disabled**
  (2026-12-27): child assembly injects only the role-policy tools plus PTC and
  private notes; `search_files` (ripgrep) + `read_file` is the default retrieval
  surface. The system-prompt CodeIntel section, ExecutionAdvisor code-intel hint,
  TerminalGate rg nudge, eval prebuild (`prebuild_code_intel_index`), write-time
  `lsp_sync` calls and the `lsp_diagnostics` reminder source were removed.
  `CodeIndexer` / query / LSP / ast-grep / semantic modules remain as library
  code for `code_wiki` / graph consumers and tests.
- **The SUBAGENT lane sits behind a load gate**
  (`agent/tools/pub_base/load_gate.py`, `LANE_SYSTEM["load_gate_*"]`). The lane
  is COUNTING backpressure ("are all 8 slots busy"); the gate is the
  environment half ("can the machine carry one more"). It runs BEFORE
  `lane_slot(SUBAGENT)` in `_execute_subagent_with_lane`, so a deferred dispatch
  holds no slot: at ≥90% CPU/RAM it only logs (the cap throttles there), at
  ≥95% it defers — the run stays PENDING, ONE `load_warning` frame goes to the
  session (module-level per-run throttle), and it re-checks after
  `load_gate_retry_s`. The deferral is BOUNDED: past `load_gate_max_defer_s`
  (600 s) the run is terminalized via `complete_run(TIMEOUT, error="load_timeout:
  …")` rather than abandoned, because an abandoned PENDING run is an orphan the
  sweeper would re-dispatch → defer again (a loop); a kill during the wait is
  seen through `kill_reconciliation` (a killed PENDING run is NOT TERMINAL) and
  ends it at once. Sampling (three CPU intervals ≈4.5 s) runs in
  `asyncio.to_thread` at most once per `load_gate_snapshot_ttl_s` (5 s) for the
  whole process — concurrent waiters share one verdict — and FAILS OPEN on a
  psutil error (a broken monitor must not stall dispatch) while honouring a real
  stop. Shipped `load_gate_enabled: False` (byte-for-byte the old behavior);
  enabling it requires the packaging smoke step that proves psutil reached the
  frozen tree (`HIDDEN_IMPORTS` in `packaging/build_backend.py`), because the
  import is lazy and invisible to the freezer.
- **Sherry's own files are gated by two allow-lists**
  (`agent/tools/pub_base/self_path_policy.py`). Nothing configured means the
  session root IS the checkout, so the in-root test used to call the whole
  source tree — and the credentials beside it — safe; a WHITELIST replaces that
  assumption. WRITE allows only `<project>/.sherry/`, the CURRENT session's
  ENTIRE private `SESSIONS_DIR/<session_id>/` tree (`plans`/`attachments`/
  `uploads`/`evicted`/scratch files), `TEMP_DIR`, `STATIC_DIR`,
  `SRC_DIR/{images,audio,video}` and `SRC_DIR/rag/uploads`. READ is broader by
  design — the whole source tree is readable (reading breaks nothing, leaks
  nothing) — and denies `.env` `.models` `.network` `sherry.jsonc` and their
  `.example`s, `src/data/**`, `src/checkpoints/**`, the workspace persona files
  and `workspace/{memory,knowledge}/**`, model-weight suffixes, `mcp_servers/**`,
  the writable skills tree, `CODE_INTEL_DIR`, `LOG_DIR`, the shared trajectory
  ledger and every session directory except the CURRENT session's ENTIRE
  private tree. Enforced in `resolve_tool_path` (including its IN-ROOT success
  branch, and `search_files`' own resolve) and in `resolve_external_path`; the
  latter also has an explicit own-session bypass, so a session (main OR child)
  reads/writes its own directory without HITL even when that directory sits
  outside the project root. A path in a DIFFERENT session project directory is
  the user's workspace and never reaches it. The main agent gets one-shot HITL
  (`sherry_self_access`, approve/reject only — no YOLO, no session allowlist)
  for sherry's OTHER files, a SUBAGENT is refused there with no card, and
  outside an agent run (no runnable context to ask) the access fails CLOSED.
  Internal writers are untouched: `memory`, `skill_manage`, `exit_plan_mode`,
  the ledger, shadow-git, the checkpointer, trajectory and the knowledge index
  build paths from `config.path` constants and never call those resolvers.
- An opt-in `sessions_spawn(isolation=True)` gives a child its own GIT WORKTREE of the project (`agent/tools/subagent/isolation/`), cut from a dirty baseline (`git stash create`, so uncommitted edits are visible; untracked files are copied in, ignored paths materialized as links/copies per `SUBAGENT_ISOLATION`, and a non-repository project is auto-initialized with a deny-listed baseline commit) whose changed files merge back at announce time under a per-root `flock` with the same revision CAS — conflicts are reported by path and left untouched, symlinks/ignored caches never merge, and every merged code file is symbol-diffed before it is written so the completion reply carries an **Interface changes** section (renamed/added/removed functions, methods, classes — `agent/tools/code_intel/symbol_diff.py`, gated by `SUBAGENT_ISOLATION["interface_diff_enabled"]`, fail-open and capped; the diff ALSO reports `changed:` entries for a surviving name whose parameter/return shape moved, and surfaces module-level `variable` symbols — both are opt-in to this diff, so the code index still lists only functions/methods/classes), the section then names `affected importers` from a READ-ONLY reverse lookup over the code index's `import_edges` (`code_intel/indexer.py::importers_of_names`; a missing index answers empty and the merge NEVER builds one) and those files are marked stale in the parent's evidence ledger alongside the merged paths (a pure import user has no write to match otherwise), with an optional `EVIDENCE_REGRESSION_GATE["merge_reverify_enabled"]` (default OFF, `merge_reverify_max_commands` 5) replaying the parent's passed commands that cover them; it is ONE LEVEL: the runtime `sessions_spawn` tool carries `isolation`, and a spawn whose cwd already sits inside an isolated worktree reuses that tree (`isolation=True` is ignored there, info-logged, never refused — a child of the isolated ORCHESTRATOR works in the same tree, and its changes ride that one merge back; the check is a path test against `isolated_workspaces_dir()`, not a git probe); the docs page is `wiki/file-safety/README.md`. A workspace no live run owns is cleaned by the stale-workspace sweep (`agent/tools/subagent/isolation/sweep.py`, every sweeper cycle and once at boot; conflict keeps expire after `SUBAGENT_ISOLATION` `stale_workspace_ttl_days`).
- a revert never touches the conversation: it appends one `<revert>user had revert editing …</revert>` AIMessage per revert (an `aupdate_state` write the persistence layer mirrors into the store), and the agent reads what was undone on its next turn.
- the todo-continuation middleware is named `PlanContinuationEnforcer` (it supervises the plan = todos + TaskFlow flows), and `message.metadata["origin"]` stays `"todo_continuation"` (historical rows keep resolving). Preset payloads no longer switch a middleware off, so the old `agent_switch._RENAMED_MIDDLEWARES` alias map is gone with the switch itself. Its turn-end hook also counts turns without a `todo` (`stagnation_tracker.record_turn` / `record_todo`, threshold `TODOLIST_INFRA["todo_write_nudge_turns"]` = 10) and APPENDS a `[REMINDER: TODO TRACKING]` nudge to the continuation directive once it is crossed — the one shape the snapshot-based stagnation check cannot see (an agent advancing TaskFlow clears the streak while the todo list rots). Recovery mode carries its own todo guidance, so the nudge stays out of that branch. The same blind spot (a plan edited just enough to keep the snapshot moving) is bounded by the continuation budget: `TODOLIST_INFRA["max_continuation_turns"]` (15) confirmed deliveries → one stop directive + a session latch that only a turn the gate did NOT inject clears. A completed plan (no incomplete todo, no open flow) earns ONE `[SYSTEM DIRECTIVE: FINAL VERIFICATION CHECK]` auto-turn before the gate treats it as done: the paranoid prompt asks the agent to re-read the diff, actually run the tests/typecheck/lint and launch user-facing changes. It is a PROMPT, not a gate (no evidence query, no HITL, no schema); a process-local fingerprint throttles it to once per completed plan, a changed plan re-arms it, a refused delivery is retried, and a TaskFlow session skips it (its finish gates own verification). A MISSING auto-turn trigger (headless / the eval harness) is not a refusal: the reminder can never be delivered there, so the gate falls through to the skill-review fork rather than stranding a finished plan behind an undeliverable prompt.
- the plan's acceptance is a SYSTEM verify todo (`metadata.kind="verify"`): `_normalize_verify` (service, MAIN-agent only) keeps exactly one as the tail of every non-empty plan (no minimum work-item count), appends it through the store's system-only metadata channel (the model-facing todo schema has no `metadata` field, so it cannot forge one), strips a copied template on `replace`, and removes it when the plan shrinks. Verification is performed by the CALLER — no reviewer subagent is spawned. `_assert_transition_allowed` refuses to complete it until every work todo is terminal, Phase 1 fact reconciliation passes (`verify_gate.compute_verify_checks`: executor handoffs reconciled against the evidence ledger) and the approved plan has not drifted (`intent_anchor.plan_drifted`); a direct cancel is limited to a fully cancelled plan. On a verify-only turn `PlanContinuationEnforcer` injects a self-verification directive that names `intent_match` / `intent_deviations` (no spawn, no report read, no re-spawn budget). TaskFlow step children still get a bounded settle wait (`TODOLIST_INFRA["verify_settle_wait_s"]`, 30 s) before the verify may close. When `dirty_paths(session_workspace_root(session_id))` reports changed paths, Phase 2 calls `verify_gate.maybe_force_verification`: a bounded `fork_agent(mode="light")` on Gate C's read-only tool face with `TODOLIST_INFRA["verify_fork_max_turns"]` (30) turns. Errors and ambiguous verdicts fail open; an explicit `VERIFY_FAIL` reopens only the named `failed_todos` and keeps verify pending. Failure evidence rides in the model-writable `notes` column; a cancelled verify blocks skill extraction (`_detect_todo_all_complete`).
- todo identity is `todo_id`, not `position`: each row gets a per-session monotonic id, the system reminder renders it as `#N`, and `todo` actions `patch` / `add(after_todo_id=…)` / `remove` / `reattach` / `list_orphans` address it. `replace` is still the default full-list rewrite and reissues every id (it reads `MAX(todo_id)` before DELETE, so an old id can never silently point at a new row); local actions preserve `flow_id` / `step_id` / `plan_ref`. A missing id raises `TodoIdNotFoundError` and the tool answers with the current valid list. The store creates the current schema (`todo_id INTEGER NOT NULL`, unique `(session_id, todo_id)` index); `position` is display order only and insertion shifts it via `TODOLIST_INFRA["position_shift_offset"]`. The two verify columns (`metadata`, `notes`) are converged onto an older file once per process by a guarded additive ALTER, so existing rows survive; no other old-table backfill exists.
- Todo↔TaskFlow reference integrity is enforced at four points: (1) a full `todo` replacement that drops a flow's GC-root todo runs `compensate_orphaned_flows` immediately (`TODOLIST_INFRA["orphan_flow_on_drop"]`: `cancel` default, `refuse` rejects the rewrite, `sweep_only` leaves it to the sweep), kills the flow's live detached children (fail-open) and the tool result carries a `[REFERENCE INTEGRITY]` warning; (2) one session-scoped sweep follows the replacement with the CONFIGURED grace window (a just-completed root on its way to `taskflow(action="finish")` is not collected; the targeted compensation already handled the dropped flows); (3) `taskflow(action="create")` / `taskflow(action="plan")` answer a similar active same-session flow with a reuse-or-`ack_dup=True` warning (normalized substring or Jaccard > 0.7; `resumed_from` skips it; a terminal flow never counts); (4) a terminal flow notifies its root at once — `completed` on finish, `cancelled` on fail/cancel — while the sweeper's delayed cancel remains the backstop. All four are fail-open; both notification helpers update only non-terminal rows (idempotent).
- the `<system-reminder>` layer's contract lives in `pub/func/message/system_reminder.py` (`provenance="reminder_catalog"` + `internal=True` + the source id as `origin`), mirroring the workspace-notice leaf so the scanners that walk human messages can skip both: `split_into_turns` (a reminder is not a turn boundary), HITL's headless-turn check and the summarizer's serializer (`[System notice]` / `system`, never `[User]`). Wrapping escapes nested tags — todo text is user-influenced. Each source also declares `compress_exclude` (default True; `continuity_context` opts out with False): the injector stamps it into the message metadata and `_filter_summary_messages` drops those reminders before the summary prompt, so a stale live-view snapshot never reaches the summarizer. `is_user_message` (`pub/func/message/classify.py`, a positive fail-closed `metadata.origin == "user"` test) is the one user-content check used by the summarizer's serializer, static fallback and latest-eviction-pointer paths.
- user-configurable lifecycle hooks (`agent/middlewares/user_hooks/`, registered
  after `ToolResourceLockMiddleware`, which itself sits right after
  `ToolGuardrails` — a guardrail-BLOCKED call never reaches a hook):
  the `sherry.jsonc` `hooks` section names commands per event and the middleware
  dispatches them as SUBPROCESSES with the turn's identity. Step 1 only —
  `PostToolUse` / `PostToolUseFailure` (result/error previews bounded by
  `USER_HOOKS["*_preview_chars"]`, `durationMs` measured right here) and `Stop`
  (`responsePreview` + `toolCallCount`); `PreToolUse`, `UserPromptSubmit`,
  `SessionStart` and the `updatedInput` rewrite are NOT dispatched (the config
  parser still validates them, and the constructor logs a warning naming each
  ignored event once) because blocking/rewriting hooks need a trust gate this
  build does not have. The dispatcher NEVER blocks a turn: `shlex.split` and no
  shell, a scrubbed env (`scrub_env` + `SHERRY_SESSION_ID`/`SHERRY_HOOK_EVENT`),
  a per-hook timeout that kills the process, stdout capped at
  `USER_HOOKS["max_output_bytes"]` and parsed as OPTIONAL outcome JSON (non-JSON
  = success, and `decision`/`updatedInput` are parsed but ignored), stderr
  logged (capped) and never shown to the model, and every failure is a log line
  — the tool result rides through untouched. `hooks.enabled` defaults OFF
  (`USER_HOOKS["enabled"]`): the config file is git-tracked, so executing its
  commands must be a deliberate act. Listed in `MIDDLEWARE_ORDER`, and the config is read once at construction
  (change = restart).
- resume carries the child's OWN result: omitting `result` injects the run's
  stored `completion.result_text` (the parent only ever sees the ~4k delivery
  carrier, so retyping a long report loses it — a DeepSWE run lost a 24k report
  to a 452-char summary). A materially shorter caller-supplied result is
  refused while the child is recorded successful/partial (`failure`/`blocked`
  keeps the caller's note), and a child whose run is not TERMINAL cannot be
  resumed at all — wait for it. The deliberate-summary escape is an INTERNAL
  function parameter (`force_result`), never in the tool schema.
- the TaskFlow loop closes itself and starts every ready sibling: a child spawned
  by a flow resumes it automatically
  (`agent/tools/subagent/announce/delivery.py::_try_auto_resume_taskflow`
  finds the owning flow by scanning active flows' steps for the child key), and
  `taskflow(action="resume")` then dispatches the full ready set —
  `newly_ready ∪ all_ready` (`auto_dispatch=True` default; pass
  `auto_dispatch=False` to keep the "unlock only" shape). `taskflow(action="plan")`
  also starts its initial ready set through the same batch path;
  `taskflow(action="replan")` and `taskflow(action="update_steps")`
  auto-dispatch their new ready steps the same way (`auto_dispatch=True`; pass
  `auto_dispatch=False` to leave them ready for an explicit dispatch), leaving
  only dependency-blocked steps parked. Steps may opt out per-step with
  `auto: false` (default `true`); such steps stay `READY` until an explicit
  `taskflow(action="dispatch", step_ids=[...])` and are announced event-driven
  by `wait_all` and the completion-drain `Manual dispatch checkpoint` hint.
  The TaskFlow board reminder highlights only work that needs the model: a step
  carrying a persisted `last_spawn_error` is listed as
  `dispatch failed: s1(...) — retry via taskflow(action='dispatch', step_ids=['s1'])`,
  ordinary ready work is shown as a neutral `ready: N` count (no dispatch
  prompt), and blocked steps are counted + listed with their `block_reason`
  (plus `waiting on upstream: <dep>` when the DAG is the cause; `next:` carries
  the status). Its cooldown shortens to `taskflow_reminder_cooldown_when_ready`
  (1) only while a failed spawn or a DECISION-blocked step (a recorded
  `block_reason`; dependency-blocked is normal mid-run state) is outstanding.
  The AI still supervises the exceptions — judge BLOCK, failures,
  planning and the final finish — instead of driving every step. A blocked step
  reaches every channel as `blocked`: `_try_auto_resume_taskflow` reads the
  post-resume step state, remembers a CompletionJudge `failed` / caller-declared blocked
  verdict, and the completion notice, third-path marker
  (`[subagent:{name} blocked]`) and sub→sub internal injection all use it (a
  BUDGET_EXHAUSTED goal loop maps there directly). The plan-continuation gate
  sends `[SYSTEM DIRECTIVE: TASKFLOW BLOCKED]` instead of the normal
  continuation when every remaining step is blocked and no todo is actionable,
  naming replan / cancel / resume as the decisions. `taskflow(action="replan")`
  regenerates a flow's REMAINING steps from the goal, the done results and the
  failure reason (transitively invalidated steps go back to `blocked`; bounded by
  `REPLAN_MAX` replans per flow), and `taskflow(action="finish")`
  gained **``evidence_reconciliation Phase 2``** (`_goal_satisfaction_gate`): with a flow description present, a bounded
  read-only light fork (`agent/fork.py::fork_agent`) checks whether the collected
  results actually satisfy the goal with the taskflow model + a read-only tool
  face, inheriting the caller's system prompt with a fixed verification appendix
  (dedicated fallback when unresolvable). It accepts JSON
  `{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` or the legacy
  `GOAL_MET:` / `GOAL_NOT_MET:` line; a fork error or no explicit verdict is
  fail-open, and a rejection names `taskflow(action="replan")`.
- TaskFlow dispatch is **serialized per flow** and planning is idempotent:
  `_dispatch.flow_dispatch_lock(flow_id)` (process-local, keyed by loop + flow)
  wraps the manual `taskflow(action="dispatch")` read → validate → spawn → persist body,
  the plan's initial-ready wave and the resume/replan/update_steps auto-dispatch
  waves, which re-check
  each step is still `ready` after acquiring it — two dispatchers cannot spawn the
  same step twice. A multi-process deployment would need a DB lease. `taskflow(action="plan")` generates
  `plan-<sha256(session_id + goal)[:10]>` (stable across processes, session
  scoped because `flow_id` is a global PK); repeating a goal/session returns
  the existing non-terminal flow as an idempotent success, and a duplicate
  non-terminal `taskflow(action="create")` does the same (terminal flows still error).
  A new signature-based tool-loop middleware was **not** added: 204 historical
  tool calls showed zero consecutive same-name + same-args successful mutating
  runs; `ToolGuardrails` remains the detector. That detector now ALSO carries a
  status-blind signature streak (3 identical tool+args calls; terminal declares 5
  in its own metadata) that WARNs up to 3 times per turn and then BLOCKs that
  exact signature for the rest of the turn — other argument variants and tools
  stay available, and the block deliberately bypasses recovery mode. A second
  status-blind detector closes the loop the signature streak cannot see: a
  NON-idempotent tool returning a byte-identical result across consecutive
  calls whose arguments DIFFER (the Sympy `probe1.py`…`probe19.py` loop) warns
  once per tool at `result_repetition_warn_after` (3) and blocks the whole tool
  at `result_repetition_block_after` (6), also bypassing recovery mode. A
  successful call whose tool metadata declares `clears_guardrail_blocks`
  (`patch_file`) clears every accumulated block/signature/result streak plus
  the failure/no-progress counters and call records: the
  old probes answered the pre-edit file, so verification must be possible
  again. A scratch `write_file` (a new probe file) does NOT carry the flag.
  ToolGuardrails' failure path also sees network-command errors:
  terminal `curl`/`wget`/`git fetch` non-zero exits and `web(fetch)` HTTP 4xx/5xx
  raise `ToolException` (`status="error"`), while local test/compile failures
  keep returning their output with `status="success"`.
- TaskFlow orphan collection is an **unreferenced-flow GC plus liveness** (v3),
  replacing the per-scenario fixes: every
  `taskflow(action="create")`/`taskflow(action="plan")` binds a
  flow-level `pending` todo (the GC root; `step_id` empty, so it stays active
  until the whole flow is terminal) — a missing `todo_content` falls back to the
  description/flow id rather than creating an unrooted flow. The sweeper marks
  active-todo `flow_id`s as the reachable set and fails non-terminal,
  non-superseded flows with no root and an `updated_at` older than
  `TASKFLOW_INFRA["unreferenced_flow_grace_seconds"]` (300 s — the grace covers
  the create/bind race between the two SQLite files) as `orphan_unreferenced`.
  Liveness then handles stuck-but-referenced flows: a child-session flow with
  no live run is collected after the short grace, a main-session flow is
  collected after `stale_action_hours` (12 h) of inactivity
  (`session_dead` when no socket/turn/run exists, `stale_swept` when the
  session is live), a live child vetoes, and active todos referencing a
  failed/cancelled flow are cancelled. Both passes run at boot (before the
  first 60 s tick) and every tick; `task_flows` carries `updated_at`
  (bumped by every mutation) and `terminal_reason` columns. A superseded
  predecessor becomes `cancelled`/`superseded`; `taskflow(action="finish")` has three
  independent budgets (nudge / consecutive failures / protocol violations)
  that auto-fail and record detached children; terminal rows are pruned to
  `max_total_flows_per_session` (200) on a debounced post-mutation pass.
- a dispatch wave spawns CONCURRENTLY, bounded by
  `TASKFLOW_INFRA["max_parallel_dispatch"]` (4, matching a 3-4 branch
  fan-out; 1 restores the historical sequential behaviour) through `asyncio.gather` + a semaphore — the three
  dispatch loops (`taskflow(action="dispatch")`'s batch, `taskflow(action="resume")`'s
  auto-dispatch wave and `taskflow(action="wait_all")`'s retry pass) all do. The SUBAGENT
  lane is the global backpressure; this cap only decides how many spawn calls
  are in flight at once. A partial wave failure persists every successful child
  (via `update_flow_with_conflict_retry`, so a concurrent writer cannot drop a
  spawned key) and names the failed step ids (`auto_dispatch_failed=…` on the
  resume answer). Each failed step also gets a persisted `last_spawn_error` /
  `last_spawn_failed_at` marker — in the same write when anything spawned, in a
  marker-only CAS write when the whole wave failed — and a successful dispatch
  clears both; the board reads that marker to tell "retry me" from "the next
  wave starts me". `taskflow(action="resume")`'s normal path also writes through that
  CAS-retry: the `build_state` callback re-applies the ALREADY-DECIDED verdict +
  result onto the freshly-read state and re-derives the unlock set from what was
  actually persisted — two children completing at once both land, and the same
  step is spawned exactly once. A superseded flow releases its per-session slot.
- two nullable `task_flows` columns record flow lineage (`resumed_from` /
  `superseded_by`): `taskflow(action="create", resumed_from=…)` —
  the CREATE path, since `taskflow(action="replan")` rewrites in place and never forks —
  writes the successor's forward pointer and stamps the predecessor's
  back-pointer with a plain session-scoped UPDATE that deliberately does NOT bump
  `expected_revision` (lineage is metadata). `get_active_flows_sync` excludes a
  superseded flow even while it is still `running`; `get_all_flows_sync(all)`
  and `taskflow_inspect(action="summary")` still show it.
- `_try_auto_resume_taskflow` only reports success when the resume answer is not
  an `Error:` (the resume genuinely failed → an error log, not an info log; the
  child's completion is still recorded, so nothing is lost).
- tool duration is measured ONCE, at tool-return time, by `message_persistence`'s `wrap_tool_call`/`awrap_tool_call`
  (`time.monotonic()` difference, rounded, clamped at 0 — never a wall-clock subtraction: an NTP step back would make it
  negative, which is the defect ZCode ships unguarded), stamped into `ToolMessage.additional_kwargs["tool_duration_ms"]`
  and persisted to `messages.tool_duration_ms` (a row without the stamp reads NULL). The stream's
  `tool_result.duration_ms` is the same measurement for the live card (`stream_dispatch`'s `_tool_started_at`, per
  session + tool id, consumed once). Approval waits and queue time are OUTSIDE the window by construction — the clock
  starts when the tool actually executes. The client shows a live ticker while running and the measured value when
  settled (`formatToolDuration`: <1s → `850ms`, <10s → `1.2s`, else whole seconds), and nothing when unknown.
- the code-intelligence library (retained for `code_wiki`/graph consumers; agent-facing tools are no longer injected) follows the SESSION's project directory
  (`agent/tools/code_intel/roots.py::index_db_for_root` → `<root>/.sherry/codeintel/index.db`),
  so alternating between projects no longer rebuilds one shared index (the stored
  paths are project-relative); `code_intel_index_db_path` pins one and
  `SHERRY_CODE_INTEL_DB` overrides the path, with the shared `CODE_INTEL_DIR`
  as the no-root fallback. The index root itself is resolved PER CALL
  (env override > session project dir > process default), like ast-grep and LSP
- the code-intel index is refreshed from the project's shadow-git snapshot
  (`agent/tools/pub_base/shadow_git.py::diff_between_commits_with_status`,
  READ-ONLY — it never creates the store) instead of a full walk:
  `index_meta_summary` stores the last indexed shadow HEAD; a matching HEAD
  short-circuits, a changed HEAD re-parses only the A/M/D/R/C paths and
  resolves only the affected edges, and a 20-file `index_meta` stat sample
  falls back to the full walk for an external-editor change (shadow-git only
  sees agent writes). Every uncertain case — no store, first index, a capped
  or empty diff, a git failure, a stat failure, a truncated walk — uses the
  original walk; `force=True` bypasses the fast path. `CodeQuery` keeps a
  bounded (256) result cache keyed by `(shadow HEAD, indexer generation)`
  (the generation moves on an external edit even when HEAD does not), and
  `IndexResult.total_*` counts are lazy.
- the code-intel semantic layer (library-only; `semantic_code_search` is not injected into agents) is OPTIONAL and CODE-EMBEDDER-ONLY: BGE remains
  the text embedder (`context_engine` / multimodal RAG) and is never used here.
  `CODE_INTEL_SEMANTIC["enabled"]` gates registration; without a valid profile
  (`jina-embeddings-v2-base-code`, ONNX, 768d, Apache-2.0, under
  `models/embed_model/code/`) the tool is absent and no model/index is touched.
  The Jina backend is lazy (`onnxruntime` + `RobertaTokenizerFast`, mean pooling);
  switching profiles purges the old `code_embeddings` rows, including legacy
  `bge-m3` rows, so no BGE vector can be scored. It is OFF by default: merely
  having the files is not enough — the Model Config panel downloads the model and
  writes the opt-in marker (`GET /code-embedder/status`, `POST /code-embedder/download`,
  `DELETE /code-embedder` disables; the download runs in a background thread).
- truncation is budgeted in TOKENS, CJK-aware (`pub/func/message/token_truncation.py`):
  tool outputs, tool args, the summary body, the aggressive pass and every
  SummaryDoc list item go through `truncate_by_tokens` (`evicted_refs` is exempt —
  a clipped path is useless), so the same budget costs the same in every language
  (the old character caps ÷ 4 keep English byte-identical)
- two boot sweeps reconcile crash leftovers, both conservative and both run from
  the server assembly (`server/trigger/channels/core.py::_schedule_sweeper`, next
  to the sweeper start): `agent/tools/subagent/isolation/sweep.py` removes
  isolated workspaces no REGISTRY run owns (orphaned / expired-conflict past
  `SUBAGENT_ISOLATION["stale_workspace_ttl_days"]` / corrupted) plus a
  `git worktree prune` on their parents, and
  `server/service/session/dir_sweep.py` removes `SESSIONS_DIR/<id>/` folders NO
  store references (messages / todos / taskflows / checkpoints all probed,
  fail-open per store; symlinks and folders younger than
  `SESSION_DIRS["min_dir_age_seconds"]` are skipped)
- `.gitignore` line `*.db` ignores all SQLite files — DB files are never committed
- Python type checking is three layers, all blocking: the pre-push hook
  (pre-commit framework, `basedpyright-incremental.sh`) checks pushed files plus
  their import closure; the ci.yml `typecheck` job checks the full product trees
  on every PR; the weekly `type-debt.yml` ratchet enforces a whole-tree baseline
  in `scripts/checks/type_debt_baseline.json` so debt may only decrease. The
  frontend equivalent (`vue-tsc` + `knip`) is blocking per-PR in ci.yml.
- Local pre-push also runs `scripts/hooks/pre-push-static.sh`, one aggregated
  (~24s) mirror of six lightweight CI gates — version consistency,
  verify/CI parity, repo boundaries and the three docs gates (parity, links,
  language). It is early feedback only; ci.yml's `version`/`hygiene`/`docs-gate`
  jobs remain the authoritative merge gate. Keep the script's list in sync with
  those jobs and `scripts/check_verify_parity.py`.

## Onboarding — public interface

`config/__init__.py` is the path/entry-point facade: `APP_HOME`, `SRC_DIR`,
`SESSIONS_DIR`, `AUTO_SKILLS_DIR`, `API_HOST`, plus `resolve_app_path()` /
`is_allowed_skill_path()`. `config/features/__init__.py` is the single registry
of all feature `TypedDict`s and their default instances (agent_side +
infra_side); consumers bind aliases to those fields. `runtime/__init__.py`
exports the session/state registers (`SessionRegister`, `StateKey`,
`state_register_mem` / `state_register_db`), the lane API (`lane_slot`,
`LaneType`, `LaneManager`) and the crash-loop breaker helpers. Fleet deployments
are entered through `python -m fleet` (`FleetManager` + `Ingress`). User-facing
config is read/written via `/sherry-config`; list-valued settings go through
`GET|PUT /sherry-config/list/<key>` with the `LIST_SETTING_KEYS` whitelist.

## Onboarding — internal architecture

State lives in two tiers: a mem register for the hot path and a DB register so a
restart keeps the mode, with a parked twin for HITL interrupts. Every dispatch
point passes through `runtime/lane/lane_slot()` — MAIN, SUBAGENT,
BACKGROUND_REVIEW, NESTED and MEETING — and the SUBAGENT lane adds a load gate so an
admitted spawn waits in PENDING until a slot exists. Shadow-git snapshots live
in one global bare store under `APP_HOME/checkpoints/store` with per-project
refs/indexes; the user's `.git` is never touched. SQLite repositories share a
base (`agent/tools/pub_base/sqlite_store.py`: schema once per process,
`busy_timeout` per connection, WAL). Two boot sweeps reconcile crash leftovers:
the isolated-workspace sweep and the session-directory sweep.

## Onboarding — invariants

- Feature flags are `TypedDict` + module-level default in `config/features/`;
  there is no second source of defaults and no direct env read at a call site.
- `*_MAX_OUTPUT_TOKEN` must be positive and below the model's context window;
  the extraction/compilation thresholds derive from that relationship.
- App paths go through `resolve_app_path()` / `is_allowed_skill_path()`; never
  concatenate `APP_HOME` into a tool-visible path by hand.
- A lane slot is bound to a child's lifecycle: a non-OK parent cascade-kills
  descendants and must release their slots, otherwise no new child can start.
- Every persisted `time.monotonic()` reading is process-relative and must be
  rebased on restore; wall-clock subtraction for tool duration is forbidden
  (an NTP step back makes it negative — use the monotonic stamp at tool return).
- `.gitignore` ignores `*.db`: database files are never committed; generated
  state is created at boot.

## Onboarding — common pitfalls

Editing a derived config list instead of its `config/features/` TypedDict;
opening an evidence/checkpoint SQLite file directly instead of using its
collector/store API (flow-stamped reads depend on the API); forgetting that an
empty-but-readable evidence ledger passes while an unreadable one rejects;
treating an isolated workspace without a registry run as live (the boot sweep
removes it); writing a session directory with a symlink or a too-young mtime
and expecting the sweep to clean it.
