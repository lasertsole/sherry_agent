# AGENTS.md — sherry_agent

AI coding assistant guide for the EMA AI Agent (Sherry) project. Read this before exploring the codebase.

## Project

**EMA AI Agent** — a role-playing AI agent with long-term memory, multi-level subagents, and a task orchestration engine. Python 3.13 (uv) · LangChain/LangGraph 1.3 · Robyn backend · Nuxt 4 + Tauri 2 frontend · SQLite (WAL) storage.

## Quick Commands

```bash
uv run python -m server                              # start backend (127.0.0.1:8080)
uv run pytest tests/agent/middlewares -q -k "not llm_e2e"  # run middleware tests
uv run --no-sync python tests/run_tests_split.py     # CI test gate (3-process; group C also runs the perf guards)
uv run --no-sync pytest tests/perf -q -s             # hot-path perf guards: prints each measured growth ratio
uv run --no-sync pytest tests/ -m "not llm_e2e" --cov=agent --cov=server --cov=context_engine \
  --cov=pub --cov=runtime --cov=workspace --cov-report=term-missing   # coverage report (single process; use run_tests_split.py -- --cov-append for the gate grouping)
uv run --no-sync python scripts/check_docs_parity.py # four-language README parity gate
uv run --no-sync python scripts/check_doc_links.py   # Markdown dead-link + anchor gate
uv run --no-sync python scripts/check_doc_language.py # docs carry their own language (en: no CJK; ja/ko: no Simplified-only)
uv run --no-sync python scripts/dev/mock_searxng.py 8888  # throwaway SearXNG stand-in (the exercise-the-fallback instance)
uv run --no-sync lint-imports                        # import-linter contract check
uv run --with ruff ruff check . && uv run --with ruff ruff format --check .  # lint + format
uv run --no-sync basedpyright agent/                 # type check
cd client && pnpm test:unit && pnpm test:integration && pnpm run dpdm  # frontend tests
cd client && pnpm test:e2e:packaged -- --app <deb-extracted>/usr/bin/ema-ai-agent  # packaged WebDriver suite (Linux/WebKitWebDriver)
./scripts/verify_feature.sh                         # one-shot feature verification (client typecheck/unit/integration/dpdm + repo pytest gate + docs gates; --quick for client-only)
```

## Directory Structure

| Directory                            | Purpose                                                                                                                                                                              | Key entry point                                      |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------- |
| `agent/`                             | Agent core: middleware chain, tools, subagent system, checkpointer                                                                                                                   | `agent/core.py::built_agent()`                       |
| `agent/middlewares/`                 | Middleware pipeline (summarization, guardrails, HITL, intent, continuation, message_persistence)                                                                                     | `agent/middlewares/__init__.py`                      |
| `agent/tools/`                       | LLM-callable tools (taskflow, todolist, memory, subagent, file, search, ...)                                                                                                         | `agent/tools/__init__.py::build_main_tools()`        |
| `agent/tools/taskflow/`              | Task orchestration engine (DAG, budget, deadline, progress, board, step judge, bounded `aggregate_deps` upstream caps, expectation→actual closure, evidence collector)                                                       | `agent/tools/taskflow/config.py`                     |
| `agent/tools/todolist/`              | Session-scoped todo planning layer                                                                                                            | `agent/tools/todolist/service.py`                    |
| `agent/tools/subagent/`              | Multi-level subagent system (spawn/registry/announce/sweeper, completion judge, functional roles)                                                                                    | `agent/tools/subagent/spawn/core.py`                 |
| `agent/tools/pub_base/`              | Shared tool infrastructure (`BaseSQLiteRepository` for the three SQLite stores, path utils, skill usage, the SQLite evidence ledger/recorder, the content-addressed artifact store, the optional PDF page renderer)                                                                             | `agent/tools/pub_base/sqlite_store.py`               |
| `agent/wrapper/`                     | Graph-level wrappers (repetition guard, context limit) + pluggable registry                                                                                                          | `agent/wrapper/registry.py`                          |
| `agent/state_port.py`                | The transcript port: read the live message list / pending HITL interrupt, heal an interrupted turn (server calls this, never the checkpoint API)                                     | `agent/state_port.py`                                |
| `agent/trajectory_events.py`         | Agent-side producers of trajectory events (reaches the server-side ledger through `runtime.hooks`)                                                                                   | `agent/trajectory_events.py`                         |
| `server/service/trajectory_store.py` | The per-turn trajectory ledger: one row per tool call (start/end merged), plus turn/compact/error events                                                                             | `server/service/trajectory_store.py`                 |
| `config/`                            | Centralized configuration (paths, features TypedDicts, schema, settings)                                                                                                             | `config/__init__.py`                                 |
| `config/features/`                   | Per-object feature config (93 TypedDicts)                                                                                                                                            | `config/features/__init__.py`                        |
| `fleet/`                             | Multi-tenant Ingress + Fleet cell managers (bare-metal process and Docker/Podman container backends): central users/JWT cookies (SPA auth surface), cell registry, loopback HTTP/WS proxy + SPA fallback, per-cell supervisor (restart/port lock/log rotation/ulimit or cgroup limits), backup/restore, shared daemon owner (`python -m fleet`) | `fleet/ingress.py` / `fleet/manager.py` / `fleet/container_manager.py` |
| `server/`                            | Robyn HTTP/WS backend (trigger → service → queue/DAO → utils)                                                                                                                        | `server/__main__.py`                                 |
| `context_engine/`                    | Memory engine (MesMemory SQLite + curator)                                                                                                                                           | `context_engine/store/db.py`                         |
| `workspace/`                         | Live persona files (gitignored; templates in `workspace/template/`)                                                                                                                  | `workspace/prompt_builder.py::build_system_prompt()` |
| `pub/`                               | Shared utilities (message pipeline, retry, validators)                                                                                                                               | `pub/func/message/`                                  |
| `models/`                            | LLM/model wrappers (main, auxiliary, vision, embed, reranker)                                                                                                              | `models/LLMs/main_llm.py`                            |
| `models/daemon/`                     | Shared lifecycle for the local GGUF daemons (embed / reranker / local chat / vision / STT): pid file, detached spawn, readiness, kill, idle watchdog                      | `models/daemon/base.py`                              |
| `runtime/`                           | Runtime state registers (`session/`; canonical keys in `state_keys.py`) + process-level services (`process/`, `lane/`) + dependency-inversion seams (`hooks.py`, `data_provider.py`) | `runtime/session/state_register.py`                  |
| `runtime/hooks.py`                   | Process-level callback registry — `agent`/`skills` resolve server-owned callables (auto-turn trigger, WS task table, skill scan) without importing `server`                          | `runtime/hooks.py`                                   |
| `runtime/data_provider.py`           | Prompt/skill-write provider registries (`PromptDataProvider`/`SkillWriteProvider`) — `workspace`/`context_engine` obtain agent-owned data without importing `agent`                  | `runtime/data_provider.py`                           |
| `runtime/lane/`                      | Process-level concurrency lanes (`Lane`/`LaneManager`/`lane_slot`/`LaneType`)                                                                                                        | `runtime/lane/core.py`                               |
| `tests/`                             | Mirror-structured pytest suite (markers: unit/integration/module/system/regression/perf)                                                                                             | `tests/run_tests_split.py`                           |
| `vendor/ldw/`                       | Vendored langchain-dynamic-workflow core (deepagents-free), consumed through `agent/tools/subagent/ldw_shim.py`; `_bootstrap.py` installs the minimal deepagents stub | `vendor/ldw/__init__.py` |
| `skills/`                            | SKILL.md skill system (builtin/auto/plugins)                                                                                                                                         | `skills/loader.py::scan_skills()`                    |
| `wiki/`                              | Four-language subsystem docs (published to the GitHub Wiki)                                                                                                                                                         | `wiki/long-running-tasks/README.md`                  |
| `wiki/context-governance/`           | Context governance docs (persistence, eviction, slices, overflow clip, summary filtering)                                                                                            | `wiki/context-governance/README.md`                  |
| `scripts/`                           | Dev tooling (git hooks, maintenance scripts)                                                                                                                                         | `scripts/hooks/`                                     |

## Architecture

```
User message → Robyn WS → agent.core.built_agent() graph
  │
  │    (A HEADLESS turn — cron / auto-turn / a system-injected carrier — has no
  │     operator: `resolve_turn_operator` returns None and the approval gates
  │     auto-deny. The tools that call `interrupt()` THEMSELVES bypass those
  │     gates, so each now refuses instead of suspending: `question` declines,
  │     `exit_plan_mode` returns an error telling the model to stop, the
  │     sherry-self-file approval fails closed, and the generic `interrupt_on`
  │     strategy plus the sandbox-bypass path deny with `NO_OPERATOR_MESSAGE`.
  │     The predicate is `no_operator_in_scope()` — an EXPLICIT empty scope, not
  │     "no scope at all" (a unit test or an auxiliary graph keeps the old
  │     suspend-and-wait behaviour). Boot rebuilding the flag for a session
  │     whose graph is still suspended lives in `server/service/boot_recovery.py`,
  │     together with the dangling-tool-call heal and the CLAIMED-row requeue.)
  ├─ middleware chain (before_agent → before_model → LLM → tools → after_model → after_agent)
  │    system_prompt_injection (@dynamic_prompt) → WorkspaceNotice → PlanModeToolGate → MultimodalProcessor → IterationBudget
  │    → TokenBudget → ToolResultEnrichment → ToolGuardrails → ToolResourceLock → MediaBudgetProjection → UserHooks → ContextEviction(P0-2/P2-4)
  │    → ToolCallNormalize → PathGuard → SubagentCompletionDrain
  │    → TaskIntent(E7) → DynamicReminderMiddleware → OutputRepetitionGuard → MaxTokensBoost → ThinkingControl → HeartbeatStaleness → HITL
  │    (TaskIntent's intent detection is RULES-ONLY: four-language rules — EN/ZH/JA/KO
  │     keywords plus question/chat patterns, then a length fallback over 100 chars.
  │     The old auxiliary-LLM fallback for the 20-100 char request-phrasing window was
  │     removed by the over-engineering audit; a short JA/KO request with no keyword is
  │     no longer armed — the conservative direction, fail-open to "not a task")
  │    → MessagePersistence → LLMRetry → Summarization → InvalidToolCallRepair → PlanContinuationEnforcer(E3; gates the plan = todos + open TaskFlow flows; delivered through the auto-turn trigger, which DEFERS past the ending turn's own `ws_task`/`answering` busy signals — up to `TODOLIST_INFRA["continuation_self_idle_wait_s"]` (30 s) — because the enforcer's hook runs while that stream is still draining; a directive still refused at the cap means a real user turn took over and is dropped. The client cannot stream that turn (it sends no `turn_started`), so `use-chat-stream.ts` refetches the newest turn page on its `done` — without that, the continuation ran but stayed invisible until a manual reload. The gate is BOUNDED by a consecutive-continuation ceiling: `mark_injected` counts every CONFIRMED delivery (a `busy`/`already_pending` answer from the trigger counts as none and is retried next turn end), and at `TODOLIST_INFRA["max_continuation_turns"]` (15) the gate delivers one final `[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]` directive and latches the session silent until a turn it did NOT inject — a real user message, or a subagent completion — resets the counter and the latch)
  │    (InvalidToolCallRepair is registered LAST = the innermost wrap_model_call
  │     layer, closest to the raw model call: a tool call whose `arguments` fail
  │     JSON parsing arrives as `AIMessage.invalid_tool_calls` with `tool_calls`
  │     empty, and the loop — which routes on `tool_calls` only — used to treat
  │     the message as a call-less final answer and END the turn silently
  │     (an eval run, 20261017_003529: the django instance ended after 14.7 s with
  │     zero edits). The layer repairs the syntax (quote-only, byte-identical
  │     tail value; refuses ambiguous shapes; truncation-shaped misses are left
  │     to MaxTokensBoost) and re-attaches the call with its original id so the
  │     already-streamed `tool_start` frame pairs with the result; when nothing
  │     is repairable AND no valid call remains it re-calls the model with a
  │     corrective HumanMessage appended to the REQUEST only, bounded by
  │     `INVALID_TOOL_CALL["resend_max_retries"]`, stripping streaming callbacks
  │     like MaxTokensBoost does. Repaired calls still pass every wrap_tool_call
  │     gate; the middleware is in `scaffolding._MAIN_REQUIRED` AND
  │     `scaffolding._SUBAGENT_REQUIRED` (children carry it innermost too — their
  │     chain has no LLMRetry, so the resend re-calls the child's model directly),
  │     and the attempt is logged + recorded as an `invalid_tool_call` event)
  │    (WorkspaceNotice is a before_agent node: once per turn it compares the
  │     session's effective root with PROJECT_DIR_ANNOUNCED and the root's git
  │     branch+HEAD with GIT_HEAD_ANNOUNCED — what the agent was last told about
  │     — and, when either differs, splices ONE HumanMessage notice per change
  │     immediately before the turn's HumanMessage. Several switches coalesce
  │     into the final state, switching back sends none, the first turn baselines
  │     both silently; the notices are HumanMessages tagged origin/internal/
  │     provenance (the chat renders them as neutral cards, and
  │     pub.func.message.workspace_notice.is_workspace_notice lets the human-
  │     message scanners skip them), and the human message keeps its LAST place
  │     for TaskIntent and ContextEviction. It replaced the old switch-time
  │     aupdate_state announcement, which fired per switch)
  │    (DynamicReminderMiddleware injects the LIVE views as
  │     `<system-reminder source="…">` messages once per turn's first model call:
  │     plan mode, working directory, project instructions, todo list, boulder,
  │     TaskFlow board, continuity, knowledge index, semantic recall (when the
  │     switch is on) and `current_time` — the lowest-priority source, transient,
  │     re-injected every turn as one English local-clock line with date, weekday,
  │     seconds and UTC offset. The catalogue in
  │     `agent/middlewares/reminder_catalog/` decides what, at which priority, with
  │     which cooldown and under a 30 000-char total budget (lowest priority
  │     dropped first). Priority is the BUDGET order; delivery reverses the kept
  │     set so the highest-priority view (plan mode, then the todo list) lands at
  │     the END of the reminder block, immediately BEFORE the turn's user
  │     message — live state first, then the request, with the user's own input
  │     staying LAST (the reducer only appends, so the block is positioned with a
  │     `RemoveMessage(REMOVE_ALL_MESSAGES)` whole-list rewrite). A resumed turn
  │     that already carries the block before its user message skips
  │     re-injection. They used to be
  │     REBUILT INTO THE CACHED SYSTEM PROMPT,
  │     which froze them until the next rebuild and made the prompt a bad cache
  │     citizen; the prompt now holds only stable content (persona + memory +
  │     skills index), each reminder is re-derived from live state every turn,
  │     and a compaction resets the throttle state so nothing is lost with the
  │     compressed history. The three older injectors (TaskIntent steering,
  │     todo-continuation directives, workspace notices) keep their own paths —
  │     the catalogue is an overlay, migration is batched.)
  │    (MessagePersistence flushes tool results the moment they return via
  │     wrap_tool_call; after_model nodes chain in reverse registration order, so it
  │     is also the first after_model hook — new human/ai/tool messages reach
  │     MesMemory before HITL rewrites denials or interrupts. HITL denials are the
  │     exception: its short-circuit bypasses the wrap layer and lands next boundary.
  │     ContextEviction wraps outside MessagePersistence: the raw result is
  │     persisted first, then replaced by an evicted-head/tail preview before it
  │     reaches state; read_file results are sliced, never offloaded. A payload
  │     the 5+5-LINE window cannot shrink (ten lines or fewer — a single
  │     newline-free line, i.e. a compact JSON body, is the extreme — has
  │     overlapping windows and would be reproduced twice) falls back to a
  │     CHAR-budgeted head/tail (per-line 2 048, per-side 8 192 — the mirror of
  │     the fd path's byte budgets), so it is offloaded like any oversized
  │     result instead of riding the window in full. Its
  │     before_model tags only an oversized trailing USER HumanMessage
  │     (`is_user_message`: `metadata.origin == "user"`; reminders, notices and
  │     every other injected carrier are never tagged) and wrap_model_call
  │     truncates only the model view. The CHILD chain registers the SAME
  │     middleware with NO special mode (the old trimmed child flags are
  │     gone): the same 20 000-char tool-result threshold, the same
  │     `read_file` slice and the same human-message switch, with tool results
  │     written to the child's OWN `evicted/` directory. That tree is part of
  │     the session's private `SESSIONS_DIR` state (readable/writable without
  │     HITL — see the self-path policy), so the preview pointer is recoverable
  │     there too. Human eviction only matches `origin="user"`, which a child's
  │     task/continuation messages never carry, so their instructions are not
  │     offloaded. A failed offload falls back to an in-memory hard clip (M12),
  │     so an oversized payload never reaches state raw)
  │    ThinkingControl: per-session thinking control (client switch / level
  │     picker → PUT /sessions/thinking → state register); swaps request.model
  │     for the variant built by build_main_llm(thinking=... / level=...) when
  │     the session carries an explicit LLM_THINKING_ENABLED flag, else env
  │     default. Levels are DECLARATIVE since the pi-style rework: the value
  │     domain is the shared EXTENDED_THINKING_LEVELS enum (off / minimal / low
  │     / medium / high / xhigh / max), models/LLMs/reasoning_payload.py
  │     resolves a per-model thinkingLevelMap + thinkingFormat and CLAMPS the
  │     request onto the nearest level the model accepts, and GET
  │     /sessions/thinking returns the model's `levels` list so the client's
  │     picker never offers an unsupported level. A session can also carry a
  │     CUSTOM wire mapping (GET/PUT /sessions/thinking/custom,
  │     StateKey.CUSTOM_THINKING_MAPPING with the usual parked twin): validated
  │     at the API boundary (lowercase dotted wire_field, alphanumeric values,
  │     >=1 level, budgets positive and under the context window) and it
  │     overrides the declarative map outright — it rides into the variant AND
  │     into the memory review's cache-warm rebuild (the published descriptor
  │     carries it). Its `extra-body-thinking` wire format is the one shape a
  │     dotted field cannot express (a string and an integer sibling): it emits
  │     an Anthropic-shaped `extra_body.thinking` block whose per-level
  │     `thinking_budgets[n]` lands as `budget_tokens` — and that budget is also
  │     the `max_tokens` headroom — so a non-Anthropic gateway speaking that
  │     block is served per session without an env switch. Anthropic has an
  │     adaptive branch, Bedrock splits Claude
  │     from GPT, and the headroom scales per level via
  │     REASONING_BUDGET["thinking_budgets"]. The middleware also refreshes the
  │     frozen memory snapshot when the request configuration changes: a
  │     model switch starts a new prefix-cache namespace and a thinking switch
  │     was measured to zero cache_read on an identical prefix (DeepSeek,
  │     2026-10-22), so `before_model` compares the turn's (thinking key,
  │     profile fingerprint, custom-mapping fingerprint) against the last
  │     applied one — process-level because the graph is rebuilt every turn —
  │     and, on a change, reloads `MemoryStore.load_from_store()` and deletes
  │     `StateKey.SYSTEM_PROMPT` from both registers BEFORE
  │     `system_prompt_injection` resolves the prompt. The switched turn's
  │     first model call therefore sees mid-session FACTS/MEMORY/USER writes;
  │     first turns, unchanged controls, and reload failures keep the cache.
  │
  ├─ tools: build_main_tools() → taskflow(3 grouped over 19 actions) + todolist(2) + memory + subagent(8)
  │         + file_tools + web (search/fetch actions) + terminal + python_repl + question + ...
  │
  ├─ graph wrappers: apply_graph_wrappers(inner)
  │    → ContextLimitGuard(RepetitionGuard(graph))
  │
  ├─ lanes: runtime/lane/lane_slot() gates every dispatch point —
  │    MAIN(turn) / SUBAGENT(child) / BACKGROUND_REVIEW(memory) / NESTED(sessions.send)
  │    (the SUBAGENT lane ALSO sits behind the load gate, below)
  │
  └─ subagents: spawn_subagent_direct() → accepted as PENDING when the
       SUBAGENT lane is full → RUNNING inside the lane slot (`started_at`
       stamped there) → detached child agents → announce pipeline → drain

     The 2026-11-10 design audit made the spawn shape explicit:
     `spawn/request.py::SpawnRequest` is the frozen request the orchestration
     receives (`spawn_subagent_direct(request=None, **legacy)` keeps the old
     keyword call shape through `from_legacy`), and `spawn/core.py` is a
     compatibility facade over `handoff.py` / `validation.py` / `isolation.py` /
     `child_agent_factory.py` / `lifecycle.py` / `ptc_prefill.py` (re-exporting
     every name older imports use). Child terminal transitions publish through
     `registry/completion_events.py` (+ `runtime/event_wait.py`), so
     `taskflow_wait_all`, the sweeper and auto-turn's idle wait wake on events
     with the old poll interval as the missed-notification fallback. The main
     and child middleware chains, their required sets and `catalog.py` all
     derive from `agent/middlewares/specs.py::MIDDLEWARE_SPECS`. Delivery and
     TaskFlow step statuses have one transition table each
     (`registry/delivery_state.py`, `taskflow/step_state.py`), and
     `side_chat_store` / `trajectory_store` reuse the SQLite base's
     once-per-process schema + per-connection busy_timeout (the former is WAL
     now; the local model / code-embedder states and the interrupt reason are
     StrEnums).

     spawn carries a per-spawn WALL-CLOCK timeout (`sessions_spawn`'s
     `run_timeout_seconds`, clamped by the tool to `[600, 7200]`; internal
     callers bypass the clamp and keep their own bounds). The DEFAULT rides the
     DEPTH LADDER (`resolve_run_timeout_for_requester`): the LEAF
     (depth == `max_spawn_depth`) gets the configured
     `run_timeout_seconds`, and every level above the leaf triples it — a
     depth-1 child of a max-depth-2 tree gets ×3 (600→1800 default,
     1800→5400 with the eval's leaf knob); MAIN is excluded (its budget is the
     caller's own turn). An explicit caller timeout wins over the ladder. The
     timeout is a
     SUBTREE budget: the effective value is frozen on the run
     (`SubagentRunRecord.run_timeout_seconds`), and a descendant spawn is
     capped by its parent's remaining wall clock (`started_at + timeout - now`,
     with a 1 s fail-fast floor), so a grandchild can never outlive the root
     run. When a parent ends without OK (timeout / killed / error / budget
     exhausted), `_kill_descendants_after_failure` cascade-kills its live
     descendants — they can never have their results collected and would
     otherwise hold SUBAGENT lane slots. After a timeout/kill whose completion
     notice has no Result the caller can pull the
     child's transcript — `sessions_messages` reads its checkpoint by
     session_key (`agent/tools/subagent/tools/sessions_messages.py`, token-
     budgeted, spawner-only)

     Result-text caps scale with the serving model's output budget
     (`agent/tools/subagent/output_caps.py`): the stored result (24000 B),
     delivery (4000 chars), summary (2000), judge view (8000) and transcript
     read (4000/500 tokens) are calibrated at an 8000-token output window. A
     configured `*_MAX_OUTPUT_TOKEN=W` multiplies each by `W/8000` (8192 →
     ×1.024), while an unset value keeps the legacy numbers exactly. A
     per-role model profile carries its OWN `max_output_tokens` (decimal
     string, default 8192, min 8K) and that value is used both for the child's
     request and for these result caps — it no longer follows the MAIN env
     budget. Tier and depth-role children read the MAIN/AUXILIARY env cap. The
     effective limit is resolved at spawn and frozen on the run's
     `max_output_tokens`; completion, delivery, announcement, the completion
     judge and `sessions_messages` all read it.

     Checkpoint retention is latest-only per thread: a child's
     `_release_child_resources` prunes its thread to the newest top-level
     checkpoint + its writes (tools/model namespaces dropped), and a main
     `on_turn_finished` does the same for its session before the drain starts
     (HITL-pending sessions skip it). Deleting a main session cascades through
     every descendant run: suppress/kill, then delete each child's registry row,
     checkpoint thread, session dir, planning rows and attachments.
     `purge_session_data` also drops the module-level per-session dictionaries
     (guardrail / interaction locks and shadow-git's turn counters, dedup pairs
     and floors) that no register covers. After `init_registry()` a boot sweep
     deletes every orphan subtree whose root main session or parent run is gone,
     in one fail-open pass.

     A restart is a STATE TRANSITION, not a no-op (`registry/state.py`). No task
     survives it, so a restored RUNNING run is terminalized as a TIMEOUT with
     `pause_reason=process_restart` / `ended_reason=process_restarted` (leaving
     it RUNNING made every liveness reader — the WAITING-flow sweep, orphan
     recovery, `should_keep_child_link` — believe the child was alive), and its
     delivery stays PENDING for the sweeper's undelivered scan
     (`_scan_undelivered_terminal_runs`, throttled to one sweep interval,
     idempotent through the announce flow), which is how the owning step learns
     instead of staying DISPATCHED. Every persisted monotonic timestamp is
     REBASED onto the restore point (`_rebase_restored_clock`):
     `time.monotonic()` is process-relative, so an old value can read as hours
     old or as a future time and silently disable each `now - timestamp` expiry
     check. Killing an INTERRUPTED run also releases its per-session guard state
     (`release_child_session_state`) — there is no live child agent whose
     `finally` would.

     `runtime/effects/` is an OPT-IN second layer over those recoveries (all
     `effects.*` flags default false; flags off means the previous paths run
     unchanged). It stores one intent row per `(kind, key)` in
     `src/data/effects/effects.db` for the three restart-sensitive deliveries
     (plan continuation, subagent completion notice, auto-turn). Re-enqueueing
     increments `generation` and resets attempts; every terminal transition is
     a CAS on `(id, generation, status='in_flight')`, so a slow worker holding
     an old generation cannot complete the new pending row. `due_at` is
     WALL-CLOCK (a monotonic reading from the previous process is meaningless
     after a restart): boot replay returns in-flight rows to pending, overdue
     rows fire immediately, future rows keep their delay. `effects.shadow_mode`
     records and runs the original path (observation); execution requires
     `effects.enabled` + `effects.worker_enabled` and is disabled in shadow
     mode. The three call sites return "accepted" after enqueue and the worker
     re-enters the original implementation through the `_from_effects=True`
     seam, so there is no recursion. `effects.restart_replay` also applies the
     restart terminal table, which delegates the two existing state machines to
     `restore_runs_from_disk` and the boot-recovery queue requeue (both
     idempotent). The existing sweepers stay in place as the fallback.

     Spawns are ROLE-CONTAINED: a specialized child (researcher / executor /
     reviewer / librarian) may only spawn roles on its allow-list
     (`SPAWN_ALLOWED_CHILD_ROLES`, types/functional_role.py) — its own role,
     plus, for an executor, the READ-ONLY researcher / librarian, and the two
     research roles for each other. An absent entry means same-role only
     (reviewer), MAIN and general stay unrestricted, and the allow-list only
     ever adds read-only roles — that single-hop rule is what keeps multi-hop
     safe (a write role reaches only write roles), so a read-only researcher
     still cannot hire a write-capable executor. The refusal names the allowed
     set and the way out, and `functional_role` rides on the tool for a
     same-role fan-out

  `DelegationPressureGate` is a MAIN-agent-only middleware (never added to
  `_build_child_middlewares`, and `_active` also rejects any
  `:subagent:`/`:swarm:` session). It counts calls whose tool metadata declares
  `delegation_pressure="count"` per turn (`"exclude"` opts out) and
  advises at three levels through its own mid-turn `abefore_model` path, never
  blocking: at 5 (`plan_nudge_after`) one PLANNING NUDGE names the planning
  tools that are actually registered (`todo`, and
  `taskflow(action="plan")`); at 7 a `<system-reminder
  source="delegation_pressure">` delegation warning; at 12 the escalated variant.
  When the turn already dispatched TaskFlow steps, the 7/12 messages switch from
  "call `sessions_spawn`" to "`wait_all` / `dispatch`, stop reading" — a TaskFlow
  dispatch IS delegation. A successful accepted/pending `sessions_spawn` or a
  successful TaskFlow dispatch wave (`taskflow(action="dispatch")` or the
  plan's auto-dispatch, detected from the answer text) resets the counter; a
  failed spawn/dispatch does not, and writes alone do not. `after_agent` clears
  everything — including the plan-tracking flags (`has_todo` /
  `has_taskflow` / `has_taskflow_dispatch`) — so a NEW turn is nudged to plan
  again. Browser debugging tools are excluded from counting.

  completion gates (all always-on; Gate C's evidence READ is the one
  unavailable-means-reject rule while the rest fail open):
    · Tier 1 schema gate — a step's response_schema is validated on
      taskflow(action="resume") (json parse + validate_structured_output); a miss is a
      retry signal ("schema_error") that never spends a judge call, and an
      unretried miss marks the step failed. The retry carries the validator's
      own message as its feedback (the judge never ran, so judge_feedback is
      empty) and the replacement inherits the step's spawn contract
      (_retry.step_spawn_kwargs → response_schema / functional_role /
      step_model / step_timeout_seconds — every dispatch site passes it,
      including the manual batch and the auto-dispatch wave). The shape is
      ALSO enforced at generation time: the child agent is built with
      create_agent(response_format=<schema>) (AutoStrategy: provider-native
      structured output, else a structured-output tool call with a FORCED
      tool_choice), the schema text stays in the child's system prompt as the
      prompt-level fallback, and sessions_spawn exposes the same output_schema
      field so a tool-driven child can be constrained the same way.
      Structured output DEGRADES on a provider rejection
      (`agent/tools/subagent/model_caps.py`): level 0 (default) is LangChain's
      `response_format`; a 400 naming the structured-output strategy escalates
      to level 1 — the child sends `response_format={"type":"json_object"}`
      ITSELF via `NormalizingChatModel.with_request_options` (it survives
      `bind_tools`, which returns the inner model; tools are bound strict
      because OpenAI's auto-parse path demands it), keeps the schema in its
      prompt, and the local validation FAILS the run on a shape miss — and, if
      that already errors, level 2 adds thinking OFF. The rung is PERSISTED per
      `(provider, model)` in `src/data/subagent_model_caps.json` with
      `escalated_at` + `reprobe_count`; `get_level` decays one rung once the
      backoff interval (24 h → 48 h → 7 d) passes, `confirm_level` commits the
      lower level after a successful spawn (a spawn at the persisted level is a
      no-op, so steady use cannot pin a degradation), and re-reaching the same
      rung refreshes the clock instead of restarting it. TRANSIENT errors
      (429/rate-limit/timeout/connection) never degrade a model even when their
      text mentions `response_format`. The learned labels are visible and
      clearable in 系统配置 → 模型配置 (GET/DELETE
      `/sherry-config/model-caps`, `server/service/model_caps_service.py`), so a
      provider that later accepts the default strategy can be retried without
      editing the JSON by hand. The runner retries from a clean checkpoint
      thread under ONE shared wall-clock budget)
    · StepJudge — step_judge.py, on taskflow(action="resume") for criteria-bearing steps
      (judge_criteria or validation_criteria; pass / retry within
      STEP_JUDGE["max_retries"] / block); a Tier 1 pass never skips it, and a
      caller-declared step_outcome outranks both
    · CompletionJudge goal loop — every spawn, bounded by
      COMPLETION_JUDGE["goal_max_turns"] and gated by its master switch
      (COMPLETION_JUDGE["enabled"]; off = no judge call at all, whatever budget
      a caller passes); continue injects a follow-up turn. The judge's FIRST
      call is skipped when the opening turn produced a result AND the child
      session's ledger shows a passing, non-stale row — the ledger already
      carries the verdict a simple spawn would otherwise pay a model call for.
      Exhausting `goal_max_turns` WITHOUT a DONE verdict is
      `RunOutcomeStatus.BUDGET_EXHAUSTED` (never `OK`): the child did work but
      never proved completion, so delivery declares `step_outcome="blocked"`,
      the step keeps its partial result and its dependents stay blocked (the
      agent may retry, replan, or cancel). TIMEOUT/KILLED still declare
      `failure`.
    · Evidence ledger — always-on terminal/python_repl auto-record + file-edit
      stale events in SQLite (WAL; lazy retention + session/boot purge); each
      session accumulates edited paths in `verification_state` (project-relative
      normalization; capped 200, not reset per verification) and every verification snapshots them into
      `modified_files`; a write also broadcasts a `scope="cross_session"` stale
      row to every OTHER session whose `modified_files` snapshot contains the
      path EXACTLY or as a directory prefix (gated by
      EVIDENCE_CROSS_SESSION_STALENESS; the writer's own session is marked
      separately). A row whose command names the path as a `shlex` token also
      matches (legacy rows included); a mere substring does not, so `a.py`
      cannot stale `bla.py`. At taskflow(action="finish") the
      regression gate replays the flow's
      passed verification commands once (allowlisted, no shell, capped) and
      writes broken / unmark events, so a cross-file regression is confirmed
      while a false-positive stale is cleared — a rewriting formatter cannot be
      replayed at all (`black`/`prettier`/`ruff format` need `--check`/`--diff`;
      a bare invocation used to REWRITE files outside the license/CAS stack) — the replay allowlist is the code
      defaults PLUS `regression_gate_allowed_executables` from sherry.jsonc (the
      `yolo_deny_paths` list-setting pattern: consumer owns the defaults, user
      entries merge per call, so a new toolchain is a config line, not a code
      change; only the replay gate reads it, and the list API at
      `GET|PUT /sherry-config/list/<key>` accepts only the registered keys —
      `LIST_SETTING_KEYS` in `config/sherry_settings.py` — validating every entry
      for lowercase/no-shell-metacharacters/bounds, with the built-in defaults
      never removable); read side derives
      broken/stale using exact / directory-prefix `modified_files` matches plus
      `shlex`-token command matches, with the same token rule for legacy rows
      (evidence_collector.py)
    · taskflow(action="finish") gates A–C — DAG completeness, no unresolved steps
      (blocked/failed/skipped/cancelled are reported by id with their reason),
      the flow's evidence read by `flow_id` FIRST (step children are stamped at
      spawn; finish temporarily stamps the creator's `StateKey.FLOW_ID` and
      restores it in `finally`, so replay/creator rows carry the flow; stale /
      broken / unmark events auto-stamp from the target session's flow context)
      carrying no FAIL/[stale]/[broken]. A restart empties that read — the
      stamp is memory-only — so an EMPTY flow-scoped result falls back to the
      flow's OWN sessions (its step children plus the creator, never the whole
      session), which is the only way evidence that still exists can gate the
      finish. An UNREADABLE collector is not treated as empty: the finish
      is rejected and the reason is recorded in the flow state as
      `evidence_unavailable` (an empty-but-readable ledger still passes). Then
      Gate E's goal judge (only for a flow with a description and
      at least GOAL_GATE["min_steps"] = 3 steps)
    · TaskFlow state-machine guards — `validate_steps_list` refuses a
      `depends_on` CYCLE at create/update time (depth-first over the
      already-validated id graph, so an A→B→A plan cannot pin a flow until the
      inactivity sweep); `mark_flow_superseded` BUMPS `expected_revision`
      (superseding makes the predecessor terminal, so a writer holding the
      pre-supersede revision must lose its CAS, not resurrect a cancelled
      flow); the stale-WAITING marker writes its payload with
      `touch_updated_at=False` (that column is the inactivity clock the sweep
      itself reads); `_auto_fail_finish` KILLS the detached children under
      `TASKFLOW_INFRA["auto_kill_on_detach"]` (a failed flow can never collect
      their results, so a live child only holds a lane), fail-open per child;
      and a run that ended TIMEOUT/KILLED auto-resumes its step with
      `step_outcome="failure"`, so the step fails instead of being marked done
      with an empty result and unlocking its dependents. `taskflow(action=
      "cancel")` is FLOW-level: every unfinished step (ready/blocked/dispatched)
      becomes `cancelled` while `done` stays done, and unless
      `rollback_files=false` the flow's shadow window is restored
      (`shadow_git.restore_flow`: boot/root/frozen guards, evidence-precise
      Phase 2, pre/post snapshots). A live DISPATCHED child is NOT killed by
      cancel (unlike `_auto_fail_finish`), and a cancelled flow refuses resume,
      so that child's result can never be collected — pass `rollback_files=
      false` (or kill/wait first) when children are still running
    · Child handoff (Phase 1, prompt-bound) — every child puts a ```json block
      with five EXPERIENCE fields about ITS OWN layer (task_understanding /
      discovered_hard_constraints / locked_decisions / failed_branches /
      success_steps) FIRST in its answer (both the stored-result and delivery
      caps truncate the tail).
      At completion `_extract_handoff_json` parses the LAST block (fail-open
      → None, then the free-text result) into `run.completion.handoff`; the run
      also carries its spawn-time `step_id`/`flow_id`. Skill review reads the
      DESCENDANT runs' handoffs, filters them against the LIVE plan snapshot
      (a cancelled todo / superseded flow drops its run; `resolved_position`
      re-maps step_id → the todo's CURRENT position, never step_id-1), assembles
      the per-layer tree (an orphan whose parent was filtered is promoted to a
      root), flattens it depth-first with `source` labels (failed_branches /
      success_steps / hard_constraints / locked_decisions), and writes
      `handoff-tree.json` BEFORE the extraction LLM (atomic, idempotent). The
      child's `SummaryDoc` carries `failed_branches` + `success_steps` through
      compression (`failed_branches_max_items` / `success_steps_max_items`) and
      a subagent's summary budget scales with
      depth (`summary_total_max_tokens_base` + a step per level above the
      deepest; the main agent keeps the flat value)
    · SubagentCompletionDrainMiddleware — unconditional programmatic gate on
      drained completion carriers when the session lacks passing evidence; a
      `[stale]` or `[broken]` row counts as "lacks" (the same marks the finish
      gates read), so a child whose work a later write invalidated cannot drain
      as if it were verified
```

## Middleware Spec Table (`agent/middlewares/specs.py`)

`MIDDLEWARE_SPECS` is the ONE declarative source for both chains. Each row is a
`MiddlewareSpec` with an optional `main` / `child` `ProfileBinding(position,
builder)` and `required_in` (the safety baseline). `agent/core.py`,
`child_agent_factory.py`, `scaffolding._MAIN_REQUIRED` / `_SUBAGENT_REQUIRED`,
`catalog.MIDDLEWARE_ORDER`, `chain_for()` and both builders all derive from it —
never edit a derived list as a second source. The import-time `_validate_table()`
enforces unique contiguous positions per profile and that every
`required_in` member has a binding.

Adding a middleware: add one row; positions of later entries in the SAME profile
shift by one. Marking it safety-critical: set `required_in` (a subset of
`{MAIN, CHILD}`; `_BOTH` is both). Renaming a required class: change the row and
update name-based tests; the derived sets follow. Demoting a required entry:
remove its `required_in` only with a recorded reason and update its
non-required test. The order-pinning tests are
`tests/agent/core/test_middleware_order.py` and
`tests/agent/middlewares/test_scaffolding.py`; the chain contracts and
per-middleware sections live in `agent/middlewares/README.md` (four languages).

`MediaBudgetProjectionMiddleware` (main 10 / child 5, `required_in=_BOTH`) is
the extracted history-media budget layer: `MultimodalProcessor` stays
main-only, while both chains project `image_url` / `audio_url` / `video_url`
blocks newest-first within `history_media_budget_bytes`, protecting the latest
real user message and never rewriting the checkpoint.

## PTC Replay (`agent/tools/ptc/`)

`execute_code` is the manual PTC tool (executor-only; the LLM writes and calls the script). The replay path is a second, **system-triggered** use of `run_ptc`, gated by `PTC["ptc_prefill_enabled"]` (shipped `False` for observation):

- After a skill review passes, the same background task may compile one `skills/auto/<owning-skill>/scripts/ptc__<plan_key>__<step_id>.py` per successful TaskFlow step (`compiler.py`; source is validated statically and written through `skill_manage`, never executed there). Compile failure never rolls back the accepted skill. Compilation additionally requires the user-facing `flow_extraction_enabled` switch (see Extraction Settings); the switch never gates REPLAYING an existing script.
- On a step subagent spawn, `_execute_subagent_scoped` (before `_build_child_agent`) resolves the plan key from the normalized root main session and asks `scripts.py` for the unique script. Only `PTC_ROLES` (executor) runs the prefill, so the role boundary is not widened.
- The call is `run_ptc` directly with a role-filtered tool map (`PTC["ptc_allowed_tools"]` ∩ the spawn's policy) and the child session id; it is not a tool call.
- Success = `status=ok`, exit 0, non-empty stdout, a non-empty `calls_log` with every call `ok`, and the step's `output_schema` passing when present. A hit skips child build / LLM / goal loop and returns stdout as `result_text` (`handoff=None`).
- Any miss appends `[PTC Pre-run Progress]` (completed prefix + first failed call) to the child's initial message and continues with normal React. `calls_log` records raised tool errors and `ToolMessage(status="error")` results, as bounded JSON-safe previews.
- Lookup is exact-filename under `AUTO_SKILLS_DIR/**/scripts/`; zero/multiple hits, path escape, symlink, unsafe `step_id`, or oversize all fail open to React. No journal across retries; LDW owns the step-level journal replay (see below).
- Tests: `tests/agent/tools/ptc/test_calls_log.py`, `test_replay_scripts.py`, `test_compiler.py`, `tests/agent/middlewares/test_skill_review_ptc_compile.py`, `tests/agent/tools/subagent/test_ptc_prefill.py`; four-language docs in `wiki/ptc/`.

## LDW Replay (`vendor/ldw/` / `agent/tools/ldw/`)

The LDW core is vendored whole under `vendor/ldw/` (no `deepagents` dependency): `vendor/ldw/_bootstrap.py` installs a minimal stub before the package imports, and `agent/tools/subagent/ldw_shim.py` is the stable import seam. The main agent has a main-only `workflow_replay` tool (`action=status|compile|replay`); it is not a subagent tool.

- Replay is gated by `LDW["enabled"]` (default True, False keeps every replay on TaskFlow) and lazy: `LDW["min_replays"]` (default 3) decides when a plan stops using TaskFlow and compiles `skills/auto/<owning-skill>/scripts/ldw__<plan_key>.py`. The LDW replay/compile `plan_key` is GOAL-AWARE: `plan_knowledge_from_flow` mixes the flow's `state.description` into the plan identity via `identity.replay_plan_key`, so two tasks sharing one plan file get separate counters, journals and scripts (an empty description keeps the path-based key; the knowledge store stays path-only; old path-key artifacts are ignored and safe to delete). Compilation is additionally gated by the user-facing `flow_extraction_enabled` switch (see Extraction Settings): `workflow_replay(action="compile")`, the compile-on-miss in `replay_plan` and the TaskFlow repair recompile all refuse while it is off, while an EXISTING script still replays. The metadata (`PLAN_KEY` / `REQUIRED_AGENT_TYPES` / `WORKFLOW_META`) is stored as Python module constants because `json.dumps` emits lowercase `true`/`false`/`null` (a schema carrying `additionalProperties: false` made every JSON-text script unloadable); no closures, source strings or `workflow.json` are stored. The loader never `exec_module`s the file: it AST-parses those three literal assignments (nothing else — an import, call or extra name refuses the script), so a tampered skill file cannot run code in the orchestrator.
- `compile_plan_to_workflow` consumes the current TaskFlow flow DAG and preserves the step contract (`response_schema`, `step_model`, judge/validation criteria, retry policy, skills, timeout); `build_orchestrate` injects `variant_input`, hard constraints and each predecessor's result into the step prompt, so the journal key partitions by variant and upstream output. `agent_type` carries the step suffix because PTC scripts are step-scoped. A schema-bound step calls `ctx.agent(..., schema=...)`.
- `register_roster` registers one BUILDER per step (so LDW can request a schema-bound runnable). Leaves reuse `_assemble_child_tools`: the role allow-list plus code intelligence, ast-grep and executor-only PTC. `session_id` travels in the runnable config, not a baked graph. An executor leaf may run its PTC script first (hard gate; failure appends `[PTC Pre-run Progress]` and falls back to ReAct; a PTC schema miss is failure). A schema leaf forces thinking off.
- `SqliteWorkflowStore` at `SRC_DIR/data/workflow_runs.db` backs cross-process resume; repeated replay with the same prompt/agent_type/model/schema is zero-call (`journal_hits` / `leaf_calls` are reported). Per-plan locks serialize concurrent replay; `LDW["real_replay_timeout_s"]` bounds one run.
- LDW has no step retry/judge. A failed node is `None` and skips dependents. `taskflow_adapter.run_taskflow_fallback` is the automatic L2: it creates a NEW `ldw-<first 8 chars of plan_key>-<8-char uuid>` flow from the same verified DAG (never resets the old flow), seeds every succeeded LDW result as DONE with a synthetic `ldw-journal:<flow>:<step>` child key (so those steps spawn nothing), dispatches only failed/unfinished steps through normal TaskFlow (retry/schema/StepJudge/child semantics intact), polls `taskflow_wait_all`, injects each settled child through `taskflow_resume`, and terminalizes a rejected/unfinished flow instead of leaving an active orphan. It writes successful TaskFlow results back to the LDW journal, so the next same-variant replay is zero-call; `auto_degrade_enabled` / `repair_enabled` / `max_failed_steps` gate the path.
- Repair: when steps failed, `repair_extraction` reads the replay flow's child handoffs, merges the actual success path and failure branches into plan knowledge, persists `success-steps.json` via `KnowledgeStore`, and recompiles the LDW script. Persistence/recompile errors are returned, never raised. PTC scripts remain owned by the skill-review compiler; LDW repair only recompiles its own artifact.
- Tests: `tests/agent/tools/subagent/test_ldw_shim.py`, `tests/agent/tools/ldw/test_compiler.py`, `test_scripts.py`, `test_replay.py`, `test_leaf.py`, `test_taskflow_adapter.py`, `test_repair.py`, `test_tool.py`, `tests/full/test_ldw_replay_e2e.py`, and the real TaskFlow/model e2e `tests/full/test_ldw_real_plan_e2e.py`; four-language docs in `wiki/ldw/`.

## Extraction Settings (`预设角色 → 高级`, `runtime/session/extraction.py`)

One user-facing surface controls four values at two scopes. The single reader is
`runtime/session/extraction.py::effective_extraction_config(session_id)`; every
gate calls it, and every read is fail-open.

| value | UI label | global | session | default |
|---|---|---|---|---|
| `skill_extraction_enabled` | 经验学习 / Experience Learning | yes | override | `True` |
| `flow_extraction_enabled` | 流程复用编译 / Flow Replay Compilation | yes | **read-only** | `True` |
| `iteration_budget_main` | 主智能体迭代上限 | yes | override | 180 |
| `iteration_budget_sub` | 子智能体迭代上限 | yes | override | 90 (a cap) |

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
  clamped to `iteration_budget_main`, and both to 1..1000.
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
  main session (`root_session_id`); the 180/90 defaults reproduce the previous
  180 / 60-90 limits exactly.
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

## Queued User Input (`server/service/input_queue_service.py`)

A message sent while the session is busy is persisted as a `QUEUED` row in
`user_input_queue` (SQLite, `server/queue/user_input_queue.py`; cap =
`INPUT_QUEUE["max_active_per_session"]`, dedup by `client_msg_id`) and answered
by the `queued` WS frame with its FIFO position. The composer says so: while a
turn runs, `inputBox.vue`'s placeholder switches from "Type a message" to
`chatInput.queueHint` ("Keep typing to queue" — four languages in the component's
inline block), and that hint is skipped when the box is disabled (a HITL prompt
takes the input slot; the disabled text wins). The turn runner drains those
rows **one per turn** (`server/service/turn_runner.py::_drain_loop` claims a
single row via `claim_next` and `_execute_single` drives it), so N queued
messages produce N turns and N replies — one answer per user bubble — never one
merged answer. `on_turn_finished` kicks the drain; a HITL-pending session drains
nothing until the resume completion.

Each queued row is manageable from the client (`cancel_queued` / `edit_queued` /
`send_now` frames → `queued_cancelled` / `queued_updated` / `send_now_ack`
`{event, session_id, msg_id, ok}` acks): cancel voids a `QUEUED` row (a
`CLAIMED` one is already inside a turn and is refused), edit rewrites only a
`QUEUED` payload, and `send_now` stamps the row's `priority` to 1 **before**
cancelling the running turn — the cancel-triggered drain then claims the
prioritised row first (`claim_next`'s `ORDER BY priority DESC, created_at ASC`
stays the single ordering rule; the row keeps its real `created_at`).

## Interrupted-Answer Continuation & Message Edit (`server/service/resumable_breakpoint.py`)

Two chat-row actions on the SAME per-session agent socket: **Continue generation** (resume an
interrupted pure-text answer) and **Edit message** (rewrite a sent user message and
re-run that turn). Both are additive WS frames; both fail open with one ack.

**Continue.** The cancel / heartbeat-timeout path already heals the checkpoint
and writes an `[interrupted] {partial}` marker (`interrupt_marker.py`). What was
missing was identity: `_record_resumable_breakpoint` (in `server/service/messages.py`)
stores `StateKey.RESUMABLE_BREAKPOINT` — mem + DB dual-write, like the token
budget counters — as `{marker_id, partial_text, reason, at_turn_id, turn_seq,
is_reasoning_only}`, and ONLY when the write was fresh (`wrote_checkpointer`),
`healed_calls == 0` (a dangling tool call needs a rerun/skip decision this MVP
does not make) and the turn produced visible text or reasoning. `turn_seq` is
the human-message count the marker id was derived from — the validation
fingerprint. `StreamDriver` adds an additive `resumable` boolean to `stopped`
(the cancel path and the WS stop ack) and to `done` (a heartbeat timeout ends
the turn NORMALLY, so the button must not need a `stopped` frame).

A new turn clears the breakpoint: `_GenerateTurn.__init__` (all generation turns,
the queue drain, the auto turn) and `_ResumeTurn.__init__` (HITL resume), gated
by the class flag `_clears_resumable_breakpoint` so `_ContinueTurn` keeps it for
itself. The client's `stopped`/`done` handler cannot rely on `streamingTurn` —
the user's own Stop clears it before any frame arrives — so the `ws:resumable`
handler falls back to the transcript's tail row.

`continue_generation` (WS frame) VALIDATES before streaming: no live task
(`busy`), breakpoint present and still the trailing marker with a matching turn
count (`stale`, which also drops it). Then `_ContinueTurn(_GenerateTurn)` runs
with `_is_continuation = True`: `_prepare` re-validates against the live
transcript, CONSUMES the breakpoint (one shot), rewrites the marker to the clean
partial text through `agent/state_port.py::restore_interrupt_marker` (same id →
`add_messages` upsert; refuses an absent id instead of appending) and picks
`_REASONING_ONLY_PROMPT` from `is_reasoning_only`. The rest is the existing
max-tokens continuation: the injected prompt is a `HumanMessage` tagged
`metadata={"internal": True, "provenance": "continuation"}`, and
`message_persistence._is_persistable` filters that provenance so the prompt
never shows up as a user row (this was pre-existing max-tokens behavior too).
A cancelled continuation writes its own breakpoint through the inherited cancel
hooks (the continuation prompt advances `turn_seq`, so the next marker id
differs). The client sends `continue_generation`, reads the ack
(`ok`/`busy`/`stale` → toast + hide + history reload), appends the chunks to the
interrupted row (stripping the marker prefix locally) and lets `done` reload
history — after which the persisted marker row and the continuation row are two
rows (accepted; MesMemory is append-only).

**Edit.** `edit_message {turn_num, new_text, msg_id, row_id?}` is refused while
`detect_state(session_id).busy` (a live turn or a pending approval owns the
transcript). Only the NEWEST user message is editable: the client's pencil
(`canEditMessage`) requires the row to be the last USER-role row in the loaded
transcript (internal carriers such as workspace notices / subagent completions
are `role=human` with a non-`user` origin and neither qualify nor end the
search), and the server refuses anything else with `not_latest`
(`context_engine.store.core.get_max_user_turn_num` = `MAX(turn_num)` over
user-origin human rows). An older edit has no rollback boundary for the turns it
would discard, so the limitation is semantic, not cosmetic.
`context_engine.store.core.find_user_turn_cut` maps the clicked row to
`(ordinal, cut_turn_num)`: `origin = 'user'` human rows only, so the ordinal
matches the checkpoint's human count while `cut_turn_num` is the persisted BATCH
number — they are NOT the same thing (`add_messages` starts a new `turn_num` per
persistence batch, so one user turn spans several numbers).
`agent/state_port.py::truncate_messages_after_turn` then removes that ordinal's
human message and everything after it from the live checkpoint through
`RemoveMessage` (the checkpoint is pruned to latest-only, so history rewind is
not available), counting turns over non-`metadata.internal` humans (reminder
blocks / notices belong to the turn that follows them); `-1` = the turn was
compacted away (`compacted`, never a silent partial truncation). That truncation
runs BEFORE any file is touched: it is the only step that can still refuse, and
a refused edit must not leave the workspace reverted.
`store.core.delete_messages_from_turn` hard-deletes `turn_num >= cut` and
re-points `session_leafs` at the previous turn (first turn → leaf cleared), so
the re-run's batch reuses the edited turn's number. The edited text is then
re-submitted through `submit_user_input` with a FRESH `msg_id` (the old one is
tombstoned by the dedupe) — the normal `turn_started`/`chunk`/`done` flow
follows.

The workspace half is `shadow_git.restore_to_turn` (ZCode-style rewind), run in
that window: the edited turn's FLOOR — the chain tip that preceded its first
snapshot, recorded by `_take_snapshot_locked` and persisted per root in
`projects/<hash>.json` — is checked out wholesale, files CREATED during the turn are
deleted (index-vs-target-tree plus untracked, git's own excludes doing the
filtering), and a `post_restore` snapshot re-anchors the chain to the restored
tree (otherwise the re-run's floor would describe the pre-rollback state and a
later edit could resurrect the removed files). No snapshot this turn → no floor
→ `no_checkpoint`, and the edit proceeds unchanged (`rollback_skipped`). Floors
are process-scoped (a boot id guards against turn-number collisions), so an
edit after a restart never rolls back to an older turn. The client truncates
`chatMessages` at that turn, appends an optimistic user/AI pair with the SAME
turn number, and purges the Dexie cache from that turn on
(`clearCachedMessagesFromTurn`) — without that purge the local cache merge
resurrects the deleted rows on the next history load. Edit mode is entered from
the bubble's pencil (the newest persisted user row only), prefills the composer
(`setDraftText`), shows a banner and routes the composer's send to `handleEdit`;
Esc cancels. Ack contract: failures (`busy` / `not_latest` / `compacted` /
`not_found` / `failed`) settle the page and reload history; a skipped rollback
sends `ok: true, rollback_skipped: true` as a WARNING only — the re-run's
frames still follow.

## Chat Selection Quote & Side Session (`ChatBox.vue` / `SideChatPanel.vue`)

Right-clicking a **valid text selection inside one message row** opens a PrimeVue
`ContextMenu` anchored at the pointer. A right-click with no selection (or on a
control) does NOT call `preventDefault`, so the browser's native copy menu still
works.

- **Guard** — `client/app/composables/use-chat-selection.ts::inspectSelection(root)`
  returns `null` for a collapsed/empty selection, more than
  `MAX_SELECTION_CHARS` (8 000) characters, a selection outside the chat list,
  one starting in `button/input/textarea/select/[contenteditable=true]/
  [role=dialog]/[role=menu]/[data-hitl-card]/.p-contextmenu`, or one whose
  common ancestor has no `[data-message-id]` (a selection spanning two rows).
  `ChatBox` adds `data-message-id` / `data-message-role` to each message row;
  `selection-enabled` is false while a HITL card owns the input (the page passes
  `!hitlRequest`), and `allow-side-chat` is false inside the side panel.
- **Add to current session** — `ChatBox` emits `selection-add`; the page calls
  `inputBox.addQuoteChip(text, sourceLabel)` →
  `use-text-selection.ts::insertQuoteChip` inserts an atomic
  `<span contenteditable="false" class="text-quote-chip" data-quote-text="…">`
  (the label is a 40-char preview). `extractTextForSend` now turns that chip into
  a markdown blockquote (`> line` per line) and never leaks the preview; the
  file-mention branch is unchanged and still extracts `@path`.
- **Ask in a side chat** — the SERVER creates the child
  (`POST /sessions/side_chat`, `server/service/side_chat_service.py`) as a
  COMPLETE FORK of the parent agent (NOT a subagent): its first turn is seeded
  with the parent's checkpoint transcript — including tool/browser results that
  never reached the message store — and the parent's per-session settings
  (main model, thinking, custom mapping, search backend, budget cap, agent
  config, project directory + its announced directory/git baselines, access
  mode) are copied. The copied messages carry
  `additional_kwargs["side_chat_context"]`, which `MessagePersistence` filters,
  so the child's visible history holds only its own new turns. The fork is cut
  at the parent's last completed assistant answer, so a dangling tool call (a
  pending HITL approval or an interrupted run) is never replayed into the
  child. Creation is IDEMPOTENT: an optional `client_request_id` in the POST
  body — the same (parent, key) pair answers the SAME child with
  `deduplicated: true` instead of a second complete fork (the client reuses one
  key per parent for 30 s, so a re-click after a lost response cannot duplicate).
  The link lives in `src/data/side_chats.db` (`fork_mode=1`; older text-
  snapshot links keep the bounded fallback) and the child appears in the normal
  session list as an ordinary session (its visible history still starts empty),
  so a closed panel is recoverable by reopening it. `createSideChatSession`
  (`use-side-chat.ts`) also copies the parent's preset binding and locked
  character snapshot into Dexie, caches the child's placeholder meta and
  announces it via `session:created` (so the list row appears immediately; a
  later list refresh replaces it with the server-derived title), then opens a
  session-scoped `sideChat` right-sidebar tab whose payload carries
  `{sessionId, quote, source, parentSessionId, inherited}`. The
  panel reads that payload on mount (no mitt race) and prefills the quote chip.
  `SideChatPanel.vue` reuses the page's lifecycle / draft-persistence / chunk /
  HITL / chat-stream slices over the child's own persistent socket, history and
  approvals; it has a compact question/plan/generic approval card. The child is
  PARENT-SCOPED, not tab-scoped: closing the right-sidebar tab only detaches its
  socket (`detachSideChatSession`) and leaves the session, its checkpoint, its
  model/thinking settings and its Dexie display caches untouched. Only deleting
  the parent destroys it — the server cascade cancels its turn, closes its
  browser page, purges its subagent subtree and every store (messages,
  checkpoint, queue rows, trajectory, writes, session dir), then drops the link.
  The client lists the parent's children first
  (`GET /sessions/side_chat?parent_session_id=…`) so it also clears the Dexie
  caches of side chats whose panels were already closed. `DELETE
  /sessions/side_chat` remains as an explicit purge route (not called by the
  tab's X), and a boot sweep removes links whose parent is gone. A side chat can
  never parent another side chat. The strip's down-arrow button
  (`RecentClosedTabsMenu.vue`, the LEFTMOST control in the tab-strip row) opens
  a two-tab menu (Current session / Global) of recently closed tabs: closing a tab records
  it in `rightSidebar.recentClosed` (per parent session for side chats, per
  active session for other session tabs, all global tabs for every session;
  persisted). Each session group keeps its newest 10 pages and the global group
  its newest 10; older entries are dropped, and a destroyed session's entries
  are forgotten (single or batch delete), so another session never sees them.
  Restoring a side chat reopens the panel on the SAME child session with its
  history, using `prefillQuote: false` so the original quote chip is not
  inserted again. The **Current session** tab group is PER SESSION: every session-scoped tab
  carries its owning `sessionId`, `setActiveSession` (driven by the shell's route
  watch) shows only that session's tabs and restores its last active one — or no
  tab at all — so switching to a new session never displays the previous
  session's tab; GLOBAL tabs remain shared and stay active across switches.
  `forgetSession` drops a deleted session's tabs and recent entries.
- **i18n** — menu and chip labels are `chat.selection.*` (central locales); the
  side panel's HITL copy mirrors `[sid].vue`'s inline `hitl.*` block.

**Branch (`fork_turn_num`).** A branch is the same fork machinery
with its fork point parameterized. `POST /sessions/side_chat` accepts an
optional `fork_turn_num`; the link table stores it, and an older
`side_chats.db` gains the missing columns on first connect (additive
`ALTER TABLE` guarded by a PRAGMA check — the VERY first release lacked
`client_request_id` too, and a file without it 500'd every side-chat request
with "no such column", live-verified; old rows read NULL = the legacy "last
completed answer" point). `create_side_chat` validates it (int >= 1; a bool is
not a turn) and answers it back, dedupe included. The incoming number is the
clicked AI row's PERSISTED `turn_num`, which is a per-BATCH number — one user
turn spans several batches (user=1, tool=2, answer=3) — while the checkpoint
cut counts USER turns; `create_side_chat` therefore translates it with
`context_engine.store.core.find_user_turn_cut` (the message edit's own helper)
BEFORE storing it, and an unresolvable row (compacted away) degrades to the
legacy cut. Storing the raw batch number silently misses the checkpoint and
falls back to the full text snapshot (live-verified: the child then answered
with the parent's SECOND turn too). `_history_up_to_turn` cuts the parent
checkpoint after turn N's last call-less AI answer, counting NON-internal
`HumanMessage`s —
reminder blocks and workspace notices belong to the turn that follows them, so
the count matches the client's `turn_num`. A turn cut off mid-tool has no safe
answer boundary, so the cut stops BEFORE that turn's work instead of replaying
the parent's dangling tool call; a compacted turn yields an empty cut and falls
back to the bounded text snapshot. `fork_turn_num=None` keeps a quote side chat
byte-for-byte. The UI entry is the AI bubble's Fork button (hover, beside copy;
emits the row's turn number) — unlike a quote side chat it opens no panel: the
page creates the child and `router.push`es to it. It is hidden while a turn
streams (the parent checkpoint must be settled) and inside a child session
(`GET /sessions/side_chat/link` once per session load; the server refuses a side
chat parenting another, so a fork cannot be forked). The client's idempotency
key is scoped per CREATION (`sidechat:<parent>[:fork:<turn>]`, 30 s reuse
window), so forking two turns never collapses into one child. The left sidebar
marks branched rows from ONE bulk read (`GET /sessions/side_chat/links`) and the
branch badge navigates back to the parent; a branch child's visible history
starts empty exactly like a side chat's (the inherited transcript is model-only).

## Live-Stream Safety Filter (`agent/middlewares/safety_filter/`)

Three layers, OFF by default (`sherry.jsonc` `safety_filter.*`, read LIVE through an mtime cache — the System Config → Live Safety tab flips them from a switch, so the cache is one `stat` in the steady state). The app ships **no word list**: the rules file (`safety_filter.keyword_file`, inside the workspace) is operator-maintained, because choosing one is a legal decision this project does not make.

- **Rules** (`rules.py`): `{pattern, type: exact|contains|regex, action: block|replace|warn, scope: input|output|both, replacement}`; validated (count / pattern / replacement caps, regex compiles) before writing, compiled with an mtime cache so an edit applies without a restart, and fail-open (a broken file reads as no rules).
- **Input** (`InputSafetyFilter`, `awrap_model_call`): a `block` hit returns `safe_refusal_message` WITHOUT calling the provider; `warn`/`replace` pass through and only notify (the input side never rewrites the user's own text).
- **LLM review** (`LLMModerationMiddleware`, inner to the keyword filter so a keyword block never pays for it): needs ALL THREE of the master switch, a non-`off` strategy (`on_keyword_hit` / `always`) and a model name — `safety_filter.llm_moderation_model` EMPTY keeps the review off whatever the strategy says, and the tab's switch is disabled until one is typed. The call reuses the auxiliary family's provider/credentials with the name overridden (`build_auxiliary_llm(model_name=…)`). Its failure policy follows the strategy: `always` fails CLOSED — a timeout (20 s), request failure or unparseable verdict blocks the turn with the safe refusal — while `on_keyword_hit` fails OPEN, because the keyword layer already produced a verdict.
- **Output** (`OutputSafetyFilter`, `aafter_model`): registered between `LLMRetry` and `Summarization`, so the reverse `after_model` chain runs it BEFORE `MessagePersistence` stores the row — `block` replaces the whole answer, `replace` substitutes the hit, `warn` only reports; the row is upserted with the same message id.
- **Streaming** (`stream_guard.py::StreamTextGuard`): holds the last `stream_buffer_window` (20) characters and releases ONLY scanned text. A `block` anywhere in the buffer latches (buffered text dropped, the replacement notice emitted once), a `replace` ending inside the releasable prefix is substituted, one the release point would cut in half holds the release back. A pattern longer than the window can only complete in the tail, so at most `len(match) - 1` characters can be visible before the end-of-stream flush cuts. A streamed answer therefore never reaches `OutputSafetyFilter` — the guard scrubs chunks before they become frames, so the client and the persisted row agree (`StreamTurn._safety_guard`, re-armed per phase).
- **Surface**: `GET|PUT /safety-filter/rules`, `POST /safety-filter/test`, `GET /safety-filter/log` (`server/trigger/http/safety_filter.py`); switches/model ride `PUT /sherry-config`. Every decision records one bounded per-session event and pushes a `safety_filter` WS frame; the client toasts it (block = error level). Tests: `tests/agent/middlewares/safety_filter/` + `SafetyFilterPanel.integration.test.ts`.

## First-Run Onboarding (`OnboardingDialog.vue` / `use-app-flags.ts`)

A four-step tour (welcome → preset → core controls → ready) shown once per INSTALL, not once per visit: the shell checks `onboarding_completed` at boot and the tour writes it on BOTH exits (Get started and Skip). The flag lives in Dexie (`appFlags`, schema v6, via the `readAppFlag`/`writeAppFlag` wrappers) with a **localStorage mirror** that is read FIRST — a browser whose IndexedDB is blocked (hardened profile, private mode) would otherwise resurrect the tour on every entry, which is exactly the failure the mirror prevents; a failed write to either store never throws.

`createSessionFromPreset` (`persona-catalog.ts`) is the ONE session-creation orchestration the tour and `NewSessionPresetDialog.confirm()` share (apply preset → bind preset → character snapshot → placeholder meta → `session:created` → `localePath('/home/<sid>')`); the caller injects `ensureCharacter` (the page's helper) so the catalogue module never imports a component. Skip records the flag and opens the ordinary preset dialog (the previous first-run behavior); a failed Get started keeps the dialog open, shows the error and leaves the flag UNSET so the tour returns next boot. The dialog is not mask/Esc dismissable (no stray click can silently drop the user into an empty UI).

## Desktop Window Frame (`TitleBar.vue` / `common/titlebar.ts`)

The Tauri shell runs undecorated (`decorations:false` in `tauri.conf.json`, with start-dragging/minimize/maximize/close window permissions in `capabilities/default.json`). ONE `TitleBar.vue` is mounted in `layouts/default.vue` at `z-60`, height 36 px: its left edge is the sidebar width only on `/home` with the left sidebar expanded and the right sidebar not maximized, otherwise 0. The middle+right content gets a matching `padding-top` (persisted in `content-shell`), the left sidebar stays full height, the right sidebar's maximized overlay starts at `top:36px`, and the floating-window slot/clamp/anchors plus the input-only pill stay below the bar. The Web build renders no titlebar and uses zero inset. The drag region is EMPTY (no title text). On Windows/Linux the three controls render inline 10x10 SVG glyphs (line / square / two overlapping squares / X) with `stroke="currentColor"`, matching the OS titlebar; macOS keeps the PrimeIcons traffic-light path. The close button calls the SAME Rust `CloseRequested` → `close_ack` → `CloseToTrayDialog` flow as the OS button; minimize/maximize use the Tauri window plugin.

## Composer Input Triggers (`inputBox.vue` / `use-input-trigger.ts`)

The composer keeps its contenteditable + atomic-chip architecture. `$` opens the skill picker (`GET /skills`, filtered to `active !== false` and non-`subagent_only`), `/` opens the command picker (custom Markdown commands from `GET /commands?session_id=…` plus the existing command registry), and the `+` button opens ONE menu: image / audio / video upload (the old toolbar `MediaMenu` was removed, merged here), a generic OS file picker (hidden `<input type="file" multiple>`, files ride the existing base64 `selectedImages` pipeline), then the skill / command pickers. The left file tree is still reachable from the sidebar's Files nav icon and from `@` mentions; the `+` menu no longer switches the sidebar. `use-input-trigger.ts` detects a trigger only at the start of the input or after whitespace (with `¥`/`￥` normalized to `$`), skips pasted `<pre>`/`<code>`, and filters by prefix/substring/description. A selected skill inserts a `skill-mention-chip`; `extractTextForSend` emits `$name` and the stable `## Skill References` prompt block tells the agent to `skill_view` it. A custom command with `argument-hint` collects its arguments in the panel, then inserts a `command-mention-chip` whose `data-command-body` carries the expanded template (`$ARGUMENTS` substituted); built-ins execute their registry handler and insert nothing. No shell expansion. Tests: `use-input-trigger.test.ts`, the composer integration suite, and `tests/server/service/test_custom_commands_service.py`.

## Keyboard Shortcuts (`use-shortcuts.ts` / `client/app/plugins/shortcuts.ts` / `ShortcutSettingsSection.vue`)

One binding table (`SHORTCUT_BINDINGS`) declares every chord with its built-in default; the EFFECTIVE chord is `overrides[id] ?? default`, so a rebind needs no re-registration. Two scopes with different owners:

- **composer** (`send-message` Enter, `history-prev`/`history-next` ↑/↓, `cancel-input` Esc): `inputBox.vue` carries ONE `@keydown.stop="onComposerKeydown"` and matches with `matchesBinding(event, id)` — the compile-time `.enter/.up/.down/.escape` modifiers are gone. A matching chord is `preventDefault`ed and dispatched; everything else FALLS THROUGH, which is what keeps Shift+Enter's native newline and typing intact (`@keydown.stop` without `.prevent`). The defaults reproduce the old modifiers byte-for-byte.
- **global / navigation** (`command-palette` Ctrl+K, `find-in-conversation` Ctrl+Shift+F, `new-session` Ctrl+N, `toggle-sidebar` Ctrl+B): ONE document listener installed by `client/app/plugins/shortcuts.ts`, which also loads the overrides at boot. Each owner registers its ACTION with `registerGlobalHandler(id, fn)` — the shell owns palette/new-session/toggle-sidebar, a session page owns find-in-conversation (registered on activation, released on deactivation; the registry is last-writer-wins, and `unregisterGlobalHandler(id, fn)` only removes a handler its caller still owns, so a cached page cannot unhook the visible one).

`ctrl` means the platform PRIMARY modifier: `comboFromEvent` folds Cmd into it, so one table serves macOS and Windows/Linux, and `formatCombo` renders ⌘⇧F vs Ctrl+Shift+F (the send button's tooltip is built from it, so it follows a rebind). Overrides persist in Dexie (`shortcuts` table, schema v5) as `{id, keys}` JSON; deleting the row restores the default.

The UI is the **Shortcuts tab of Menu → System Config** (`ShortcutSettingsSection.vue`, appended LAST in `ConfigPanel.vue`; the panel now drives tabs by `TAB_ORDER` VALUE instead of hard-coded indices, so the memory-settings tab could move out to the memory panel, and it saves on its own like the language tab). Capture runs as a WINDOW CAPTURE-PHASE listener with `stopImmediatePropagation`, so the chord being recorded never reaches the app's dispatcher (recording Ctrl+K must not open the palette); Esc cancels the capture, a bare modifier is ignored, a chord another binding already owns is refused (red "Conflicts with X, not saved") and the row stays in capture.

Not migrated on purpose: component-local `@keydown` on list items / overlays (they are internal UI interactions, not user-rebindable commands) and `BrowserPanel`'s CDP key forwarding.

## In-Conversation Search (`use-conversation-find.ts` / `ConversationFindBar.vue`)

Ctrl/Cmd+Shift+F opens a floating find bar over the chat. It searches the LOADED transcript (`chatMessages`), never the DOM: a turn's tool cards and intermediate text sit folded behind the final answer, and virtual rows outside the window are not mounted at all, so the in-memory list is the only complete view of what the reader can reach. Matching is plain case-insensitive substring per message with one entry per OCCURRENCE (a message may hold several), stepping wraps at both ends, and a query with no hits reads `0/0` with a red box and disabled arrows — an empty query cannot throw. The scan is debounced 300 ms in ChatBox, not in the bar: the bar's input must stay instant while the walk is O(N) over up to `MAX_LOADED_ROWS` (400) rows.

- The bar (`components/chat/ConversationFindBar.vue`) is a controlled view: query, matches and index belong to `useConversationFind`; the bar owns only its draft string and focuses/selects itself on open. It is absolutely positioned over the list so opening it never re-flows a single virtual row.
- The PAGE owns the gesture (`index/[sid].vue::onFindKeydown`, window listener): every KeepAlive-cached session keeps a ChatBox mounted, so a per-instance listener would open a bar in a session the reader cannot see — the handler answers only while the page's `isActive` is true. ChatBox exposes `openFind()`; Enter/Shift+Enter and the arrows step, Esc closes and forgets the query.
- A jump (`revealMessage`) does what `scrollToMessage` already did (scroll the row in, ring it for 2.4 s) plus two things it needed: it expands the target turn's FOLD (`expandedTurnHistory.add(fold.key)` — otherwise a match in folded history would be ringed on a row the fold hides) and it expands the target tool card. The ring is drawn on the message BUBBLE as well (`ring-2 ring-theme-main/50`): `focusedMessageId` used to have a visible effect on tool cards only, so a text match in an answer would have landed with no marker at all.
- A match in a row the memory cap already RELEASED is not in `chatMessages` any more: `jumpToMatch` therefore asks the page for `resetExhausted()` + `loadOlderHistory()` once and retries; no row growth ⇒ give up (the occurrence no longer exists anywhere the reader can scroll to).
- Labels are the central `chatFind.*` keys (four languages). Deliberately NOT done: regex, cross-session search, searching tool args/results, and the plan's advanced full-text `<mark>` highlighting (markdown output makes DOM text-node mapping non-trivial) — the MVP marks the current match by the ring alone.

## Floating Conversation Column (`index.vue` / `common/floating-window.ts` / `stores/chat-float.ts`)

The middle column can leave the shell's flex row and become a draggable window (ZCode's side-pane full-view float applied to the conversation). Entry is the toolbar button IMMEDIATELY RIGHT of the collapse-left button, shown only at viewport ≥ 640px; the same button toggles back, and the window's own header carries an explicit Restore button. While the window is out, BOTH sidebar collapse buttons (left and right) are hidden — the window owns its restore control; Ctrl+B still closes it and collapses the left column.

- **Three presentations**: `docked` / `floating` / `input-only` (plus the existing `hidden` column state). `chatFloat` (`floating` + `anchor` + user `width`/`height` + `collapsed`, persisted to localStorage) is the only state; the middle column binds `data-presentation`, class `fixed` vs `relative` (never both — same-specificity Tailwind utilities) and `minWidth: 0` while floating (the 35% viewport floor would otherwise win over the computed width).
- **Single instance**: the same middle-column DOM and the KeepAlive'd session page relocate, never remount — draft, scroll, streaming turn and HITL survive. No Teleport (moving scrollable DOM resets the scroll position).
- **Geometry** (`common/floating-window.ts`, pure functions): the default size is 45% × 78% of the shell clamped to 480–760 × 420–820; a user-resized size uses the wider drag band 360–1200 × 260–900, always clamped to the slot; 16px margin, 9 anchors (default `center`); drag threshold 4px; drag positions coalesce through one rAF into a `shallowRef`; release snaps to the nearest anchor. The anchor and the size are stored; a resize also keeps a transient top-left (it wins over the anchor until the next header drag).
- **Edge resize**: three thin grips — left/right change the width (the opposite edge stays put), the bottom changes the height. The collapsed toggle-state is separate from the size.
- **Input-only bar**: dragging the bottom edge below the 260px expanded minimum snaps to the input-only presentation — the window height becomes the measured composer dock (`[data-test="chat-composer-dock"]` in `[sid].vue`, which wraps the attachment previews, HITL/edit banners and the input box), the float header AND the shell toolbar unmount, and the composer's bottom stays where it was. The normal window's header carries a one-click Collapse to input bar button (next to Restore), and a visible Expand conversation pill just above the bar is the way back (bottom-anchored, restoring the stored/default height). Width/height/collapsed persist across reloads; docking resets `collapsed` so the next open is the normal window.
- **Side columns**: the right column absorbs the middle column's freed width whenever it is EXPANDED; the left column keeps its stored width (only a left column with no right column beside it grows into the space; neither expanded → nothing grows; a maximized right panel counts as unexpanded). `extraWidth` props add it to the rendered width only — no store is written, so docking restores both columns exactly. A side's resize grip hides while it carries a share.
- **Auto-collapse** is suspended while floating (`useAutoCollapse`'s `isSuspended`); docking calls its returned `measure()` after the layout settles (the resize path was paused).
- **Right sidebar maximize linkage**: maximising auto-floats the conversation. At the moment it expands, capture `{leftExpanded, middleFloating}` BEFORE floating; on restore keep floating only when the left was expanded AND the conversation was already floating, otherwise dock. The snapshot is transient (not persisted); a boot with a persisted `maximized` uses the boot state as the snapshot, and the maximize path calls `expand()` so a persisted collapsed flag cannot leave an empty overlay with no restore button.
- **Clipping**: the floating root must NOT use `overflow-hidden` — the composer toolbar's upward `ToolbarPopover` panels (`absolute z-50`) would be cut; rounded corners come from the root background plus the header. The chat's own scroller keeps its own overflow.
- **Stacking**: the window sits at `z-50`, ABOVE the right sidebar's maximized overlay (`z-40`), so it stays visible while that panel covers the shell. Its own toolbar popovers (`z-50`) are inside the window's stacking context; PrimeVue dialogs/menus are teleported to the body and stay above both.
- A boot with `floating` persisted restores the window; the maximize watcher's restore branch ignores its initial `false` (no snapshot), or every reload would dock it.

## Voice Input (`use-voice-input.ts` / `server/service/audio_transcribe_service.py`)

The composer's mic button (`inputBox.vue`, in the `sendActions` cluster) records,
transcribes and inserts the text at the caret — the whole flow lives inside
`inputBox.vue` (`insertVoiceText`, exposed beside `addQuoteChip`), so `[sid].vue`
and `SideChatPanel.vue` get it without wiring. **Capture** is `MediaRecorder`
(mime picked from an `isTypeSupported` chain: webm/opus → ogg/opus → mp4) with a
300 s auto-stop cap and a `<0.3 s` refuse; the blob is then decoded by the SAME
browser that recorded it (`AudioContext.decodeAudioData`) and re-encoded to a
16 kHz mono PCM16 WAV (`encodeWavPcm16` / `resampleLinear` / `mixdownToMono`).
The WAV detour is deliberate: the STT daemon's decode chain (soundfile →
audioread) cannot read webm/opus and the packaged backend ships no ffmpeg,
while a browser always decodes its own container — the server keeps zero
decode dependencies. **Transport** is one gateway proxy over the local FunASR
SenseVoice daemon (`skills/builtin/core/speech_to_text/scripts/server.py`,
`127.0.0.1:9011`, file-path contract, no CORS/auth — unreachable from a
browser): `POST /audio/transcribe` parks the upload under `TEMP_DIR`, drives
the daemon through the skill client's public aliases (`daemon_alive` /
`spawn_daemon` — one spawn implementation, one `.stt_daemon.pid`), and unlinks
the file; `GET /audio/transcribe/status` reports
`{model_dir_present, daemon_ready}`. **Availability is the weights**:
`MODELS_DIR/STT_model/model_weight` on disk gates RECORDING (there is no
auto-download and the `.env` `STT_*` keys have no consumers), while
`daemon_ready: false` is just "cold" — the daemon spawns on first use, so the
route answers a cold start with `503 {warming: true}` (the client retries for
~60 s) and a missing deployment with `503 {unavailable: true}`. `null`
availability (backend unreachable) keeps the button clickable so the first
attempt surfaces the real error. An UNCONFIGURED mic stays clickable too — a
disabled button cannot speak — so the click toasts `chatInput.voiceUnavailable`
and no recording starts; the tooltip carries the same text. Insertion failures
never touch the box's content; `chatInput.voice*` keys cover the four languages.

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

## Fleet (`fleet/`) — process and container backends

One Sherry process per tenant; several accounts may share it. `python -m fleet serve` is the Ingress
(`SHERRY_INGRESS_PORT`, default 8081); it owns the browser session, the central
`fleet.db` (`users`/`refresh_tokens`/`cells`/`cell_processes`) and every cell
process. Cells bind 127.0.0.1 only and receive a per-cell
`SHERRY_GATEWAY_TOKEN`; the Ingress strips the browser's cookie/origin and adds
that token on every proxied request (and a loopback `/auth/ws-ticket` for
sockets), so a cell's `/auth/token` never reaches the browser. The SPA's
`/auth/*` contract is served by the Ingress: `status` carries the four
cell-shaped flags plus `username_required`, login takes `{username,password}`
and returns `expires_in`, `/auth/me` heals an expired access cookie from the
refresh cookie, and `/auth/account` changes a password while enable/disable
stays administrator-only. Failed logins are limited per `(client, username)`;
`SHERRY_INGRESS_TLS_CERT`/`_KEY` make the Ingress terminate TLS and mark the
cookies `Secure`.

Users are many-to-many with tenants through `user_tenants(user_id, tenant_id,
role, is_default)`; `users.tenant_id` stays as the legacy/default column. Two
accounts on one tenant share that cell's sessions, memory, skills and project
directory (the openclaw trust-domain model) while their credentials remain
independent; one account may belong to several cells. `init()` rebuilds a
legacy `users` table whose `tenant_id` was `UNIQUE` once, then backfills the
memberships. Login selects the default membership and sets the HttpOnly
`sherry_tenant` cookie beside the auth cookies; `GET /auth/tenants` lists every
membership with `role`/`is_default`/`cell_status`, `POST /auth/tenant` validates
the requested id against the live table and rewrites the cookie, and the proxy
plus WebSocket router re-check the membership on every request (a revoked cell
stops working immediately; a stale cookie falls back to the default). A user
with no membership gets `no_tenant`. Admin CLI: `user-tenant-add`,
`user-tenants`, `user-tenant-remove`; the web shell's `TenantSwitcher` appears
only above one membership and reloads the SPA after a switch.

Cells: `create` builds `<fleet_root>/<tenant>/{workspace,logs,sherry.jsonc}` and
allocates 20100-20299 under an in-process lock plus a fleet-root `flock` (the
pick→register window is a race otherwise); `start` spawns detached with
`SHERRY_HOME`/`SHERRY_PROJECT_DIR`/`API_PORT`/`PUBLIC_BASE_URL`, waits for
`/health`, and applies `SHERRY_FLEET_CELL_MEMORY_MB`/`_NOFILE` through an
`exec` ulimit wrapper (CPU quota stays a cgroup/systemd concern). `stop` only
signals a PID whose environ still names the cell's `SHERRY_HOME` and reaps it;
the Ingress's supervision loop restarts a running cell whose process vanished
or whose `/health` failed three consecutive probes.
Logs copy-truncate at `SHERRY_FLEET_LOG_MAX_BYTES` (safe for the running
O_APPEND fd) on start and on every supervisor tick. `backup` uses
`sqlite3.Connection.backup()` per DB and skips `logs/`+WAL; `restore` stages
the tree and keeps the previous one as `.pre-restore`; `backup-db` covers
`fleet.db`. The SPA fallback serves `200.html`/`index.html` for every
HTML navigation (`/login` included — the shell is public and holds no data)
while API requests stay gated; a browser-supplied `token`/`ticket` header or WS
query is stripped before the Ingress injects its own.

Shared daemons: `python -m fleet daemons-start` owns the host's single
embed/reranker/local-chat/vision processes under `<fleet_root>/daemons`; cells
run with `SHERRY_DAEMON_CLIENT_ONLY=1` and `SHERRY_DAEMON_HOME` so they connect
but never spawn or atexit-kill one. Local-chat/vision need explicit
`SHERRY_FLEET_AUXILIARY_MODEL_PATH` / `SHERRY_FLEET_VISION_MODEL_PATH` (+
`_MMPROJ_PATH`) and get `SHERRY_LOCAL_LLM_DAEMON_PORT` from their spec.

**Container backend** (`fleet/container.py` + `fleet/container_manager.py`;
`create --backend container --image <tag>`): the same tenant tree and Ingress
route, wrapped in one Docker/Podman container per tenant — `--init`,
`--cap-drop=ALL`, `--security-opt no-new-privileges`, `--memory`/`--cpus`/
`--pids-limit` from `SHERRY_FLEET_CONTAINER_MEMORY`/`_CPUS`/`_PIDS`,
`--volume <cell>:/app/data`, `--add-host host.docker.internal:host-gateway`, and
`sherry.fleet.{managed,tenant,attempt,image}` labels. The inputs ride a 0600 env
file (`SHERRY_HOME=/app/data`, `API_PORT`, the gateway token,
`SHERRY_AUTH_ENABLED=false`, `PUBLIC_BASE_URL`, `LOCAL_DAEMON_HOST`) that is
deleted as soon as `create` consumes it. `cells.runtime/image/container_name`
(added by an in-place `ALTER TABLE` migration) decide which manager a later
command uses, and every lifecycle command resolves the backend from that column
instead of asking again. Readiness is `/health` PLUS the attempt label, so a
container the engine restarted under an old attempt cannot answer for the new
one. `SHERRY_FLEET_CONTAINER_NETWORK=publish` (the Linux/macOS default) gives
each tenant its own bridge and a `127.0.0.1:<port>` binding; `host` shares the
runtime's namespace and is what `auto` picks on a Windows host, because the
WSL2 kernel ships without nftables and netavark cannot apply the publish rules.
A cell that restores an ENABLED login would answer 401 to every Ingress request
(the peer is the bridge gateway, not loopback), so `start` checks
`/auth/status` and flips `auth_settings.enabled` at rest in the cell's
`src/data/auth.db` (the 2 s state cache is given time to expire), failing loudly
when the login survives. `upgrade` recreates against the same data tree and
rolls back to the previous image when the new one fails its probe; `doctor`
audits existence/state, the capability drop (podman reports the expanded set,
docker reports `ALL` — the check is the engine-invariant core subset),
`no-new-privileges`, the three limits, the labels, the publish binding or host
mode, a single-container network, the 0700 data directory and `/health`.

Docs: `wiki/fleet/` (four languages). Tests: `tests/fleet/` (store, ingress,
manager, daemons, TLS, a real spawned-cell end-to-end, a recording fake runtime
for the container backend, and an opt-in real-engine `create` smoke test gated
by `SHERRY_FLEET_CONTAINER_E2E=1`).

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

## Packaged Desktop App (Tauri) (`client/src-tauri/`)

A release is ONE UNIFIED installer (packing-plan, Electron-style): `pnpm tauri
build` (client/) bundles the static SPA, the Rust shell AND the CPU backend tree
(`bundle.resources = ["sherry-backend/"]`, built by `packaging/build_backend.py`
on the same runner immediately before the bundle) — first launch runs with zero
downloads. There is no separate backend archive and no first-run backend
download fallback. `packaging/build_cuda_pack.py` still produces the optional
Linux-only CUDA pack asset the user opts into from the model settings tab.
`.github/workflows/desktop-build.yml` builds the unified installer on
ubuntu/windows/macos (artifacts for a push to `main`, a GitHub Release for a
`v*` tag); each matrix leg builds its own backend inside the Tauri job.

Versioning: bump once on `dev` (`cd client && pnpm version:set X.Y.Z`); `main` is
a squash snapshot and is never bumped. A release takes its version from the tag:
`desktop-build.yml` verifies the tag matches the committed version and stamps it
into `tauri.conf.json` / `Cargo.toml` / `Cargo.lock` before building, so a tag
without the matching `dev` bump fails. See `VERSIONING.md`.

Release hygiene is a build gate: `packaging/check_release.py` rejects the repo's
`tests/`, `evals/` and `wiki/` trees (plus frontend `*.test.*` / `*.spec.*`
files) in BOTH halves, and `build_backend.py` runs the backend half itself after
freezing. `.dockerignore` applies the same boundary
to the server image. The wiki/wiki trees are also outside the pre-commit hooks
and the code CI jobs (docs parity/link gates run in their own job); see
`.github/workflows/ci.yml`.

- **Frontend**: `nuxt generate` (`pnpm build:desktop`) writes `.output/public`
  — the `frontendDist` a bundled app can serve from disk (the `nuxt build`
  output needs a Nitro server and is NOT it).
- **Backend build**: `packaging/build_backend.py` runs PyInstaller **onedir**
  into `client/src-tauri/sherry-backend/` (per-OS; PyInstaller cannot
  cross-compile) and writes the `VERSION` marker (the `tauri.conf.json` version —
  what `package_info()` reports and the value the shell compares). The entry
  (`packaging/backend_entry.py`) imports `server.__main__` STATICALLY and calls
  its `main()` — a `runpy.run_module` is invisible to the freezer, which is how
  the first build shipped without the `server` package at all. The Linux matrix
  leg swaps PyPI's CUDA-pulling `torch` for PyTorch's CPU-only wheel (~5 GiB
  saved — the difference between fitting the release asset cap and not);
  macOS/Windows wheels are already CPU-only.
- **Which backend runs**: only the BUNDLED tree. `services/backend_bundle.rs`
  requires `resource_dir()/sherry-backend/sherry-backend` AND a `VERSION` equal
  to this build's before the shell spawns it; a missing or mismatched tree is
  logged as a broken install and there is no runtime download UI or fallback.
  A dev build (`pnpm tauri dev`, a plain `cargo build`) neither ships nor starts
  a frozen backend, and spawns `python -m server` from the checkout when
  `EMA_AUTO_START_BACKEND` asks for it.
- **Window lifecycle**: the notification-area entry sets its icon from
  `app.default_window_icon()` (tauri.conf.json's `icon` array only feeds the
  window / executable; the packaged tree ships no `icons/` folder). The main
  window's close button never ends the process by default: the Rust
  `CloseRequested` handler calls `api.prevent_close()`, bumps `CLOSE_TICKET`,
  emits `close-requested` and hides the window after 1.5 s ONLY if the frontend
  has not `close_ack`ed (the ack runs as soon as its listener fires, BEFORE the
  prompt, so the fallback cannot hide an open dialog). `CloseToTrayDialog`
  applies the remembered `closeAction` app flag — `tray` hides, `exit` calls
  `quit_app` (sets `EXPLICIT_QUIT`, lets the close through; the `RunEvent::Exit`
  hook stops the backend), anything else prompts with a "don't ask again"
  checkbox. The same flag is editable under System Config → Desktop
  (`DesktopSettingsSection.vue`, appended LAST — the panel's footer guard is
  keyed by tab index, so tab 7 joins the exclusion list). The frontend's
  `getCurrentWindow().hide()` is an IPC command, so
  `capabilities/default.json` explicitly grants `core:window:allow-hide`;
  `core:default` alone only covers read-only window introspection and left the
  X button doing nothing on a tray action.
- **First-run files**: the writable home seeds `sherry.jsonc` / `.models` /
  `.network` / `.env` at import (`config/_home.py` resolves `--sherry-home`,
  then `SHERRY_HOME`, then the code root for all four consumers). Shipped
  TEMPLATES are located through `resolve_code_root()`: PyInstaller onedir puts
  them under `sys._MEIPASS` (`_internal`), not under a frozen module's synthetic
  `__file__`; a missing template now logs a warning instead of silently
  skipping the seed. The read handlers answer a structured 503 when a file is
  missing/unreadable and the sherry WRITE path re-seeds before saving (a
  first-run App Config save used to 500). The workspace roots are created on
  the WRITE path too — `FileStore.write_files` runs the store's pre-read hook
  and `_write_one` mkdirs its parent — so the packaged app's first persona
  write cannot fail with `FileNotFoundError` (which the onboarding/preset
  dialogs then rendered as `[object Object]`; both now use `describeError`,
  which prefers a Tauri error object's `message`/`code` over `String(obj)`).
- **Frozen channel dependencies**: a PyInstaller process has no venv and cannot
  run `uv pip install`; `channels/deps.install_requirements` and
  `channels/registry._ensure_deps` short-circuit in frozen mode, and
  `plugins/channels/qq` treats the SDK as bundled (`botpy` is in
  `packaging/build_backend.py::COLLECT_ALL` and in the project dependencies).
  A build that nevertheless omits it logs one INFO (“QQ channel disabled in
  packaged build”), not a per-start install storm.
- **HTTP client-input boundary**: the desktop route probe found five handlers
  leaking deliberate client errors into the generic 500 funnel. `GET /media`
  (missing/unsafe parameters, missing file), `GET /get_history_by_turn_page`
  (missing/non-integer page fields), `GET /get_pending_interrupt` (missing
  session), `DELETE /sessions` (missing JSON/body/session) and
  `DELETE /memory/entries/:entry_id` (non-integer id) now answer the shared
  `bad_request`/`not_found` responses (400/404) instead of 500.
- **Optional CUDA pack** (Linux only): `services/cuda_detect.rs` probes
  `nvidia-smi` / the kernel-module record and gates the model settings tab's
  card (`cuda_support` command; `CudaPackCard.vue` + `use-cuda-pack.ts` +
  four-locale `config.cuda.*` copy). The opt-in download
  (`cuda_pack_downloader.rs`, events `cuda-pack-download-*`) resumes via HTTP
  Range (206 continues, 200 restarts, 416 resets an over-long tmp), installs
  into `<app_home>/sherry-cuda-pack/` with the same staging + swap, and its
  `VERSION` records the backend version it was built from (one pipeline builds
  both — a matching backend version transitively pins the torch ABI). At every
  packaged start the process manager re-checks pack vs backend versions and, on
  a match, joins the pack's `*.so` directories to the loader via
  `ld-linux --library-path` (probed loader path, NOT `LD_LIBRARY_PATH`); the
  `restart_backend` command makes a fresh download take effect (torch resolves
  the CUDA libraries at import). A pack never touches the env, and an
  uninstall falls back to CPU on the next start.
- **Never symlink the backend tree**: `tauri-build`'s build-time resource copy
  (the `bundle.resources` entry the unified installer restored) uses
  `std::fs::copy`, which truncates the destination before reading the source —
  a `target/release/sherry-backend` symlink pointing back at the source made
  that copy empty every file (observed: 7,634 zero-byte files in one build).
  `packaging/build_backend.py` removes a leftover symlink of that name before
  building, which is what makes the resource entry safe again.
- **The app home is the writable root** (`config/path.py`): the shell passes
  `--sherry-home <OS app-data dir>` on the backend's command line (the
  `SHERRY_HOME` env var remains a transitional fallback), and every writable
  path derives from it — `src/`,
  `workspace/` (sessions, memory), `temp/`, `logs/`, `models/`, `.codeintel/`,
  `.env`, `.models` / `.network` (gitignored; seeded from their templates),
  `sherry.jsonc`, and the WRITABLE half of the skills tree
  (`USER_SKILLS_DIR`, i.e. `auto/` + `plugins/`, with the loader scanning both
  it and the shipped `skills/builtin`). The backend's writable data lives there;
  the bundled code tree stays read-only and is replaced by updates. Unset (a
  checkout, a server, CI) every
  path stays exactly where it was, so nothing changes for existing installs; a
  first run seeds `.env` (from the tracked file) / `.models` / `.network` (from
  their `.example` templates) and `sherry.jsonc`. Locations
  reported to the UI keep the CHECKOUT shape (`./skills/auto/…`) whichever home
  they live in (`app_relative` / `resolve_app_path` map between the two).
- **First run without a model**: the boot's 200K token gate aborts a SERVER,
  but the packaged shell passes the bare `--sherry-desktop` flag (packaged
  only; `SHERRY_DESKTOP=1` is the transitional env fallback), which lets an
  UNCONFIGURED desktop app serve anyway, so the window can open and Model Config
  can write the files; a CONFIGURED-but-invalid value still aborts. The
  backend must be restarted (relaunch the app) after configuring — the runtime
  reads the file at boot.

## MCP Servers (`agent/tools/mcp_plugin.py`)

MCP servers come from TWO layers merged by name (user overrides bundled):
the read-only bundled defaults (`plugins/mcp_server/config.json`, shipped in
the installer) and the user drop folder `APP_HOME/mcp_servers/` — the ONE
writable place a user adds MCP servers in a unified install (`plugins/` is
read-only there; the folder is seeded with a README on first boot of a
desktop home, never in a checkout). Two drop shapes are scanned: a flat
`<name>.json` (the file IS the server spec) and a self-contained
`<name>/config.json` directory whose `$here/` resolves to the directory
itself, so `server.py` travels beside its config; the bundled file's
`$here/` keeps resolving to `plugins/mcp_server/` (legacy behavior). Every
entry parses in ISOLATION — a bad JSON file shows as a ⚠ entry in
`GET /mcp/servers` (`server/service/mcp_service.py`, the extend panel's MCP
tab renders it) and is skipped by the loader instead of failing the load;
noise (non-JSON files, directories without a config) never appears.
`build_mcp_tools()` connects one `MultiServerMCPClient` PER server, so a
dead server costs only its own tools, and the tool names
(`mcp__<server>__<tool>`) still file under the catalog's `mcp` group
unchanged. A config change takes effect on the next backend restart (the
agent graph holds the tool list; the extend panel's restart button rides
the same `restart_backend` command the CUDA pack uses). Only drop trusted
MCP servers — their commands run on this machine.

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
  calls `taskflow(action="plan")` / `taskflow(action="replan")` / `step_judge` / `taskflow(action="finish")`
  (temperature 0). Non-taskflow callers stay on auxiliary: the subagent
  completion judge, the spawn/steer branches and the skill review.
- `COMPRESSION_LLM_*` — the summarization middleware's own model: the LLM
  summary (`_create_summary` / `_acreate_summary`). It does NOT serve memory
  review (the MAIN model, cache-warm by design) or the skill review (the
  auxiliary model).
- `EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `REVIEWER_LLM_*` / `LIBRARIAN_LLM_*` —
  one family per functional subagent role. A CONFIGURED family (provider or
  api_base, or `MODEL_LOCAL=true`) serves every child of that role and outranks
  the role's `model_tier`; an EMPTY family changes nothing — the shipped role
  definitions declare `model_tier: auxiliary`, so an untouched deployment is
  byte-for-byte unchanged. `build_role_llm(role)`'s own fallback is MAIN
  (matching the per-role documentation), but the spawn resolver reaches it only
  when `role_llm_configured(role)` is true; `general` has no family.
  `_RoleFamilyResolver` sits after the session per-role profile and the named
  model override, before the tier/depth resolvers, and the output-cap resolver
  (`output_caps.resolve_child_max_output_tokens`) plus the structured-output
  identity (`_child_model_identity`) mirror that precedence — a configured
  family's `MAX_OUTPUT_TOKEN` drives the result-text caps and its
  `(provider, model)` keys the persisted degradation rung. The selected source
  (`role_profile` / `model_override` / `role_family` / `tier_main` /
  `tier_auxiliary` / `depth_main` / `depth_auxiliary`) is logged at spawn and
  recorded as one `subagent_model` trajectory event, and
  `GET /sherry-config/model-roles` answers every judge/role's
  `{family, configured, local, source, effective_provider, effective_model,
  max_output_tokens}` for the panel's inheritance labels. StepJudge stays on
  `TASKFLOW_LLM_*`; the completion judge reuses `AUXILIARY_LLM_*` (no CJ_LLM
  family) — making those two a different family from the executor is the
  heterogeneous-judge setup, and the Model Config tab says so.

Both are built by `models/LLMs/family_llm.py::build_family_llm` (exposed as
`build_taskflow_llm` / `build_compression_llm`): an empty provider + api_base
falls back to `build_auxiliary_llm()` (an existing deployment is unchanged), a
remote configuration builds the same client shape as auxiliary (bounded
timeout / retries / per-provider max-output), and `*_MODEL_LOCAL=true` reuses
the auxiliary GGUF — there is no second local model to download. A configured
`*_MAX_TOKEN` must be >= 200000 (200K) and `*_MAX_OUTPUT_TOKEN` empty or
>= 8192 (8K): the save path refuses a smaller value and the boot/runtime gates
abort, exactly like the main/auxiliary keys. The Model Config tab renders every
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

Drift is refused, not merged: `server/service/env.py` treats the moved keys as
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
`server/service/model_downloads_service.py` runs one background worker per
family (HEAD/no-Content-Length files report bytes rather than a bogus percent,
an ITTT/VTTT GGUF already under `auxiliary_llm` is copied locally instead of
re-downloaded) and `GET /model-downloads/status` / `POST /model-downloads/download`
(family in the body) expose it. Live progress is PUSHED, not polled:
`server/service/model_download_events.py` sends `model_download_updated` through
`runtime/session/ws_push.py::broadcast_to_all` to every live socket (a download
is process-level, not session state), throttled per family by
`MODEL_DOWNLOADS["progress_push_interval_s"]` (0.25 s) with state transitions
forced, and the worker thread schedules onto the loop captured by the start
handler. The panel takes ONE status snapshot when opened or when a socket
reconnects, then applies frames; there is no polling interval. The code
embedder publishes the same event with `kind: "code_embedder"` and keeps its own
`/code-embedder/*` snapshot pair.

## Compression Thresholds, Microcompact & Output Caps (ZCode/PI parity)

- **Per-model output caps** — every chat family carries its own
  `*_MAX_OUTPUT_TOKEN` in `.models` (main / auxiliary / TaskFlow / compression)
  beside the context-window keys. Empty means "do not send a field" (provider
  default); a set value must be >= 8192 (8K) and is refused at boot, at
  `built_agent()`/spawn validation, at model build and at the
  `/models-config` save (M9). Each cap must also be SMALLER than its family's
  effective context window (an optional family with an empty own window falls
  back to the auxiliary window or the remote default). `/models-config` rejects
  `output >= window`, and the
  Model Config input blocks the same comparison against the draft's sibling
  `*_MAX_TOKEN`. The panel labels it Max output window and every
  model category title carries a help mark describing its purpose/use cases
  (four languages). `models/LLMs/provider_max_output.py` maps the
  provider to the kwarg `init_chat_model`'s class accepts — `max_tokens` for
  OpenAI-compatible providers, Azure and Anthropic; `max_output_tokens` for
  Google Generative AI / Vertex; an unknown gateway gets no field (M4). When
  thinking is enabled the budget headroom is based on the configured cap, not
  the legacy `MAIN_LLM_OUTPUT_MAX_TOKEN`.
- **Proxy transport switches** — some OpenAI-compatible gateways (e.g.
  InferHub) only accept `stream=true` and/or require an identifying header.
  Two OPT-IN env switches cover that without code changes:
  `MAIN_LLM_STREAMING=true|1|yes` sets `streaming=True`, and
  `MAIN_LLM_DEFAULT_HEADERS` takes a JSON object of string values (e.g.
  `{"x-zcode-agent":"glm"}`; malformed/non-object input is ignored with a
  warning, never a crash). Both land on the PRISTINE client config in
  `models/LLMs/main_llm.py`, so every per-session thinking variant inherits
  them; a model override / per-role profile that names a DIFFERENT provider or
  base URL keeps its own defaults (the extras never leak onto another
  provider). A forced `stream=true` would otherwise crash every non-streaming
  call (`generate()`/`ainvoke` receives the raw SSE object), so
  `ReasoningChatOpenAI` / `ReasoningDeepSeekChat` aggregate their own
  `_stream`/`_astream` back into one `ChatResult` when the flag is on
  (`_AggregateForcedStreaming`); `streaming=False` delegates untouched.
  With the switch ON every `openai`-family model is built through
  `ReasoningChatOpenAI` (its reasoning overrides are no-ops for a non-GLM
  model), so forced streaming works for any OpenAI-compatible gateway; with it
  OFF a non-GLM model keeps `init_chat_model` exactly as before.
- **Sampling-time repetition penalties** — every chat family carries a
  `*_FREQUENCY_PENALTY` / `*_PRESENCE_PENALTY` pair in `.models` (main,
  auxiliary, TaskFlow, compression). Empty uses the global
  `REPETITION_PENALTY` defaults (0.3 / 0.2); a set value must be a finite number
  in [-2, 2] and is refused by `/models-config` otherwise.
  `models/LLMs/provider_repetition_penalty.py` maps it per provider:
  OpenAI-compatible and Google get both fields, Ollama additionally gets its
  native `repeat_penalty` (1.1), and Anthropic / Bedrock / an OpenAI reasoning
  model (o-series / gpt-5, whose API rejects the parameter) / an unknown
  gateway get none (M4). The Model Config panel renders each pair as a number input that
  rejects non-numeric keystrokes and clamps to the range; this is preventive,
  and `OutputRepetitionGuard` remains the reactive backstop.
- **Compression line** — `agent/middlewares/summarization/thresholds.py` is the
  single source: with `MAIN_LLM_MAX_OUTPUT_TOKEN` set, the line is
  `context_window - max_output` (the full input budget); unset keeps the legacy
  80% behavior (the overflow router keeps its budget-relative band when no cap
  is set, so existing timing is unchanged). `GET /context_usage` returns
  `max_output`, `compress_tokens` and `compress_ratio = compress_tokens/window`;
  the ring/dashed line/percent label use that ratio, never a local 0.8. A cap
  equal to or larger than the window is refused by `/models-config`
  (`max_output < MAIN_LLM_MAX_TOKEN`) and clamps to a 0% line at runtime.
  `CompressionMixin._effective_context_window()` remains
  `ctx - min(max_output, ctx)` for preserve/overflow budgets; `_preemptive_check`
  compares absolute thresholds and the soft truncate line scales with the hard
  line (0.70/0.80) only when a cap is set.
- **Microcompact** — `agent/middlewares/summarization/microcompact.py` runs at
  the end of `_run_non_llm_strategies`: on a 60-minute idle (process-local
  completion clock) or at `min(auto_threshold * 0.9, auto_threshold - 2000)` it
  replaces OLD results whose tool metadata declares `compactable` with
  `[Old tool result content cleared]` (newest 5 kept, media/already-cleared
  skipped, min 256-token savings). The tool's `prune_summary` names the entry.
  No LLM call.
- **User-requested compaction** — the `compact_now` main tool (memory catalogue
  group) queues `StateKey.SUMMARIZATION_COMPACT_REQUESTED`; the next model
  call's T2 dispatch runs one compaction with trigger `USER`, bypasses the
  anti-thrash gate and records a `{trigger: user_requested, phase: standalone_turn}`
  trajectory event.
- **ModelDownshift** — a session model profile may carry an optional
  `context_window` (decimal string; client descriptor + backend sanitizer).
  `_session_context_window(session_id)` feeds it into the preserve/overflow
  budgets, so a switch to a smaller window compacts at the next pre-request
  check and the compact event carries `reason=model_downshift`. An absent field
  keeps the env window. It is a threshold effect, not a switch-time hook.
- **Compact phase/reason** — `phase.py` derives `CompactPhase` (standalone_turn /
  pre_request / post_response / reactive / mid_turn) and `CompactReason`
  (context_limit / provider_overflow / user_requested / model_downshift) from the
  existing trigger string; every compact path emits one trajectory event with
  `phase`, `reason`, the unchanged `trigger`, `messages_before`, `messages_after`
  and `route`. T1/T2/T3/user compactions share `_finish_compact`; T4/T5 record
  from `_finish_forced_recovery`.

## Provider Prompt Caching (`models/LLMs/anthropic_cache.py`)

Anthropic is the one supported provider whose prompt cache is OPT-IN: nothing is cached unless the request marks a
prefix with `cache_control`. Everything above (the frozen system prompt, the session-stable tool face, live state
pushed down into the reminder layer) was built for providers that cache automatically, so on Anthropic it earned
nothing. A `BaseChatModel` wrapper mounted at every client build point — `main_llm._build_inner_chat_model_from`,
`auxiliary_llm/core.py` and `family_llm.build_family_llm` — rewrites each outgoing request before delegating.

- **Three breakpoints**, in Anthropic's prefix order (tools → system → messages): BP1 the last text block of the
  `SystemMessage` (also caches the tool list, since system follows tools), BP2 the last converted tool definition
  (only pays off when a thinking switch or an agent-config edit changes the system prompt while the tools stay put),
  BP3 the last real history message found when scanning back past the current turn's human carriers. BP3 anchors the
  PREVIOUS turn's settled tail on purpose: `DynamicReminderMiddleware` and the workspace notice splice human messages
  (a reminder, then the new user text) whose content changes per turn, so a breakpoint on the last message would miss
  every time. The fourth slot stays free.
- **Config** — `ANTHROPIC_CACHE` (`config/features/agent_side/anthropic_cache.py`): `enabled` (`SHERRY_ANTHROPIC_CACHE`,
  default on), `ttl` (`SHERRY_ANTHROPIC_CACHE_TTL`: `short` = `{"type": "ephemeral"}`, `long` adds `"ttl": "1h"`),
  `max_breakpoints` (clamped to Anthropic's limit of 4). Breakpoints the caller already placed count against the
  budget; nothing is added twice.
- **Gating** — `anthropic` only. Bedrock's Claude goes through `langchain-aws` (different cache API) and a
  Claude-routed OpenRouter request loses the marker in the OpenAI-shaped client, so neither is claimed. Every other
  provider's request is byte-identical to before.
- **Cost** — `MODEL_PRICING_TABLE` entries take optional `cache_read` / `cache_write` prices (USD per 1M cached
  tokens); `TokenBudget._cost_delta` splits `usage_metadata.input_token_details` into uncached / cache-read /
  cache-write and charges each rate. A table without the two fields prices cached tokens at the plain input rate (the
  pre-existing estimate — no invented discount). OpenAI-shaped usage reports `input_tokens` INCLUDING the cached
  ones, so they are subtracted before the uncached rate applies; Anthropic's `input_tokens` already excludes them.
- **Fail-open and non-mutating** — an injection failure, an unconvertible tool list, or `enabled=false` sends the
  request unchanged; the caller's messages and tools are copied, never mutated (the middleware chain's state and the
  message store are untouched).
- **Semantics checklist** (why the existing invalidation points stay correct): a thinking switch reloads the memory
  snapshot and deletes `SYSTEM_PROMPT` → BP1 misses because the bytes changed; an agent-config edit invalidates BP1
  and BP2 together; a compaction rewrites prompt and messages → BP1 and BP3 miss; a changing reminder never touches
  BP3.

## LLM Retry, Backoff & Retry Events (ZCode parity)

`agent/middlewares/llm_retry/core.py::LLMRetryMiddleware` is the ONE retry layer
for main/fallback model calls: `LLM_CLIENT_DEFAULTS["main_max_retries"]` and
`["fallback_max_retries"]` are 0, so the provider SDK never adds a hidden second
budget. `config/features/agent_side/llm_retry.py::LLM_RETRY` defaults:
`max_retries=10` (11 total attempts), `base_delay=2.0`, `backoff_factor=2.0`,
`max_delay=60.0`, `jitter_mode="full"` (0.5–1.0×), `respect_retry_after=True`,
`retry_after_cap_s=300`, `empty_completion_retries=1`, `emit_retry_events=True`,
`max_fallback_switches=1`, `max_physical_calls_per_turn=200`,
`stale_giveup_scope="turn"`, `stale_giveup_threshold=5`. `pub/func/retry_policy.py` owns the delay math and
`Retry-After` parsing (`retry-after-ms`, seconds, HTTP-date; read off the SDK
exception's `headers`/`response.headers` and carried by
`ClassifiedError.retry_after_s`).

**Counting model (ZCode parity).** Every `wrap_model_call` / `awrap_model_call`
starts a fresh local budget (`retry_count = 0`), so a new model call is a new
11-attempt request budget. The event distinguishes `attempt` (PHYSICAL request
number, would include extra attempts), `budget_attempt` (`attempt` minus
`extra_attempts`), `retries` (`budget_attempt - 1`) and
`max_attempts = 1 + max_retries + extra_attempts`. Only a new request path
resets the budget: fallback activation, multimodal skill degradation and a
content-filter rebind. Empty completion CONSUMES one ordinary retry (and is
separately capped by `empty_completion_retries`); auth-refresh / signature-repair
extra attempts (not implemented — no provider seam) would use subtraction, not a
reset. `before_agent` resets the per-turn `llm_fallback_switches`,
`llm_turn_physical_calls` counters and, when `stale_giveup_scope="turn"`, the
cross-call `llm_stale_streak`; the breaker still aborts the current turn at 5
consecutive timeouts, but a later turn gets a fresh chance instead of being
wedged forever. `max_fallback_switches` caps model switches per turn (0 disables
fallback, including a sticky candidate); the session-level sticky
`llm_fallback_index` is unchanged. The per-call budgets still MULTIPLY across
nested layers (boost / overflow recovery / stub recall each re-enter this
middleware), so `max_physical_calls_per_turn` (default 200, `0` disables) counts
EVERY physical request in the session state register and raises
`CallBudgetExceededError` once the cap is spent. It sits above the main
IterationBudget (180 logical calls), so an ordinary long turn is unaffected.

The loop re-calls on classified retryable failures, emits one
`model_retry` event per scheduled/succeeded/exhausted transition, and keeps the
existing fallback / content-filter / partial-stream-stub / stale-streak behavior.
A completion with no text, no tool calls and no usage retries once
(`empty_completion_retries`). The retry event is recorded in the trajectory
ledger (`runtime.hooks.RECORD_TRAJECTORY_EVENT`, kind `model_retry`; the event
id keys each transition by attempt + status, so `scheduled` and its
`succeeded`/`exhausted` outcome stay readable as separate rows) and pushed
to the session's sockets (`retry_events.py` → `broadcast_to_session`) as:

```text
{"event":"model_retry","session_id":…,"content":{
  "status":"scheduled"|"succeeded"|"exhausted",
  "attempt":2,"budget_attempt":2,"max_attempts":11,"retries":1,
  "extra_attempts":0,"fallback_switches":0,
  "reason":"rate_limit","delay_ms":1000}}
```

`attempt` is physical; `budget_attempt` / `retries` exclude the extra attempts;
`fallback_switches` is the per-turn count. An exhausted empty completion reports
its own attempt (e.g. `2/11` after one retry), not the 11th attempt.

The client maps both WS stacks (`composables/ws.ts` and
`agent-socket-frames.ts`) to `ws:model_retry`; `use-chat-stream` decorates the
live AI row's `retryStatus`, and `ChatBox.vue` renders a compact localized
counter (`chatBox.modelRetryScheduled/Succeeded/Exhausted`) in the message row.
`use-chat-turn-groups` keeps an EMPTY AI placeholder when it carries
`retryStatus` — otherwise the pre-first-token retry row would be filtered out.
`retryStatus` is in-memory only (a history reload drops it); the trajectory
event remains the durable record.

The session-push socket's disconnect path (`server/trigger/core.py`) clears the
session registers only when NO socket for that session remains: closing a core
socket while the agent-stream socket (or another viewer) is alive must not
unregister it from broadcasts or wipe session state mid-turn.

## Tool Parallel Safety (`agent/safe_tool_node.py`)

LangGraph's ToolNode gathers **every** tool call in one model batch. Sherry
replaces it in-process with `SafeToolNode` (patched into
`langchain.agents.factory.ToolNode` once at `agent/core.py` import, gated by
`TOOL_PARALLEL["enabled"]`) so a batch is scheduled by resource, not blindly:

- **Classification** (`agent/tools/parallel_safety.py`): purely metadata-driven
  — only explicit `concurrent_safe` / `side_effect_scope` declarations are
  safe; unknown tools and missing metadata default to unsafe.
  `ensure_tool_metadata` enforces the contract at registration time.
  `idempotent` is NOT used for this decision (`memory` is idempotent but writes
  session state).
- **File calls** (`read_file` / `write_file` / `patch_file`) group by canonical
  `file_path`. A group containing a write runs in the model's `tool_calls`
  order; an all-read group may run concurrently; different paths never wait.
  A path that cannot be resolved makes the batch a barrier.
- **Every non-file unsafe tool is a whole-batch barrier** (`terminal`,
  `python_repl`, `execute_code`, `ptc`, `memory`, session writes): its resource
  cannot be inferred from arguments.
- **Ordering**: within a batch, read-before-write reads the old content and the
  write then sees the read's license; write-before-read writes first, so the
  read sees the new content (and an unlicensed overwrite is refused by the
  existing rule). Cross-agent/cross-batch order is the file-lock acquisition
  order, not the model's call order.
- **File locks** (`agent/tools/pub_base/path_lock.py` / `file_lock.py`):
  `path_read_lock` is shared, `path_write_lock` is exclusive (writer
  preferred); `flock` uses `LOCK_SH` / `LOCK_EX`. `read_file` takes
  `file_read_lock`, the two writers keep `file_write_lock`. The batch scheduler
  orders same-batch conflicts; these locks protect concurrent agents and
  processes.
- **Resource middleware** (`agent/middlewares/tool_resource_lock.py`, required
  in BOTH the main and subagent chains): `side_effect_scope: "system"` takes a
  process-wide lock (`TOOL_PARALLEL["system_lock"]`, default OFF to avoid
  serializing all shell work); `"user_interaction"` takes a per-session lock
  (`interaction_lock`, default ON). `workspace` / `session` / `network` are
  deliberately not re-locked: file locks, memory, SQLite and the browser
  manager already own those resources.
- **Applies to every agent**: the factory patch is process-wide, so main,
  subagent and auxiliary `create_agent` graphs all use `SafeToolNode`; the
  subagent middleware chain carries the same `ToolResourceLockMiddleware`.
- **Rollout / compatibility**: `TOOL_PARALLEL["enforce"] = False` logs the plan
  but keeps native concurrency; `True` applies it. Tests pin the LangGraph
  private methods `SafeToolNode` depends on, so an upgrade fails loudly.
  `terminal`/`python_repl` still cannot be path-keyed; they remain barriers,
  and `system_lock` only adds cross-agent exclusion when explicitly enabled.

## Plan-Then-Execute Plan Mode (`agent/tools/plan_mode/`)

A session can DESIGN before it executes: the agent enters plan mode, works with
read-only tools, submits a plan and waits for the user's approval before a
single file is written. Two tools, `enter_plan_mode(reason, replan=False)` and
`exit_plan_mode(plan)`, drive a small state machine stored in BOTH register
tiers (mem for the hot path, DB so a restart keeps the mode) under
`StateKey.PLAN_STATUS` — `needs_planning` / `planning` / `ready` /
`needs_replan` — plus `PLAN_REVISION`, `PLAN_MUTATION_COUNT` and
`PLAN_FILE_PATH`. The tunables live in
`config/features/agent_side/plan_mode.py` (`PLAN_MODE`).

- **The read-only guarantee** is `PlanModeToolGate`
  (`agent/middlewares/plan_mode_gate/`): `wrap_model_call` narrows
  `request.tools` to `PLAN_MODE["allowed_tools"]` while the status is
  `planning`/`needs_replan` (with `enter_plan_mode` / `exit_plan_mode` always
  reachable — a mode the model cannot leave would be a trap), and
  `wrap_tool_call` REFUSES a write tool that still gets called (“Plan mode is
  active…”). `sessions_spawn` is deliberately NOT on the whitelist: a child runs
  with its own session's state, so a spawned executor could write before
  approval. This is the only tool-face filter left: the per-session tool
  selection was removed, so `PlanModeToolGate` needs no session set to consult.
- **The human can pin it too**: the toolbar's Access mode control gained a Plan mode
  entry (`PUT /sessions/access_mode` `mode=plan`) which sets the same
  `PLAN_STATUS`; the mode it reports is DERIVED from the plan status, so a plan
  the agent entered by itself shows up in the control as well, and switching to
  any other mode resets the status (leaving Plan mode cancels the flow).
- **The prompt** carries it too: `workspace/prompt_builder.py` appends
  `_build_plan_mode_block()` on every call (never frozen, so entering/leaving
  takes effect immediately and a compression cannot lose it) — the four-phase
  workflow + “a turn may ONLY end with a `question` or an `exit_plan_mode`
  call” while active, the approved plan's file path while `ready`.
- **`exit_plan_mode`** persists the plan to
  `SESSIONS_DIR/<session_id>/plans/plan-<revision>.md` (revision =
  `sha256(plan)[:16]`, so the re-execution after a resume writes the same file)
  and suspends the graph with a HITL `interrupt` (the `question` tool's
  contract): approve → `ready` and the write tools return; reject WITH feedback
  → back to `planning` with the feedback (mutation budget
  `PLAN_MODE["max_mutations"]`, then the tool stops resubmitting); reject
  without a message → `needs_planning`.
- **Guards**: the revision binding (a stored revision or the plan FILE changing
  during the approval discards it), the size cap
  (`PLAN_MODE["max_plan_chars"]`, refused, never truncated) and the mutation
  budget. `PLAN_MODE["enabled"] = False` unregisters both tools and nothing
  else changes. The client renders the plan as an approval card in the input
  slot ([sid].vue, `isPlanHitl`) with the plan text, a feedback field, **Request changes**
  and **Approve** (the reject+message path is the “request changes” decision).
- The read-only face is enforced by `PlanModeToolGate` (the tool-selection
  middleware's successor); the tools join `_MAIN_TOOLS_BUILDERS`. Tests:
  `tests/agent/tools/plan_mode/`.

## Per-Session Agent Config (`server/service/agent_config_service.py`)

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

## Background Commands: Command-Level Cancel (`agent/tools/terminal/bg_registry.py`)

`terminal(run_in_background=True)` starts a child that OUTLIVES the turn, so stopping it cannot go through the turn's cancel: the WS `stop` frame cancels the turn's own asyncio task, and the background child is a separate process group with its own watcher. This feature is the missing verb — stop ONE command, leave the turn and the session's other commands alone.

- `BackgroundTaskRegistry.kill_task(task_id, session_id=None)` reuses `kill_session_tasks`' tree kill (the process group recorded at spawn, SIGTERM → bounded SIGKILL) scoped to one id. It refuses (returns False, signals nothing) for an unknown id, another session's task (the id IS the ownership boundary), and one whose process already exited. `kill_session_tasks` (session deletion) is unchanged.
- The watcher keeps the story straight: after `proc.wait()` a task whose status is already `killed` only records `exit_code` (a killed process exits non-zero, and rewriting that as `failed` would make the panel flicker killed → failed); the exit frame carries `status` + `reason` (`killed` / `exited`). The auto-turn content is ZCode's `<task-notification>` XML, built by `_build_task_notification` with `_normalize_status` (`killed`/`cancelled`/`timed_out`/`stopped` → `<status>killed</status>`, `completed`, everything else `failed`): `<task-id>`, `<output-file>` when a log exists, `<status>`, and `<summary>` — `Background command "<cmd>" was stopped`, `… completed (exit code N)`, or `… failed with exit code N`. There is NO restart instruction or restart tool; whether the agent asks to restart is emergent model behaviour (ZCode parity).
- Two entry points, one method: the agent's `terminal_bg(action="kill", task_id=...)` (main-agent-only, like the other actions) and the UI's `terminal_bg_kill` WS frame, which answers `terminal_bg_kill_ack {ok, task_id, reason}` and lets the watcher's `terminal_bg_exit` confirm the final state.
- Live updates: `_run_background` pushes `terminal_bg_started` after registering the task, so an open popover adds the row without polling; `GET /terminal/bg?session_id=` is the snapshot for mount / reconnect (the registry is process-level and NOT persisted — after a restart an empty list is correct, not lost work).
- The display lives in the toolbar's terminal entry — the third icon above the input box (`TasksButton.vue`), whose popover already lists running sub-agents and foreground tool calls; its third section is `BackgroundCommandsSection.vue` (command / status chip, pid in the row tooltip, Stop on each row), rendered only while the session has commands STILL RUNNING — a settled command leaves the FRONTEND list (its notification is the chat's background card, its log stays on the backend and its record stays readable through `terminal_bg`), and the header counts the running ones only. Nothing about background commands is persisted client-side: the composable is in-memory (snapshot + frames), and no Dexie table holds them. The entry's badge counts sub-agents + foreground calls + running background commands, so a lone detached command is still visible. `use-background-tasks.ts` owns the state (snapshot + the three frames) and `index/[sid].vue` passes it down, so the section is a pure view. It used to be a collapsible strip under the message list; that slot is now free for the chat.
- Freshness is the SNAPSHOT's job, not one frame's: `terminal_bg_exit` is a best-effort session broadcast and is silently dropped when no socket is registered for the session (verified live 2026-10-30: a command killed between turns stayed "running"), so the popover re-pulls `GET /terminal/bg` every time it OPENS (a cache-busted `_=<ms>` param — a snapshot is state, never a cacheable document) and the page re-pulls once ~1.2 s after a kill click. A requested stop renders its own chip (`backgroundTasks.statusStopping`, amber) instead of a stale "running", and `applySnapshot` drops ids that are no longer running from the in-flight stop set, so the row can never claim a stop is still pending after the snapshot settled it.

## System Notice — in-chat transient cards (`runtime/session/system_notice.py`)

The THIRD message kind between the two existing ones: a system-reminder is persisted and reaches the model AND the user (folded card); a dedicated WS panel frame is not persisted and drives a side panel; a **system notice** is not persisted but DOES land in the conversation as a transient card. The surface for external tools / CI / internal producers whose feedback belongs in the chat flow without polluting any history (no MesMemory, no checkpoint, no transcript row — a page refresh loses every notice by design).

- `push_system_notice(session_id, *, title, content, level, source)` validates (levels `info/success/warning/error/progress`, unknown → `info`; title 120 / content 2000 / source 64 chars) and rides `broadcast_to_session` — the SAME best-effort channel as `safety_filter`/`terminal_bg_exit`, so it reaches the per-session AGENT socket (frames never reach the fixed-`default` `/sessions/ws` push socket; the dispatch lives in `agent-socket-frames.ts`, not `ws.ts`). Failures are swallowed — a notice must never break its producer.
- Producers: the HTTP push endpoint `POST /sessions/notice` (body `{session_id, title, content?, level?, source?}`; registered in `server/trigger/http/__init__.py`) for tools that hold the gateway token but no websocket, and direct module calls from agent code. First consumer: the background-command watcher (`bg_registry._push_exit_notification`) pushes "Background {command} exited (code N)" / "was stopped" (`level` warning on failure, source `tool:terminal`) after the structured `terminal_bg_exit` frame — the panel badge + notification center keep the structured row, the card is what makes the completion visible in the CONVERSATION between turns.
- Client: `use-system-notice.ts` holds a process-level capped list (10, oldest dropped) of `{id, sessionId, title, content, level, source}`; `agent-socket-frames.ts` re-emits the full frame as `ws:system_notice`. `SystemNoticeStrip.vue` subscribes itself, filters by its `sessionId` prop BEFORE pushing (every mounted strip shares the list — a KeepAlive-cached page's strip never records another session's cards), and renders level-colored cards (icon + source tag + dismiss button, content over 240 chars folds behind a toggle) between the transcript and the composer dock — the plan's kill-criteria fallback position, since inserting into the virtualized message list would fight turn grouping. Mounted in `[sid].vue` (with the FROZEN `mySid`) and `SideChatPanel.vue`. Cards survive across turns (background commands finish BETWEEN turns — clearing at a turn boundary would lose them unread); dismissal is the user's action, a real unmount clears that session's cards, and a KeepAlive deactivation keeps them for the return. Component-local `systemNotice.*` i18n keys (four languages).
- Tests: `tests/runtime/test_system_notice.py`, `tests/server/trigger/http/test_system_notice_api.py`, client `use-system-notice.test.ts`, `agent-socket-frames.test.ts` (system_notice case), `SystemNoticeStrip.integration.test.ts`.

## Command Palette (`client/app/components/CommandPalette.vue`)

`Ctrl+K` / `Cmd+K` opens one searchable command list over the things the shell
already knows how to do. It is a thin layer over the existing command
registries, not a second dispatch table:

- `composables/use-command-registry.ts` — `CommandEntry {id, label, section,
  icon?, keywords?, handler}`, `registerStatic`/`registerStaticBatch` (a
  repeated id REPLACES, so a remount or a locale switch cannot duplicate rows),
  `setDynamicCommands`, scoring (exact 1000 > prefix > substring > keyword) and
  `highlightLabel` (escaped first, THEN the match is wrapped in `<mark>` — the
  label is user/page-provided text rendered through `v-html`).
- `pages/home/commands.ts` — the static half is DERIVED from `headerTools` /
  `toolboxTools` (the Menu grid is the source of truth, so a new tile appears in
  both), plus the notification bell and New chat; handlers call the existing
  `buildHomeToolbarCommands` registry and `useNewSessionStore().openDialog()`.
- The dynamic half (skill index + recent sessions) is pulled on every open and
  replaces the previous dynamic set.
- Search history is Dexie v4 (`commandHistory`, additive table; one row per
  command id, capped 50, newest first), rendered as Recently used on an empty query.
- The shell (`pages/home/index.vue`) mounts it, registers the static batch under
  a `watch(locale, …, {immediate: true})` (labels are resolved i18n text — a
  `watchEffect` would retrigger itself because registering reads and writes the
  same registry refs) and owns the document-level keydown (Shift/Alt variants
  pass through; the listener is removed on unmount).
- i18n: `commandPalette.*` in all four locales; command labels reuse
  `toolbar.*`. Sections render session → navigate → tools → skills; the keyboard
  cursor walks the grouped list as one flat index, and a new query resets it.

## Shell Layout: Three Columns (`client/app/pages/home/index.vue`)

The shell is one flex row — left session column, conversation, right sidebar — and each column owns a width band modelled on ZCode's workspace shell. The point of the bands is that no column can be squeezed out of existence by another, and only the columns that are worth less than the chat give way.

| Column | Band | Owner |
| :--- | :--- | :--- |
| Left (`SessionSidebar.vue`) | 280px floor, half the viewport at most, minus what the other columns need; drag the right edge, width persisted | `stores/sidebar-width.ts` (`SIDEBAR_MIN_WIDTH` / `SIDEBAR_MAX_WIDTH_RATIO`) |
| Middle (`NuxtPage`) | `min-width: max(320px, 35%)` — an absolute floor (a message row needs it) plus a proportional one (the chat keeps its share on a large display) | `common/layout.ts` |
| Right (`RightSidebar.vue`) | 280px floor (`RIGHT_SIDEBAR_MIN_WIDTH`), 65% viewport ceiling AND the space left over by the left column plus the conversation's floor (no fixed pixel maximum — the ceiling scales with the window), `shrink` so it gives way when every minimum cannot fit | `stores/right-sidebar.ts` |

- **Both draggable columns clamp against what the layout still needs.** The right column's `clampSidebarWidth(width, viewport, reserved)` takes the left column's width plus `middleMinWidth(viewport)` as `reserved`, so its ceiling is `min(65% viewport, viewport - reserved)` — both ends of every column's band are proportional (left 50% ceiling, conversation 35% floor, right 65% ceiling); without the reserved term a drag on a 1280px window could store 760 and overflow the shell by 80px (280 left + 320 chat + 760 panel), and without a ratio the panel could never grow past 760px on a 4K display. The visible consequence is deliberate: on a 1280px window with the left column at its 280px floor the panel maxes at 552 and the chat sits exactly on its 448px (35%) floor.
- **The clamps compose.** The left column's ceiling is `min(50% viewport, viewport - reserved)`, where `reserved` is the conversation's 320px plus the right column's 280px while it is open (`shellReservedWidth` in `SessionSidebar.vue`). Without that the two fixed minimums would overflow the window on a wide drag. A viewport too narrow for the floor lets the ceiling win: a column wider than the window helps nobody.
- **Narrow-window safety net** (`composables/use-auto-collapse.ts`, thresholds 480 / 360 with a 300ms resize debounce): below a 480px conversation the right column retracts, below 360 the left one does too. It runs once at mount (a layout restored from localStorage can already be too narrow) and then only on WINDOW RESIZE — opening a panel by hand is never undone by the layout.
- **Writability**: the composable writes the two `collapsed` refs, so they must come from `storeToRefs`; a `computed(() => store.collapsed)` throws on write (Vue only warns) and the collapse silently never happens.
- **Not Splitter-based (deliberate).** The conversation and the right column are two flex items, not a PrimeVue `Splitter` pair: when the conversation reaches its 320px floor the RIGHT column starts shrinking, instead of both shrinking proportionally from the start. The layout guarantees minimums, not a ratio. Switching to a fractional split was considered and dropped — the browser/terminal/settings panels host their own resizers, and a second split model on top of them made every nested drag ambiguous.
- **Collapsed is not a width**: the left column's collapsed state stays `w-0` (the parent owns the flag) and expanding returns to the persisted width. The right column keeps its `maximized` mode (`fixed inset-0`), which the `shrink min-w-[280px]` classes must not touch — the class list keeps them in the expanded branch only.
- **The right sidebar's tab strip is an equal-width, proportional-shrink row**
  (`RightSidebar.vue` + `composables/use-tabs-overflow.ts`): every tab is
  `flex-[1_1_9.75rem] min-w-15 max-w-39` — a 156px basis and ceiling, a 60px
  floor — so a tab's width never follows its title (Whiteboard and Browser 2 are the
  same width) and a crowded strip narrows ALL tabs equally before anything
  scrolls. Only when N tabs at their 60px floor no longer fit
  (`N*60 + (N-1)*4 > viewport`) does `overflow-x-auto` take over, with a THIN
  VISIBLE horizontal scrollbar (4px, so the off-screen tabs stay reachable) and
  a gradient fade mask (`tabs-mask-left/right`, anchored to the wrapper so they
  do not scroll with the content) marking the cut-off side. The title fades at its right edge with a `mask-image` instead of an
  ellipsis (the span is the tab's flexible item, so the close button's width is
  already excluded — no per-state offset), and the close X is always in the
  layout but only fully opaque on the ACTIVE tab (idle tabs show it on hover),
  so hovering never shifts the title.

- **Narrow-height panels own one vertical scroll**: `SkillsPanel.vue` keeps the
  flex chain intact (`h-full min-h-0` root → `flex-1 min-h-0` content wrapper →
  split `flex-1 min-h-0` → each column `min-h-0` + `overflow-y-auto`). The root
  scrolls HORIZONTALLY only (`overflow-x-auto overflow-y-hidden`; the 520px
  `min-w` floor), and the old `max-height: 72vh` caps are gone — a viewport-relative
  cap could exceed a short panel and create the second scrollbar.
- **The history skeleton has a 200ms grace** (`use-session-activation.ts`): a
  new session's empty history resolves immediately and must not flash a
  skeleton, so `isHistoryLoading` is armed by a 200ms timer that a fast
  `syncHistory` clears; a slower switch still shows it.
- **Dark theme is neutral**: Aura 4.5's dark `surface` scale carries a warm/red
  tint, so `NoirPreset` overrides `colorScheme.dark.surface` with the Tailwind
  zinc scale and `surface.0 = #0a0a0a`, and `html.dark` sets
  `background-color: #0a0a0a`. The shell and every teleported overlay (Dialog /
  Menu / Popover) therefore share a neutral near-black background.

The toolbar keeps ONE app-wide switch — the theme toggle, immediately left of the Menu button. The interface language lives in the Menu's FIRST entry, System Config, as its LAST tab (Internationalization): the panel is the app-wide settings surface, and a user who cannot read the current UI finds the language before anything else there. The tab is appended last on purpose — the panel's footer / embedder-refresh / dirty-state logic is keyed by tab INDEX, so inserting it anywhere else would silently re-target those rules. Every switch funnels through `useLocaleSwitch` (`setLocale` **plus** the `i18n_redirected` cookie `app.vue` reads at boot — `setLocale` alone switches the session and forgets the choice on reload).

### Left Column: the Navigation Registry (`client/app/stores/nav.ts`)

The left column's body is no longer a `sidebarBody: 'sessions' | 'files'` binary — it is a `NavItem[]` registry (id / icon / labelKey / component / scope, optional `badge()` and `minWidth`), persisted as `activeId`. `SessionSidebar.vue` renders the icon row from `items` and mounts `activeItem.component` inside `<KeepAlive :max="5">`, so a new feature registers its panel instead of editing the store and the shell.

- **`component` is optional on purpose.** An item registered before its panel exists renders `components/NotImplementedPanel.vue` (S7: "not yet implemented / coming soon", four locales) instead of an empty column; swapping in the real component is a one-line change that leaves id / icon / label / scope untouched.
- **`chat` and `files` are imported synchronously, the rest stays lazy.** `defineAsyncComponent` never commits a render without a Suspense boundary, so an async default panel leaves the nav body empty under happy-dom; only panels the integration suite does not assert on may stay async.
- **The dynamic component needs `:key="nav.activeId"`.** Without a stable key, switching panels crashes KeepAlive in `parentComponent.ctx.deactivate is not a function`.
- **`ensureSessionCharacter` lives in `pages/home/components/session-character.ts`**, not in `SessionSidebar.vue`: the session-list panel needs it, and importing it back from the shell closes the nav store → panel → shell → nav store cycle that dpdm gates on.
- **Meeting conversations get their own route, `/meeting/:id`**, which `utils/session-route.ts` must keep in `RESERVED_SESSION_SEGMENTS` — otherwise the meeting id in the URL is parsed as a session id and scopes the right sidebar to a session that does not exist.
- **Experts, meetings and the global flow board are UI-only today.** `expert-registry.ts` and `meeting.ts` default to `useMock = true` (the registry/meeting backends are specified in their own plans, not shipped); `taskflow.loadAllFlows()` reads `GET /api/taskflow/flows`. Flipping `useMock` switches the same action surface to `/api/experts` and `/api/meetings[/:id[/messages|interrupt|confirm-end|execute]]`. The mock branches must mutate their arrays in place — calling `loadAll()` after a mock mutation reseeds from the seed constant and silently discards the change.

### Right Sidebar: Panel Groups and Search (`stores/right-sidebar.ts`)

The panel kinds are partitioned into three groups (`PANEL_GROUPS`: `session` / `tools` / `config`) via `groupOfKind()`. The store owns `activeGroup`, `groupTabs` (the active group's tabs, what the strip renders) and `searchPanels(query, t)` (cross-group label search); `openTab()` also switches the group to the opened kind's group, so opening a panel from search or from a toolbar button lands on a strip that contains it. `RightSidebar.vue` keeps optional-chaining fallbacks (`store.groupTabs ?? store.tabsInScope(...)`, `store.searchPanels?.(...)`) so scope-only test doubles still drive the strip.

## Session Token Budget (`agent/middlewares/token_budget/`)

A session can carry an optional token CAP (`PUT /sessions/budget`,
`StateKey.TOKEN_BUDGET_CAP`; `null` clears it, `0` means unlimited). The cap is
optional and absent by default, so the middleware is a pure pass-through until
someone sets one. `TokenBudget` sits beside `IterationBudget` in the main chain
(always on, not gateable): `wrap_model_call` / `awrap_model_call` first check the
cap and, once `TOKEN_BUDGET_USED >= cap`, return a terminal `AIMessage` WITHOUT
calling the provider (the turn ends with a summary request). After a normal
response it accumulates the provider-reported `usage_metadata` into
`TOKEN_BUDGET_USED` (exact) and `TOKEN_BUDGET_COST` (estimated USD), dual-written
to the mem + DB registers so a restart does not lose the counters. The cap/park
twin (`TOKEN_BUDGET_CAP_PENDING`) uses the same busy → park / turn-end promote
rule as the thinking/model controls; `POST /sessions/budget/reset` clears
USED/COST/LIMITED and the per-turn counters but keeps both caps. The UI is a SESSION-scoped right-sidebar tab
(`tokenBudget`, `client/app/pages/home/components/TokenBudgetPanel.vue`): the cap
belongs to one conversation, so it is NOT a System Config tab any more. It is opened
from the context-ring popover's footer entry (`ContextUsageButton.vue` →
`openTab('tokenBudget', { sessionId })`, which also closes the popover) and takes
its session from the tab payload like every other session panel; it shows a
no-session state only if the payload lacks one.

**Inheritance** (`TOKEN_BUDGET_DEFAULT_CAP` in `sherry.jsonc`, 0 = unlimited):
the session's OWN value always wins — `0` there means explicitly unlimited, so a
positive app default never resurrects a session the operator cleared — and only
a session that never set anything inherits the default
(`agent/middlewares/token_budget/core.py::effective_cap`, cached per process
because the value sits on the per-model-call path and sherry.jsonc applies
values after a restart). `apply_token_budget_choice(None)` clears the session's
override (back to inheriting); `0` is the explicit-unlimited choice the panel's
toggle / an emptied cap field writes. `GET /sessions/budget` reports
`{cap (enforced), session_cap (own choice), default_cap, inherited, used, cost,
limited, pending}` so the panel can say where the cap comes from. The response
also carries the per-turn fields below.

**Per-turn budget (main + subagents)**: `TOKEN_BUDGET_TURN_CAP` is an optional
cap for the CURRENT turn; `TOKEN_BUDGET_DEFAULT_TURN_CAP` is its app-config
default (0 = unlimited). `TokenBudget` now also runs a `before_agent` hook:
it mints `TOKEN_BUDGET_TURN_ID` and resets
`TOKEN_BUDGET_TURN_USED/MAIN_USED/CHILD_USED/COST/LIMITED` (the session totals
are untouched). Every spawn writes `TOKEN_BUDGET_PARENT` (the root parent session id plus the
turn id) on the CHILD session (nested spawns inherit their own attribution, so a
grandchild returns to the root parent); `ChildTokenBudget`, in the child chain,
adds the child's provider-reported usage to that root parent's SESSION
`USED/COST` always and to its TURN counters while the parent is still on the
same turn. A child that outlives the turn only affects the session total. Both
the main and child model calls check the turn cap and short-circuit with a
terminal `AIMessage` when it is exhausted. `GET /sessions/budget` additionally
returns `turn_cap, session_turn_cap, default_turn_cap, inherited_turn,
turn_used, turn_main_used, turn_child_used, turn_cost, turn_limited,
turn_pending, turn_id`; `PUT /sessions/budget` accepts `cap` and `turn_cap`
independently (each `null` clears it, `0` is explicitly unlimited). Reset clears
both the session and the turn counters; both caps stay.

**App Config tab** (`config/sherry_settings.py` registry → `GET /sherry-config`):
each entry now returns its typed `default` alongside `value`, a registered key
the file does not carry yet is still LISTED (with its default; the next write
appends its line before the closing brace and fixes the previous comma), and the
panel renders a localized label + one-line hint per key from
`SHERRY_ENTRY_SLUGS` (an unknown key falls back to its raw key with no hint).
**Reset to defaults** fills the form with those defaults (the footer's Save still
writes them), and it is disabled once nothing differs.

Pricing is USER-CONFIGURABLE, not hardcoded: `.models` carries
`MODEL_PRICING_TABLE` (a JSON object serialized as a JSON string so the flat
key/value file editor keeps working; seeded from `.models.example`, and an
existing `.models` gains it on import). Lookup order is provider-returned cost
(OpenRouter-style `usage.cost` / `prompt_cost` + `completion_cost`) → the user
table → the local litellm cache (`src/data/litellm_prices.json`, gitignored,
refreshed by `scripts/sync_litellm_prices.py`) → the table's `_default`
(`config/features/infra_side/model_pricing.py::resolve_model_pricing`). The cap
uses tokens only; the cost is an estimate for display/warnings. A warning event
(`budget_warning`) fires once at `MODEL_PRICING["budget_warn_threshold"]` (0.80)
and a `budget_limited` event fires once when the cap is first reached; both are
best-effort WS pushes. `GET /sessions/budget` reports
`{cap, used, cost, limited, pending}`.

## TaskFlow Progress (`agent/tools/taskflow/progress_push.py`)

Two reporting views, both pushed (never polled) to the chat's floating progress
panel — top-right overlay in `ChatBox.vue`, collapsed to a pill by default:

- **Todos** — the existing `todo_updated` push from
  `agent/tools/todolist/service.py::_push_todo_update`.
- **Steps** — `progress_push.py` sends each flow's flat step list (`step_id`,
  task text, status) plus per-status totals. The scheduler unlocks each step on
  its own `depends_on`; there is no wave/round projection, so the payload never
  implies a barrier between groups of steps. Every flow mutation calls
  `progress_push.push_taskflow_progress(session_id)` — wired into the shared
  `update_flow_with_conflict_retry` plus create / update_steps / finish / fail /
  cancel / set_waiting — which sends `{"event":"taskflow_updated", …}` to the
  session's websocket, best-effort and never raising (a dead socket must not break
  a tool). A reconnecting client asks for a snapshot with `taskflow_refresh`
  (handled in `server/trigger/core.py`) and gets the identical payload, so the
  client has one shape to render (`client/app/stores/taskflow.ts`,
  `pages/home/components/ProgressFloat.vue`). The same store feeds the
  **TaskFlow board** (`TaskFlowBoardPanel.vue`, a SESSION-scoped right-sidebar
  tab opened from the float's expanded header or the activity overview): one
  section per active flow, its steps laid into one swimlane per non-empty status
  in lifecycle order (blocked / ready / dispatched / done / failed / skipped /
  cancelled, an unknown status appended), a spinner on dispatched steps (a child
  agent is on them), red tint on failed and a strike-through on terminal rows.
  The panel recomputes from the store, never polls.

## Web Search Backends (`agent/tools/web/web_search.py`)

`web(action="search", query=…)` is ONE model-facing action over two
interchangeable providers. The internal Tavily handler pins `name = "web_search"`
(TavilySearch's own default would ship the swap as a second handler name), while
the model always sees the merged `web` tool whatever serves a call. Which one
serves a call is resolved per call
(`resolve_preferred_backend`): the session's explicit choice
(`StateKey.SEARCH_BACKEND`, written by the Model Network panel through
`PUT /sessions/search_backend` and parked/promoted at the turn boundary like the
thinking and model controls) → else `WEB_SEARCH_CONFIG["default_backend"]` →
else availability (a default whose provider is unconfigured switches to the
other one; an explicit choice counts only while its provider IS configured, so a
session pinned to a backend that lost its `.network` entry cannot end up aiming at
nothing). Both unconfigured leaves the tool a stub whose result names the fix.
Tavily keeps its bounded retry and then falls back to SearXNG when an instance
is configured — the one thing SearXNG never does is fall back to Tavily (a
self-hosted deployment may have no key at all, and the pair must not ping-pong).

The fallback is announced, not silent: `agent/tools/web/web_search_push.py` pushes
the best-effort `search_backend_fallback` frame
(`{from, backend, reason, message}`, reason ∈ `tavily_auth_failed` /
`tavily_timeout` / `tavily_error`; an auth failure skips the retries) to the
session's websocket, exactly like the TaskFlow progress push. `client/app/stores/web-search.ts`
turns it into a Notifications entry (source `web_search`, reasons localized from the
CODE at push time through `resolveRuntimeT`, whose `t` takes named params) and
the bell's unread badge lights up — the listener lives in the app shell
(`pages/home/index.vue`), because the frame arrives while a TURN runs and the
user may be looking at another session. The turn it belongs to keeps streaming,
and the result text names its own backend ("SearXNG search results …"), so a
client that misses the frame still shows the truth.

SearXNG lives in `agent/tools/web/web_search_searxng.py`: the instance's JSON API
(`GET {SEARXNG_URL}/search?q=…&format=json&pageno=1`), results ranked by score
and formatted like Tavily's, plus the three connection options a self-hosted
deployment needs — an httpx proxy, engine/category passthrough, and a
TLS-verification toggle for MITM proxies. It NEVER raises: every failure returns a readable line
naming the status and whether the request went `via proxy …` or over a `direct
connection`. `SEARXNG_URL` / `SEARXNG_PROXY` / `SEARXNG_ENGINES` /
`SEARXNG_CATEGORIES` / `SEARXNG_VERIFY_TLS` live in the gitignored `.network`, and
so does `TAVILY_API_KEY`: the Model Network tab is their ONLY editing surface
(`SERVER_HTTP["env_panel_hidden_prefixes"]` withholds `TAVILY_`/`SEARXNG_` from
`GET /env` AND `GET /network-config`, so the Model Config tab — `config.tabs.env`,
renamed from Environment Config — never shows a second, drift-prone editor; writes go
through `PUT /network-config`, reads through the state payload's `env` block,
and the Tavily VALUE never leaves the server). They are read at BOOT, so the panel's save says so — while the
per-session radio applies at once.
`GET /sessions/search_backend` answers the panel's read model (choice, effective
backend, `pending`, both providers' availability and SearXNG's status) and
tolerates an EMPTY `session_id`, because the panel is a settings tab that opens
without a session too. `scripts/dev/mock_searxng.py` implements exactly the call
the provider makes, for exercising the fallback end-to-end without a real
instance (and without a Tavily key: point `SEARXNG_URL` at it and set
`TAVILY_API_KEY` to a dummy to watch the downgrade fire).

## GraphRAG Query Paths (`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py`)

The vendored LightRAG retrieves entities/relations by vector similarity and leaves
multi-hop joins to the LLM, so a bridge entity outside top-k makes a relationship
question unanswerable by traversal. `path_search.py` adds the explicit layer
(the vendored tree only gains a dispatch hook in `operate.py`):

- **Endpoint resolution** — exact graph node name → graph-label containment
  (`Kepler-7 launch pad` → `Kepler-7 Launch Pad`) → entity-vector recall keyed by
  `compute_mdhash_id(name, prefix="ent-")` (the vdb keys are hashes, not names —
  a raw-name `get_vectors_by_ids` silently returns nothing).
- **BFS** — all simple paths up to `GRAPH_RAG_PATH["max_depth"] = 3`, ordered by
  `(hops, -average edge weight)`, capped at `top_k_paths = 10`, with a
  `max_visit_nodes` budget and a `max_frontier` per-layer cap; a path never
  repeats a node.
- **Beam fallback** — only when BFS finds nothing: bidirectional,
  embedding-guided, `beam_width = 5`, `beam_max_hops = 5`, score =
  cosine(neighbour, opposite endpoint) + `beam_edge_weight × edge weight`.
- **Modes** — `mode="path"` searches paths exclusively and falls back to
  `hybrid` recall when none exists (never an empty context); `mix`/`hybrid`
  queries that read as relationship-shaped (four-language patterns,
  `is_relationship_query`) auto-merge a path section. Both add the chain +
  node/edge descriptions + the traversed edges' source chunks to the prompt and
  the structured raw data (`path_info` metadata). Tunables live in
  `config/features/agent_side/graph_rag_path.py::GRAPH_RAG_PATH`.
- **Env defaults belong in `graph_rag/__init__.py`**, before the vendored import:
  `QueryParam` and the LightRAG dataclass read `TOP_K` / `CHUNK_TOP_K` /
  `COSINE_THRESHOLD` / `MIN_RERANK_SCORE` (tuned to 20 / 12 / 0.4 / 0.5) and the
  graph caps into class-level defaults at import time; setting them in `base.py`
  after its own LightRAG import never took effect.
- **Sparse recall is blocked**: `models/embed_model/text/core.py::CustomEmbedding`
  is dense-only (llama.cpp `create_embedding` / a remote `/embeddings`), the vdb
  is one HNSW cosine index, and `EmbeddingFunc` returns one `ndarray`; BGE-M3
  sparse would need FlagEmbedding/PyTorch or a sparse endpoint. FTS5/BM25 remains
  the documented future option for rare ID/version strings.
- **Measurement**: `evals/graph_rag/multihop_bench.py` (20 docs, 102 nodes / 106
  edges, 6 questions, deterministic bridge-token scoring) reports bridge recall
  and context size per mode; `evals/graph_rag/suite.py` stays the single-hop RAGAS
  regression gate. Measured after the change: bridge answer recall 0.875 → 1.000,
  total context −44% (`mix`) / −85% (`path`), path latency 2-13 ms.

## Media Pipeline: Compression, Native Reads, History Budget, Artifacts & Image Generation

Every image the agent sends passes one compression cascade
(`pub/func/media/image_compress.py::prepare_for_model`, aligned with ZCode's
`prepareForModel`/`SQ`). The gate is per image: the longest edge must fit
`image_compress_max_dimension` (2000 px), the raw payload must fit
`max_base64_bytes * 3 / 4` (5 MiB base64 → 3.75 MiB raw), and the estimated
tokens — `ceil(ceil(raw_len/3)*4 * 0.125)` — must fit
`image_compress_max_tokens` (25 000). This is a SENDING gate, NOT the
context-window estimator: `pub/func/estimate_tokens.py` keeps its fixed 85-token
placeholder per image and `ContextLimitGuard` keeps using the provider-reported
`usage_metadata.input_tokens`. The cascade tries WebP passthrough when it
already fits, then a format-preserving re-encode (PNG optimize; JPEG quality
80 → 60 → 40 → 20), a resize to the max edge, 75/50/25% downscale steps, and a
hard JPEG-q20 ladder at 1000 → 200 px; when nothing fits it raises
`ImageTooLargeError` and the caller falls back to its text/skill path. Three
sites use it: `server/service/messages.py::_get_content_list` (WS/Tauri sends),
`agent/middlewares/media_pipeline/tool_media.py::_image_block` (tool
screenshots), and `server/trigger/http/image.py::upload_image` (browser-mode HTTP
upload). The `image_to_text` skill downloads remote images through `safe_fetch`
(SSRF guard, DNS pinning, per-hop redirect re-check and a 50 MiB cap) and hands
the file to its own ITTT model; the old `pub/func/media/image.py` download and
base64 helpers had no live caller and were removed — their bare
`requests.get`/`requests.head` path was an SSRF surface. `is_url` is a shape
check only and must never gate a fetch. `image_compress_enabled` turns
the cascade off for byte-exact passthrough.

`read_file` reads media natively instead of handing the model mojibake or a
skill detour:

- **Images** (`.png/.jpg/.jpeg/.gif/.webp/.bmp/.tiff/.tif`) go through the
  cascade, are written to `TEMP_DIR/read_images/<sha256[:16]><ext>` (the skill path's
  input), and are returned as `[text, image_url]` through
  `native_image_content`. The text names the original path and the compressed
  dimensions; a model without vision gets the text plus an `image_to_text`
  instruction. `read_image_max_bytes` (20 MiB) bounds the file before decoding.
- **PDFs** take one of two paths. A model whose declared capability carries
  `pdf` and a request WITHOUT a page range gets the raw document as a native
  block (`document` for Anthropic, `file` for OpenAI-compatible providers). A
  page range (or a PDF-less model with vision) renders pages through
  `agent/tools/pub_base/pdf_render.py` — PyMuPDF when installed, else poppler's
  `pdftoppm`, 100 DPI, `pdf_render_timeout_s` (120 s), at most
  `pdf_max_pages_per_request` (20) pages, each compressed and attached as an
  `image_url` block. Neither renderer installed reports
  `pdf_render_unavailable`; a supported-PDF model without vision that asks for
  a page range gets `pdf_pages_images_unsupported`; a model with neither family
  gets `pdf_not_supported`; `pdf_max_file_bytes` is 20 MiB.
- `ContextEviction`'s `read_file` slicer leaves a BLOCK-LIST result untouched:
  its text is already budgeted by the tool, and slicing `str(content)` would
  embed the whole base64 payload and cut the media block away.

History media is projected against a byte budget at REQUEST time — there is no
checkpoint rewrite and no unconditional strip. The capability scrub
(`scrub_messages`: unsupported families become text placeholders) stays in
`MultimodalProcessor.wrap_model_call` and runs first; the budget half is the
separate `MediaBudgetProjectionMiddleware`
(`agent/middlewares/media_pipeline/budget_projection.py`, registered in BOTH the
main and child chains, so a subagent reading many images is budgeted too). It
keeps every `image_url` / `audio_url` / `video_url` block that fits
`history_media_budget_bytes` (75 MiB, ZCode's `Mui`) choosing newest-first by
message index. The latest real user message's media is PROTECTED
(`preserve_latest_user_media`, resolved through `is_user_message`; a transcript
without `metadata.origin == "user"` falls back to the newest media-bearing
HumanMessage) and is kept even over budget. Only inline data-URL payloads are
measured (decoded size; a remote URL is fetched by the provider and costs zero),
and a dropped block becomes
`[Attached image]\n[Media omitted from provider request … media budget.]` in a
`model_copy` request copy. A session under budget therefore keeps all its
images; the old `_strip_history_images` (which dropped history media after every
text turn) is gone.

Uploaded images are persisted in a content-addressed artifact store
(`agent/tools/pub_base/artifact_store.py`): SHA-256 prefix (16 hex) + media
family + extension, under `SRC_DIR/<session_id>/artifacts/`, written once
(existence dedupe under one process lock) and referenced as
`sherry-artifact://<session_id>/<name>`. `ImageUrlHandler` stores the original
compressed bytes there and puts the URI in `additional_kwargs["images"]` (the
temp copy stays timestamped because the skill path and the temp sweeper expect
it); `GET /artifacts/:session_id/:name` serves it (`server/trigger/http/artifacts.py`,
session-scoped — another session's name is a 404), and the client resolves the
URI through `/artifacts` in `use-chat-media.ts` and in markdown answers
(`ChatBox.vue` runs the answer through `resolveArtifactRefsInMarkdown` before
markdown rendering).
`media_offload` reuses an existing artifact (`find_artifact` by content hash)
instead of decoding and writing a second copy at compression time.
`artifact_store_enabled` (default true) off restores the legacy timestamped
`media/<ts><ext>` copy and the `/media` URL; artifact URIs written earlier stay
readable.

**Image generation** is the reverse direction over the same store.
`agent/tools/image_gen.py::ImageGenerationTool` (`image_generation`, main-agent
only — registered by `build_image_gen_tool`, which returns `[]` unless the
`TTI_*` family names both a model and a key) calls
`models/TTI_model/core.py::TTIModel.generate`. The provider half sends the
OpenAI-compatible Images API request: `model`/`prompt`/`n`/`size` always,
`quality` only when applicable (a legacy `standard`/`hd` is dropped for a
gpt-image model), `response_format="b64_json"` forced for `dall-e-*` and
omitted for `gpt-image-*`/`chatgpt-image-latest`, and the newer-only
`background`/`output_format`/`output_compression`/`moderation` plus DALL·E
`style` routed to the model family that accepts them. A URL response is
downloaded with a 50 MiB cap. `n` is clamped twice — per model
(`IMAGE_GEN_MAX_OUTPUT`: `dall-e-3` 1, `dall-e-2` and gpt-image 10, unknown 1)
and `IMAGE_GEN["max_n"]` (10). Each returned image is persisted with
`write_artifact(..., media_type="image")` (same SHA-256 dedupe and
`sherry-artifact://` namespace as uploads) and the tool answers Markdown
`![generated image N](sherry-artifact://…)` lines the existing gallery/lightbox
renders; a provider/configuration/artifact failure comes back as `Error: …`
text. The provider call runs in `asyncio.to_thread`. Phase 1 is generation only
(`inputImageMask`/inpainting and partial-image streaming are not wired), the
`TTI_*` keys live in `.models` (already present in 模型配置), and the
input-media capability catalog is deliberately NOT extended — output-model
limits live in `IMAGE_GEN_MAX_OUTPUT`.

The same provider backs the `text_to_image` skill's terminal-run script
(`skills/builtin/text_to_image/scripts/core.py`). The terminal tool injects
`SHERRY_SESSION_ID` into every child environment (sync, async and background
spawns — `_child_env`), the script generates through `TTIModel`, stores each
image with `write_artifact`, PRINTS every URI to stdout and reports failures as
`[error] …`; the previous script printed nothing and saved under
`STATIC_DIR/images`, so the agent never learned where the image went.

Tool results render through the same artifact store: `ChatToolCard` extracts
`sherry-artifact://` references from ANY tool result and shows an
`ArtifactImageGallery` thumbnail grid in place of the plain `<pre>` (the
collapsed card shows it too, so a generated picture cannot hide behind the
fold), clicking opens the shared `useImagePreview` gallery, and a collapsed
TURN (`use-chat-turn-fold.ts::classifyTurnFold` → `ChatTurnHistoryStatus`)
peeks up to four of the hidden tool rows' thumbnails beside its expand trigger.
The skill's plain URI lines and the tool's markdown references ride the same
branch.

The end-to-end surface is `tests/agent/middlewares/test_media_pipeline_e2e.py`:
a scripted stub model drives the real `create_agent` graph through server
compression → the artifact store and `GET /artifacts` → `read_file` image/PDF
blocks → the history budget (fit, then a zero-budget drop), with no network.

Chunked media upload (ZCode parity) is the browser/Tauri transport for
attachments over one POST's practical size. `bridge/upload-chunked.ts` opens a
session with `POST /upload/begin?session_id&filename&content_type&total_chunks&total_bytes`,
then posts every chunk as `POST /upload/chunk?upload_id&chunk_index` and finishes
with `POST /upload/complete?upload_id`; a single-chunk payload keeps the
whole-body `/images|/audio|/video/upload` route. Chunks for ONE file are sent
strictly in order — the server (`server/trigger/http/upload_chunked.py`) rejects
a gap (`code=chunkGap`) or a replay (`code=chunkConflict`), so file-level
parallelism lives in `uploadMultipleFiles`/`runPool` (up to
`max_concurrent_files`, 8 lanes), never inside one file. `GET /upload/status`
returns the contiguous received count for `resumeUpload`; `POST /upload/abort`
discards the staging directory. Staging lives in
`TEMP_DIR/upload_chunks/<upload_id>/` with a `meta.json` (session, filename,
content type, totals); `begin` validates the declared size against the per-kind
cap and the chunk count against `ceil(total_bytes/chunk_size)`, `complete`
concatenates, hashes, and writes `<sha256[:16]><ext>` into the SAME per-kind
directory the whole-body route uses — identical bytes reuse one file and URL.
`bridge/upload-cache.ts` hashes each payload with SHA-256 and keeps a 30 s Dexie
`uploadCache` row (`schema v7`, including the live `upload_id`/status so a
refresh can resume), so sending the same bytes twice reuses the first URL;
caching is fail-open. The socket passes the real session id to
`uploadRequestMedia`, which decodes each base64 entry and routes the whole list
through `uploadMultipleWithCache`; `uploadBase64ToUrls` remains the whole-body
fallback.

Markdown images are a gallery: after sanitization `safeHtml.ts::markMarkdownImages`
marks every `img` outside a link/button (class `markdown-image`, `data-act="image"`,
`role=button`, `tabindex=0`, aria label, loading/error classes), and the
delegated click/keyboard handler collects the `img.markdown-image` elements in
the same `[data-message-id]` bubble and calls
`useImagePreview.openGallery(items, startIndex)`. The existing
`ImagePreviewOverlay` now renders previous/next buttons, ArrowLeft/Right,
a `current / total` counter, and cycles its tab stops; `openPreview(src)` stays
for single-image consumers (attachment thumbnails, Mermaid figures). Loading
images carry `.markdown-image-loading` (shimmer in `assets/css/main.css`), a
broken one gets `.markdown-image-error`. Alt text/`src` are untouched.

## Multimodal Capability Catalog (`config/model_capabilities.py`)

The media pipeline's auto mode resolves each media family through one cache
(`agent/middlewares/llm_capability_cache.py`) in this order: the tracked
`config/model_capabilities.json` catalog (overlaid by the `model_capabilities`
object in `sherry.jsonc`) → the learned labels in
`src/data/model_capabilities_runtime.json` → `"auto"`. A DECLARED model is
answered without probing (and `set_capability` refuses to override a
declaration; the user override is the correction path); an undeclared model is
probed once and its `supported`/`unsupported` result is persisted. The
success path of a native call writes `supported` for still-`auto` families
(silent blindness still writes `unsupported`). `pdf` is a first-class family
(`document` / `file` blocks, no skill fallback): an unsupported PDF is scrubbed
to a text placeholder telling the user to supply images or text. The catalog is
shipped via `packaging/build_backend.py`'s DATA list; editing the JSON changes
the routing without a code change.

## URL Fetching (`agent/tools/web/web_fetch.py`)

`web(action="fetch", url=…)` reads ONE http(s) URL and hands it back as markdown
— the companion to the `search` action (search finds URLs, fetch reads one).
The internal handler remains `web_fetch`; the model sees only `web`. Two branches:

- **public** (default): `is_public_url` (its own DNS resolution) then
  `safe_fetch` — the same SSRF guard + DNS pinning + per-hop redirect re-check
  the media pipeline uses; the body is capped at
  `TOOLS_TIMEOUTS["web_fetch_max_bytes"]` (10 MiB) and the fetch at
  `web_fetch_timeout_seconds` (30 s);
- **local / private** (`localhost`, literal private / loopback / link-local
  IPs): REFUSED unless `SHERRY_WEB_FETCH_ALLOW_LOCAL=1` (tracked `.env`,
  default 0, read per call). Then httpx does the fetch (`verify=False` — dev
  servers and self-signed certs — with a 5-hop redirect cap and a 10 s budget).
  Address classification is literal-only: a public hostname resolving to
  127.0.0.1 still goes down the public branch and is refused there, so the
  switch can never turn a public-looking name into a local fetch. This is the
  deliberate escape hatch for debugging a dev server the agent is running; the
  switch reaches every service this machine can see.

Both branches share the tail: a non-HTML body (JSON, plain text) is returned
VERBATIM (html2text would escape and reflow it), HTML goes through `html2text`
(scripts/styles/noscript stripped first; a tag-stripping fallback if the import
ever fails), and the output is capped at
`TOOLS_TIMEOUTS["web_fetch_max_output_chars"]` (50 K chars) — the context
eviction layer is the second net for whatever still arrives oversized. The tool
is in the `web` catalogue group with `idempotent: False`; it is not
`main_only`, but a specialized child receives it only through the merged `web`
name on the `researcher` / `librarian` allow-lists. Tests:
`tests/agent/tools/test_web_fetch.py` (handler) and
`tests/agent/tools/test_web_tools.py` (merged surface).

## Log Tracing & the Trajectory Ledger (`server/service/trajectory_store.py`)

A turn is one greppable unit. `turn_runner.WsTurnExecutor._drive` opens
`turn_scope(turn_id, session_id)` around the whole turn — a
`logger.contextualize` scope (every log line in the turn carries both ids,
including the middleware chain, tool calls, LLM retries and compaction) AND a
contextvar the frame projector reads. The WS resume path opens the same scope
with its own fresh turn id, and `_execute_subagent` rebinds the CHILD's identity
(child session key + its own turn id) so a subagent's lines never carry the
parent's. `logs/logger.py` adds a JSONL twin of the full log
(`logs/output/json/json_*.log`, `serialize=True`) so
`jq 'select(.record.extra.turn_id == "…")'` pulls one turn out.

`trajectory_events` (SQLite, `SESSIONS_DIR/trajectory.db`) is the structured
per-turn timeline for the UI: `ServerStreamTurn._project` hooks the stream's
frame yield sites and upserts `tool_start`/`tool_end` into ONE row per tool call
(deterministic `event_id`, `json_patch` merge: args from the start, result +
duration + error from the end), the turn scope records `turn_start`, the stream's
completion records `turn_end` (total ms + TTFB), and agent-side producers
(Summarization's compaction) reach the ledger through
`runtime.hooks.RECORD_TRAJECTORY_EVENT` (registered at server assembly) —
`agent/**` never imports the server module. `GET /sessions/:session_id/trajectory`
(`server/trigger/http/trajectory.py`) reads a turn back (`turn_id`, `limit` ≤ 500,
`offset`); writes are per-session pruned to `TRAJECTORY["max_turns_per_session"]`.
Everything in the ledger is fail-open: a metrics write never breaks a turn.
PTC's standalone-todolist synthesis reads the same ledger through
`runtime.hooks.READ_TRAJECTORY` (also registered at server assembly), so
`agent/**` stays free of `server/**` imports on the read path too.

The message store now carries the same identity: `messages.turn_id` (additive
`TEXT` column + a partial `(session_id, turn_id)` index) is stamped by
`_persist_batch` from the server-owned `current_turn_id` contextvar through
`runtime.hooks.GET_CURRENT_TURN_ID` (`context_engine` never imports `server`).
Every persist batch of one conversation turn therefore shares the uuid while
keeping its own per-batch `turn_num`; the same values also ride on
`BaseMessage.additional_kwargs["turn_id"] / ["turn_num"]`. A missing hook or an
inactive scope stamps `""`; rows written before the column stay `NULL`. This is
the join key between `messages` and `trajectory_events.turn_id`.

## Agent-Controllable Browser (`config/features/infra_side/browser_agent.py`)

Opt-in and OFF by default (`SHERRY_BROWSER_AGENT_ENABLED=1` + restart; the
「Model Config」 panel grows a `SHERRY_BROWSER` group for its switches (they live in
`.network`)). With the feature off no browser tool is registered, every
`/browser/*` route answers 404 and no Chromium is ever spawned.

**Server side** — `server/service/browser_cdp.py` is a thin CDP transport (one
WebSocket, JSON-RPC ids, flat sessions, _droppable_ screencast events) plus the
launcher: it probes `--no-sandbox` last (the first attempt is capped at 6 s so a
host without user namespaces pays seconds, not the whole launch budget) and
honours `SHERRY_BROWSER_HEADLESS` (default: headed when a DISPLAY exists). The
process singleton `browser_manager/` (the split package; the concrete class lives in `_manager.py`) keeps pages per session, stores snapshot
refs SERVER-side (cleared on navigation), bounds every verb (timeouts, element /
text / screenshot caps), evicts the LRU past `max_pages`, reclaims pages unused
for `idle_timeout_s` unless a panel is watching them, and reaps its Chromium on
exit (`shutdown_browser_blocking` signals the exact PID). The debug port never
leaves the process: `status()` reports the page count, never the port, and the
devtools frontend is built in-process.

**Routes** — `GET /browser/status`, `POST /browser/page|navigate|close` (the
panel's HTTP face) and the live channel `/browser/ws` (gateway token + login
ticket): screencast frames out, `nav`/`reload`/`back`/`forward`/`viewport`/
`input`/`watch`/`devtools` in. A user-initiated navigation reaches the address
bar through `Page.frameNavigated` (a `chrome-error://` page keeps the URL the
user asked for); the screencast stops when nobody watches a page.

**Agent side** — the merged `browser` tool (action =
navigate / snapshot / click / type / press / scroll / screenshot / console /
network / hover / select / check / drag / upload / wait / get / check_state) lives in the
`browser` catalogue group, is MAIN-AGENT-ONLY (`metadata["scope"] =
"main_only"` — the subagent tool policy drops it unconditionally), and is taught
by the `browser` playbook skill (`skills/builtin/core/browser/SKILL.md`,
scriptless, hidden from the index while the feature is off). The seventeen verbs
are thin handlers over the same manager; the original `browser_*` classes remain
internal handlers and are exposed only by `build_legacy_browser_tools()` for
tests. The element verbs share one contract: the snapshot's ref resolves to its
server-side LOCATOR (a ``{tag, index, descend}`` chain, one step per root hop —
not an xpath, which cannot cross a shadow boundary or a frame), one
`Runtime.evaluate` round trip performs the action or reads the property, and the
failures are the same readable "take a fresh snapshot" refusal. The snapshot
walk PIERCES open shadow roots and same-origin iframes (a component library's
real controls live there), and the coordinate verbs add each frame's offset so
hover/drag land on the right pixel; a CROSS-ORIGIN frame's `contentDocument` is
null, so its content stays outside the snapshot — the documented boundary.
Legacy string refs (an xpath) are still accepted by the resolver. `drag` additionally dispatches real
mousePressed/mouseMoved/mouseReleased events between the two refs' centres (a
pointer drag; an HTML5 dragstart/drop handler may not fire), and `upload`
resolves the element to an `objectId` and calls `DOM.setFileInputFiles` (at most
20 files; every path must exist INSIDE the session's project directory, its
session directory or `TEMP_DIR` — an upload sends file content to a page, so an
arbitrary path would be an exfiltration channel the path gates never see).
`wait` polls every 100 ms against
`wait_default_timeout_s` (5 s default, capped at 120), and `get` /
`check_state` read text / html / value / attribute / rect and the boolean state
(visible, hidden, enabled, disabled, checked, unchecked, editable, focused).
With `SHERRY_BROWSER_AUTO_SCREENSHOT=1` a page-changing verb's successful text
result becomes `[text, image_block]` — the capture is bounded by
`auto_screenshot_max_bytes` (512 KiB) and any failure is silent (the verb's own
text is the answer); the switch is off by default.

**Passive debug capture** — controlled live by the App Config key
`browser.debug_capture` (系统配置 → 应用配置; `SHERRY_BROWSER_DEBUG_CAPTURE`
overrides it for one launch), every ordinary page enables `Runtime.enable` /
`Network.enable` / `Log.enable` through `_BrowserDebugCaptureMixin`.
`Runtime.consoleAPICalled`, `Runtime.exceptionThrown` (text + up to 10 stack
frames) and `Log.entryAdded` land in per-page ring buffers
(`debug_buffer_max`, 200); `Network.responseReceived` keeps only status >= 400
and `Network.loadingFailed` resolves its URL through the `requestWillBeSent`
map — headers, cookies and bodies are never read. WebSockets are captured as
ONE row per connection (`webSocketCreated`, mutated by
`webSocketHandshakeResponseReceived` / `webSocketFrameSent` /
`webSocketFrameReceived` / `webSocketFrameError` / `webSocketClosed`): the row
carries the handshake status, lifecycle phase and frame COUNTS — frame payloads
are never read, matching the no-headers/no-bodies rule. A main-frame
`Page.frameNavigated` and every explicit navigate / history move clear the
buffers. `browser(action="console")` reads console output plus uncaught
exceptions (level filter, optional exceptions), `browser(action="network")`
reads failed requests and WebSockets (`min_status`, `include_failures`,
`include_websockets`); with the switch off both answer a disabled notice
instead of pretending the page was quiet.

Since the 2026-11-09 audit (H5) navigation and reads reuse the
`web(fetch)` SSRF verdict: `agent/tools/browser/tools/_shared.py::validate_navigation_url`
allows http(s) only, refuses local/private/metadata targets unless
`SHERRY_BROWSER_ALLOW_LOCAL=1`, and resolves public names through
`is_public_url`; the final URL after a redirect is re-checked, and
snapshot/screenshot/evaluate/get re-check the page's ACTUAL URL before returning
content — a blocked page is parked at `about:blank` and the result is withheld.
`browser(action="screenshot")` writes a PNG and
returns **the image itself** when the serving model reads images natively
(`media_pipeline/tool_media.py::native_image_content` — the `image_to_text`
skill is the fallback for a model without vision, never the route a
vision-capable one takes; the per-request capability scrub and the retry
fallback strip the block again for a model that turns out blind, and the
request-time history media budget drops it only once the session's retained
images exceed the byte budget); `browser_evaluate` stays a separate tool and registers only
with `SHERRY_BROWSER_ALLOW_EVALUATE=1`.

**Panel** — `BrowserPanel.vue` picks CDP mode from `/browser/status` and falls
back to its iframe mode otherwise (`composables/browser-channel.ts` owns the
socket). Free size drives REAL device emulation
(`Emulation.setDeviceMetricsOverride`) and pointer coordinates map through the
emulated viewport, never through the screencast frame's pixel size (Chrome's
mobile emulation reports its own scale, measured 393x852 -> 554x1200); Open DevTools
Tools opens the inspector as a page the panel watches. There is NO approval gate
on browser actions — the panel IS the human's window on the same page (ZCode
parity); the external-path HITL gate still covers `terminal`/skills.

## Stream Broadcast & Reconnect Resume (`runtime/session/ws_push.py`)

Every streamed frame fans out to **all live sockets of the session** at send
time (`runtime/session/ws_push.py::broadcast_to_session`, called by the two
`StreamDriver.send_frame` sites and the ~14 push sites: turn errors, taskflow
progress, todo pushes, web-search fallback, background-terminal exits, subagent
events, heartbeat/cron pseudo-sessions). Process-level work that is NOT
session-scoped uses `broadcast_to_all` instead (every registered socket,
whatever its session; model download progress is its first consumer). The
registry keeps a per-session bag
(`relation_register.session_id_to_websocket_ids`, 1:N, ordered) plus the 1:1
"newest socket" view; a failed send prunes only that socket. **There is no
replay log and no per-client queue**: each frame reaches each socket exactly
once, and a socket that connects mid-turn receives only frames produced after
its registration.

A viewer that drops mid-turn reconnects and makes ONE HTTP request instead of
a WS snapshot frame: `GET /get_history_by_turn_page?...&include_active_turn=1`
returns `{messages, active_turn}` (without the flag the endpoint keeps returning
the plain row array). `messages` carries every turn that completed while the
socket was down, so no answer waits for the current turn to end; `active_turn`
is `active_turn_snapshot()`'s `{text, has_reasoning, seq, turn_id, turn_num}` or
null. While that request is in flight the socket HOLDS every inbound frame
(`AgentSocket.holdFrames`, capped at 1000, oldest dropped); on the response the
client merges history, applies the snapshot to its turn's row (by `turn_id`,
else `turn_num`, else a new AI row), records the watermark and releases the
queue. A held frame is dropped only when its `turn_id` matches the snapshot's
and its `seq <= snapshot.seq`: the watermark is PER-TURN (each `StreamTurn`
restarts `seq` at 1), so a new turn can never be mistaken for old data. Every
stream frame — chunks and the driver's `turn_started` / `done` /
`hitl_request` / `error` / `stopped` — carries `turn_id`; the client routes by
it, and a late `done` of a previous turn does not settle the current one. The
wait is bounded at 10 s: on timeout the response is gated out of the chat merge,
the queue is released without a watermark, and terminal frames or the busy
watchdog settle the turn. Only a send that already received a chunk can be
concluded as ended-while-disconnected; a pre-chunk send is re-sent (deduped by
`msg_id` while ACTIVE, and also against a recently `DELIVERED` row so a replay
that arrives after the turn finished cannot start a duplicate turn) and stays
pending. The old `resume_stream` WS handler and its
`stream_resume` reply are retained as a legacy fallback, but the client no
longer sends that frame. This snapshot + per-turn `seq` pair is Sherry's
stream-recovery anchor: it restores the text tail without replaying any frame,
while committed tool calls stay queryable in the per-turn trajectory ledger
(`GET /sessions/:session_id/trajectory`; hook events and frame projections share
ONE per-turn sequence — the hooks used to write `seq=0`, so every hook event
sorted before the turn's first frame — timestamps carry milliseconds, and a
failed stream records an `error` event before re-raising, because a timeline
that simply stops reads as "still running"). Because the turn keeps running when
its last viewer disconnects (the socket release no longer cancels it), the
reconnect resumes the SAME turn. Inbound frames are also checked against the
socket's registered session (`_frame_session_allowed`) so one session's socket
can never read another's.

The per-turn trajectory ledger also has a UI consumer: `TrajectoryPanel.vue` is
a SESSION-scoped right-sidebar tab (`right-sidebar.ts` kind/scope, opened from a
tool card's history button or `ChatBox.vue::openTrajectory`). It consumes the
existing `GET /sessions/:session_id/trajectory` only — no backend change —
groups rows by `turn_id`, re-sorts each turn by `(ts, seq, event_id)` (rows
can share a `ts` at millisecond precision, so the server order alone is not
total), and caps at two 500-row pages. It renders tool rows
(name/status/duration/args/result) and lifecycle rows (compact / model_retry /
invalid_tool_call / turn_start / turn_end) with a kind badge; search is
filter-style with an n/m counter, folding is two section switches plus
expand/collapse-all, and a turn menu filters one turn. The pure helpers live in
`client/app/composables/use-trajectory.ts`; `fetchTrajectory` is in
`bridge/session.ts`. No polling and no virtual scrolling in v1.

The ledger's SECOND consumer is the agent-activity tab
(`SubagentActivityPanel.vue`, a SESSION-scoped right-sidebar kind opened from a
`TasksButton` row). It shows ONE sub-agent run: a header (status badge, role,
depth, agent id, ticking elapsed), a **Live** tab (`SubagentTrajectory.vue` —
the CHILD session's ledger over the trajectory WS channel, below), a
**Summary** tab (the
run record: status / role / depth / timestamps / outcome / reasons / delivery,
the full task and the result text capped at 4000 chars) and a **Steer** tab
(`POST /subagents/steer` with `new_instructions`, enabled only while the run
still owns a slot — `isRunning`, i.e. RUNNING or INTERRUPTED — and disabled with
an explanation otherwise). The run id rides the TAB PAYLOAD (`{runId}`), so two
runs open as two tabs (the store's dedupe includes `runId`); `activeActivityRunId`
mirrors the tab currently shown and is cleared on unmount. `TasksButton` renders
the session's agents ZCode-directory style (status glyph / role / task summary /
elapsed) plus a collapsed **Ended** slice (outcome + relative time, newest 20);
both lists hand the jump to the page, which opens this tab. The popover's footer
also opens the **session activity overview** (`SessionActivityPanel.vue`, the
same SESSION scope): three collapsible sections — TaskFlow (per-flow progress
bars + a jump to the board), sub-agents (active runs, a row opens its activity
tab) and foreground tools — aggregating the taskflow / subagent / commands
stores.

The **trajectory WS channel** (`server/trigger/ws/trajectory_ws.py`) makes the
live view event-driven: it registers the `runtime.hooks.TRAJECTORY_EVENT_PUSH`
hook and `TrajectoryStore.append` resolves it after each successful upsert (the
clipped payload is re-parsed; an oversized one rides as `{"truncated": true}`),
fanning the row out to the sockets subscribed under that session id — each
socket routes by `?session_id=` (Robyn's WS adapter has no path params) through
the shared `WSPushChannel`, which gained an optional routing key while the
existing global channels keep `key=None`. The ready frame carries the newest
100-event snapshot as gap-fill (the factory runs AFTER subscribing, so nothing
slips between snapshot and subscription), and the client
(`composables/use-trajectory-stream.ts`) merges by `event_id`: a tool call's
`tool_start` and `tool_end` share the upsert key, so the end's
result/duration folds into the start's args while the FIRST seq/ts wins
(mirroring the ledger's `ON CONFLICT`). A dropped socket reconnects after 2 s
and the new ready frame gap-fills. The main session's `TrajectoryPanel` is
still HTTP-on-demand (a deliberate follow-up, not an oversight).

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
| `config/features/agent_side/` | 61 per-object TypedDicts (summarization, guardrails, tool_result_eviction, iteration, delegation_pressure, taskflow_infra, todolist_infra, tools_timeouts, step_judge, completion_judge, evidence_ledger, evidence_cross_session, evidence_regression_gate, subagent_isolation, tool_parallel, image_gen, high_risk_guard, ...) |
| `config/features/infra_side/` | 32 per-object TypedDicts (gateway, auth, bus, http_upload, retry_backoff, server_http, ws_stream, input_queue, heartbeat, cron, skill_scanner, mes_memory, curator, web_search, model_pricing, model_downloads, local_daemons, ...)                         |
| `config/features/__init__.py` | Aggregator — all 93 TypedDicts + instances re-exported                                                                                                                                                                      |
| `config/path.py`              | All filesystem paths (ROOT_DIR, SKILLS_DIR, WORKSPACE_DIR, ...)                                                                                                                                                             |
| `config/schema.py`            | Pydantic Config (SHERRY_ env prefix, mostly unused at runtime)                                                                                                                                                              |
| `config/sherry_settings.py`   | sherry.jsonc loader (TOOL_CALL_TIMEOUT_MINUTES, LOG_LEVEL, curator._; LangSmith moved to `.network` / `config/network_settings.py`)                                                                                                                                          |

## Code Graph

CodeGraph MCP (`@colbymchenry/codegraph`, wired in `opencode.json`) indexes the repo into `.codegraph/codegraph.db` (gitignored) — a 20-language AST knowledge graph (Python/TS/Rust full; `.vue` gets no AST). One MCP tool, `codegraph_explore`, returns verbatim source + call paths (dynamic dispatch included) + blast radius. Auto-syncs on file events (2s debounce). CLI: `codegraph query|explore|callers|impact|status`. Rebuild index after big restructures: `codegraph init`. It is a snapshot — verify against source when editing.

## Code Intel Graph & Wiki Export

`agent/tools/code_intel/` now carries four edge families, all resolved by the same
two-pass name resolution (`indexer.py`): `call_edges` (unchanged), plus the
parallel `import_edges` / `inherit_edges` / `mixin_edges` tables created with
`CREATE TABLE IF NOT EXISTS` (an old index DB is upgraded in place — C1). The
extractor (`extract.py`) records Python imports/inheritance, TS/TSX named/default/
namespace imports plus `extends`/`implements` (interfaces are symbols), Rust
`use`/trait bounds/`impl Trait for Type`, and Go import paths + struct/interface
embedding. Module-scope edges use `importer_id = 0`; named-edge resolution prefers
the file's own language so a TS `Base` never links to a Python `Base`.

The RESEARCHER surface gained one tool, `path(symbol_a, symbol_b)` — a directed
bidirectional BFS over all four families (forward from A, backward from B,
`code_intel_call_graph_max_depth`) returning hops with `edge_type` and
`confidence` (`EXTRACTED` = resolved, `INFERRED` = name-only). It is an
independent implementation; `impact()` is untouched (C2) and still returns its
`depth` + `via` BFS view. `CalleeInfo`/`CallerInfo` gained a derived
`confidence` field alongside the unchanged `resolved` bool. Query-only methods
(exposed to the agent through `explore`/`path`, not new tools): `imports_of`,
`importers_of`, `inherits_from`, `subclasses_of`, `mixins_of`, `mixins_in_by`,
`god_nodes` (pure SQL degree) and `communities` / `community_of` (networkx
Louvain on demand with a connected-components fallback when networkx is absent).
The tool name is `path`; the tool set is `scope=code_intel` and never joins
`_MAIN_TOOLS_BUILDERS` (C5).

`CODE_INTEL_ROLES` (`agent/tools/subagent/types/functional_role.py`) is the
single source of the tool face and its prompt section: **researcher, librarian,
executor and general** get the tree-sitter suite plus the nine LSP tools
(`lsp_hover` is the addition); reviewer and the main agent do not. The four share ONE injected set — the role
branch is prompt-only: `CODE_INTEL_WRITE_ROLES` (executor/general) may pass
`dry_run=false` / `write=true` to apply a rename or formatting edit, while the
read-only roles are told to stay in preview mode (the tool defaults remain
preview). A write role does lightweight lookups directly and still spawns a
researcher for a heavy investigation; the single-hop spawn allow-list is
unchanged because code-intel is local analysis and never spawns a child. The LSP
manager's shared pool is `lsp_max_concurrent_servers = 3` to absorb the extra
roles; `lsp_idle_shutdown_s` stays 300.

**Edit-time consistency and auto-diagnostics (2026-11-12)** — `LSPClient`
`sync_document` sends `didOpen` / `didChange` (FULL text) + `didSave`;
`patch_file`, `write_file`, `lsp_format(write=true)` and direct-file
`ast_grep_rewrite` call `agent/tools/pub_base/lsp_sync.py`, which pushes the new
bytes only to an ALREADY-ACQUIRED server (`LspServerManager.peek`; no server is
started, so LSP stays lazy). Identical content is a no-op, which also lets
`lsp_diagnostics` return its cache without waiting instead of depending on the
server republishing an unchanged file. `lsp_diagnostics` refreshes the server
from disk and waits for a NEW publish generation
(`diagnostics_generation` / `wait_diagnostics_since`), so an edit is never
analyzed as the previous version. A process-level registry
(`agent/tools/code_intel/lsp/diagnostics.py`) aggregates publishes per file,
tracks delivery per SESSION, and resets delivery only when the diagnostic
content actually changed; the `lsp_diagnostics` reminder source (priority 84,
`transient`, error severity only, capped by files/errors, session-root scoped)
injects the undelivered errors once per generation. The same edit path schedules
a debounced background diagnostics pass (`AUTO_DIAGNOSTICS_*` in the LSP
config) that appends an evidence row (`kind="lsp_diagnostics"`, `auto=true`);
`taskflow(action="finish")`'s regression gate replays those rows through
the LSP client (not the shell allowlist): pass → `unmark`, fail → `broken`, no
server/timeout → skipped. Robustness: a crashed server is restarted at most
`lsp_max_restarts` (default 3) times before the tools degrade to
tree-sitter/grep, and `-32801` ContentModified is retried with 500/1000/2000 ms
backoff (`lsp_content_modified_max_retries` / `_backoff_s`).

**LSP configuration layers (2026-11-12).** The server table is a three-layer
merge (`agent/tools/code_intel/lsp/config_merge.py`): builtin
`LSP["lsp_supported_servers"]` → skill `<skill_dir>/lsp.json` (only under a
`SKILL.md` in builtin/auto/plugins) → project `<project>/.sherry/lsp.json`,
precedence left-to-right with WHOLE-spec replacement. `effective_lsp_servers(root)`
returns `servers` + `sources` + the merged `enable` list + validation errors;
reads are mtime-cached. Every declaration is validated (bare executable
`command[0]`, shell-free argv, dot-prefixed extensions, bounded sizes/items);
the binary is still chosen only by the five-tier resolver, so a declaration
cannot inject an arbitrary path. The LSP tools acquire servers in the session's
PROJECT root (not the process cwd), which is the same key `pub_base/lsp_sync.py`
and the finish-time diagnostics replay use. The HTTP face
(`server/trigger/http/lsp_config.py` + `server/service/lsp_config_service.py`)
serves GET `/lsp/config`, GET/PUT/POST `/lsp/config/project` (POST = uploaded
JSON text), DELETE `/lsp/config/project/language` and POST `/lsp/config/test`
(a one-shot real `initialize` probe). The frontend is 系统配置 → LSP / 代码智能
(`LspConfigSection.vue`): a read-only builtin/skill table with installed state,
an editable project table, add/delete, `lsp.json` upload, and per-server test.
`config_merge` never starts a server; the tab's test button does, bounded by
the LSP start timeout and shut down immediately.

Kill-criteria decisions (2026-11-12): browser capture has no per-site opt-out —
the browser feature is itself opt-in and `SHERRY_BROWSER_DEBUG_CAPTURE=0` is the
global isolation switch; passive injection is already narrowed to error
severity, the session's project root and files/error caps (narrow it to the
current file only if noise appears); auto-diagnostics never starts a server at
edit time, so there is no cold-start stall, and the finish replay covers a
project whose server was reaped; a project with a false-positive-heavy checker
turns the evidence rows off with `AUTO_DIAGNOSTICS_ENABLED=0` (the passive
reminder keeps working). Wiki: `wiki/debug-loop/`.

`skills/builtin/code_wiki/scripts/core.py::export_wiki_from_index(repo_name,
db_path, index_truncated=...)` turns a code_intel SQLite DB into a
deterministic, zero-LLM wiki (README/architecture/modules/class-diagram +
state); `sequences.md` stays LLM-owned (runtime flow is not in an AST). It is an
independent entry point — `init_repo_wiki` and the other path helpers are
unchanged (C6) — and returns `{"fallback": True, "reason": ...}` for a
missing/empty index or unsupported languages. Caps live in `SKILLS_TOOLING`
(`code_wiki_export_*`). Three scope rules keep the output honest on a large
repo: a capped index samples EVERY top-level directory instead of the first N
ids; tests/, vendor/ and test files are excluded from the wiki (README/state
report the excluded count); and `index_truncated=index.truncated` is threaded
from the indexer so a time/file-cap partial build is labelled TRUNCATED instead
of looking like full coverage. Community names use the deepest shared
directory (`agent-tools-subagent`, `client-app-composables`), with
`<top>-misc` for cross-directory communities.

## LLM Wiki Graph Layer

`skills/builtin/llm_wiki/` keeps markdown as the source of truth and adds a
derived graph at `src/data/wiki/.wiki_graph.db` (`scripts/graph.py`): nodes for
file stems and link targets, edges for `[[wikilinks]]` (`[[Target|INFERRED]]`
carries the tag; a plain link is EXTRACTED), inline links, code-span mentions and
optional frontmatter `extracted_relations`; `extracted_entities` adds nodes.
`build_wiki_graph(force=False)` is incremental by file mtime, removes deleted
files' nodes/edges, and never touches the existing `save_source`/`search_wiki`/
`lint_wiki` signatures (L1). `scripts/graph_query.py` exposes `path` (undirected
bidirectional BFS), `god_nodes`, `explain`, `communities` (networkx Louvain or
connected components) and `query_graph` (ASCII words + CJK bigrams → node recall
→ 1-hop subgraph; no jieba dependency). `scripts/ingest.py::save_binary_source`
adds PDF (pypdf → pdftotext → mineru), image, audio, video, docx/xlsx (stdlib
ZIP/XML readers, no python-docx/openpyxl) and text ingest: one auxiliary-LLM
semantic pass (fail-open), a markdown source with the additive frontmatter, then
a graph refresh. `lint_wiki` appends a `graph` section (connectivity, confidence
split, low-confidence pages, god nodes) after its original ten checks (L7).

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
└── run_tests_split.py        # CI gate: 3-process runner (A=unit, B=integration, C=regression)
```

Markers: `unit`, `integration`, `module`, `system`, `regression`, `llm_e2e` (deselected by default).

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

## Skill Index & Per-Role Visibility (`skills/loader.py`)

`scan_skills()` is the one skill index (`name` / `description` / `when_to_use` /
`when_not_to_use` / `location` / `scope` / `roles` / `active`), cached in
`skills_snapshot.json` (rebuilt at boot by `build_skills_snapshot()` and after
every `skill_manage` write). `get_skills_text` renders the prompt block,
`skill_list` reads the index live (`use_cache=False`), and `skill_view` reads the
target `SKILL.md` directly.

- `scope` (all / main_only / subagent_only) separates the main agent from
  subagents.
- Discovery is root-contained AFTER resolution: `is_allowed_skill_path` resolves
  BOTH the candidate and the skills root before `relative_to`, so a symlinked
  `SKILL.md` or skill directory that lexically sits under builtin/auto/plugins
  but resolves outside the tree is ignored (an unresolvable path fails closed),
  while a symlink resolving back inside — or a symlinked root itself — stays
  allowed.
- `roles` is ORTHOGONAL: a list of functional-role names (general / researcher /
  executor / reviewer / librarian). Absent = every role (the backward-compatible
  default); present = only the listed roles may see the skill.
  `skill_manage._validate_frontmatter` refuses a non-list value or an unknown
  role name; the loader's all-invalid fallback reads as absent (fail-open
  visibility — the write path is the strict gate).
- The role reaches the tools through the spawn tool policy:
  `apply_tool_policy(..., caller_role=...)` stamps `metadata["caller_role"]`
  next to `caller_scope`; `_assemble_child_tools` passes the specialized
  functional role and `None` for the identity GENERAL role (the default
  delegation path keeps the pre-role full view). `skill_list` / `skill_view`
  pass the stamp to `skill_visible_to(skill, caller_scope, caller_role)`;
  `skill_view`'s not-found hints and the delegate `load_skills` validation use
  the same filter. `agent.tools.pub_base.skill_utils.skill_visible_to` and the
  loader's duplicated `_skill_visible_to` are kept in lockstep.
- Builtins tagged today: `multimodal_rag` and `llm_wiki`
  (`[general, researcher, reviewer, librarian]` — every role except the
  executor), `bugfix-contract` (`[executor, reviewer]`). The multimedia chain
  and `code_wiki` stay untagged (all-visible) on purpose. The skill-review
  prompt tells new skills to declare `roles` when the procedure is role-specific.
- `scope` is assigned DELIBERATELY by that same review prompt: omitted by
  default (visible to main + subagents), `main_only` only for procedures that
  depend on main-agent-only capabilities, `subagent_only` only for a pure
  worker playbook. The judge's `scope_valid` field fails a contradictory scope
  (the prompt and the judge came from the pre-role skill index, where auto
  skills silently defaulted to all).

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
- the subagent registry, TaskFlow, todolist and evidence ledger share ONE SQLite file (`src/data/registry.db`, tables `subagent_runs`/`task_flows`/`todos`/`evidence_events`); `server/service/registry_migration.py` copies the legacy per-store DBs into it at boot (column-intersection, type-checked, `*.bak` backup, idempotent). Tests isolate through each store's `_DB_PATH`/`EvidenceLedger.LEDGER_PATH`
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
- `write_file`'s non-`.py` overwrite now runs ONE advisory LSP format pass (`pub_base/lsp_sync.py::format_edited_file`): the ALREADY-ACQUIRED server for the language (never a cold start — a write must not pay a server boot) is asked for `textDocument/formatting` and the edits apply to disk; no server, an unsupported method, an oversized file or any transport failure leaves the file exactly as written, and the write-license revision is taken AFTER the pass so it describes the formatted bytes. `.py` keeps autopep8; append and background paths skip the hook. Tests: `tests/agent/tools/pub_base/test_lsp_write_format.py`. Oversized files add three gates: the input schema refuses binary extensions and blocking device paths before any syscall (a FIELD validator, so the tool node keeps the refusal text instead of a blank "fix the error"); a WHOLE read (offset=1 + the default limit) of a file at or above `TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]` (256 KiB) is refused with its size and an offset/limit hint (a range read is never refused); and at or above `read_file_fast_path_threshold_bytes` (10 MiB) the reader streams `read_file_stream_chunk_bytes` (64 KiB) chunks — incremental decoding, an exact `total_lines`, only the window retained (one clipped line head at most) — returning `oversized: true` + `truncated: true` and NO write license, with `truncated_by_token_cap` separating the token budget from the line window. `_line_token_cost` short-circuits past the per-line cap, so a 500 MB single line costs ~13 600 chars, not 500 million. Its revision rides into the atomic write as `expected_revision`, so a file the session never read is refused and a change landing after the read is refused too; a partial read licenses nothing, `append` alone licenses nothing, a summarized-away read loses its license (`agent/middlewares/summarization/compression.py` drops the license of every read whose `read_file` result the compression discards — the preserved tail's later reads keep theirs, and the scan is fail-open), and a directory/symlink target skips the gate (its write fails with its own error). A GJC LINE SELECTOR rides the `file_path` argument instead (`file_tools/line_selector.py`): `src/app.py:50-200` reads those lines, `:50-200,960-973` several ranges, `:42` one line, `:conflicts` the git conflict hunks (from `<<<<<<<` to its `>>>>>>>`), `:raw` the file without the `N|` numbering — the selector wins over offset/limit, a single range translates into the ordinary pagination machinery (token budget, streaming, whole-read refusal bypass all keep working, and a complete single-range read still licenses), while multi-range/conflict views are discontiguous (`...`-joined, `selected: true`), capped at 2×`file_tools_read_max_limit` lines, clamped past EOF with a hint, and NEVER license a write; the Windows drive-letter colon is safe (the selector is only the LAST colon and only when the suffix matches the grammar, so `C:\file.py` stays a path and `C:\file.py:50-200` splits) and the schema's binary/device check strips a selector first (`archive.zip:10-20` is still refused).
- `terminal` / `python_repl` / ast-grep rewrites bypass all of it (subprocesses take no lock) — that boundary is deliberate, not an oversight.
- the skills index (`<available_skills>`, built by `skills/loader.py::get_skills_text`) renders each skill's `description` plus two frontmatter signals — `when_to_use` (**required** on every skill the skill review / curator create or patch, and now carried by every shipped built-in) and `when_not_to_use` (also present on the built-ins) — all three token-bounded CJK-aware (60/50/50 tokens, `truncate_by_tokens`) and XML-escaped; the client's skill tooltip shows the same fields. The curator writes a second, narrower level into the umbrella BODY: every `##` sub-capability section opens with its own `**When to use:**` line (plus `**When NOT to use:**` when a real exclusion exists), and its deterministic fallback extracts both from the merge reasons.
- a taskflow step may bind skills (`skills: ["browser"]`): `build_task_with_dep_results` (the one task-text builder every dispatch path calls) prepends each SKILL.md via `_skill_prepend.prepend_skills`, mirroring cron's `[IMPORTANT: …]` header + fail-open binding + `bump_use` + injection scan — so the child receives the skill directly and the orchestrator never relays it through its own context. `taskflow(action="plan")`'s planner may emit the field and `taskflow(action="update_steps")` may change it.
- `terminal` accepts a per-call `timeout` (seconds; default `TOOLS_TIMEOUTS["terminal_timeout_seconds"]` = 30, ceiling `terminal_max_timeout_seconds` = 600 via `_resolve_timeout` — 0/negative means 'unset') and a `run_in_background` flag: a backgrounded command returns immediately with a `bg-<hex>` task id, its output goes to a RETAINED file under the session's `evicted/` (`terminal-bg-<task-id>.log`, never a sweepable temp file) and STAYS there after the command exits — the log is the durable record (`terminal_bg(action="output")` reads it while running AND afterwards; only session deletion removes it), the watcher on the server loop announces the exit (WS frame `terminal_bg_exit` + a `background_task` auto-turn). `terminal_bg(action="list"|"output", task_id=...)` (`scope=main_only`, catalogue group `terminal`) is how the agent reads status and a bounded 8 KiB TAIL; the per-session live task count is capped by `TERMINAL_BG` (10), and `purge_session` SIGTERMs a deleted session's running tasks before its folder goes.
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
  `cat .models` and `echo x > agent/core.py` are refused; base64, shell
  variables and runtime-built paths escape that static scan, which is why the
  file tools' gate and the OS sandbox remain the real ones. The read-surface whitelist
  (`SANDBOX_READ_ALLOWLIST`, system trees + `SANDBOX_READ_EXTRA`, else the whole
  fs is readable) is OFF until `scripts/sandbox_smoke.py` passes on a host whose
  sandbox actually runs — the bwrap/seatbelt constructions have never been
  verified on one, while the Windows backend is (its end-to-end tests run on
  Windows).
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
  claims a path); `researcher` / `reviewer` / `librarian` name only the
  sharing/reading pair, so a read-only role never expresses write intent. Both
  switches off ⇒ `build_main_tools()`, the child tool face and
  `GET /agent/catalog` are byte-identical to a build without the feature.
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
- the plan's acceptance is a SYSTEM verify todo (`metadata.kind="verify"`): `_normalize_verify` (service, MAIN-agent only) keeps exactly one as the tail of every non-empty plan (no minimum work-item count), appends it through the store's system-only metadata channel (the model-facing todo schema has no `metadata` field, so it cannot forge one), strips a copied template on `replace`, and removes it (killing its reviewer) when the plan shrinks. `_assert_transition_allowed` refuses to complete it without a linked, finished reviewer and every work todo terminal; a direct cancel is limited to the exhausted-verify flag or a fully cancelled plan. `PlanContinuationEnforcer` treats "verify pending + reviewer running" as a wait (no directive), drives the report read once the reviewer is finished, and treats a run that ended WITHOUT an OK verdict (`budget_exhausted` / `timeout` / `killed` / `error`, and the explicit `unknown`) as `failed` — its report is partial and the directive says so instead of reading it as a pass. After `TODOLIST_INFRA["max_verify_respawns"]` (2) it injects `[SYSTEM DIRECTIVE: VERIFY BUDGET EXHAUSTED]` so the main agent can run the checks itself and cancel (recorded as NOT verified). Failure evidence rides in the model-writable `notes` column; a cancelled verify blocks skill extraction (`_detect_todo_all_complete`), and so does the latest verify being COMPLETED on a non-OK reviewer run (an absent outcome/run stays fail-open).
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
  `newly_ready ∪ all_ready` (`auto_dispatch=True` default; the wider scan is
  `TASKFLOW_INFRA["auto_dispatch_all_ready_on_resume"]`, and
  `auto_dispatch=False` keeps the "unlock only" shape). `taskflow(action="plan")`
  also starts its initial ready set through the same batch path
  (`auto_dispatch_initial_ready`), leaving only dependency-blocked steps parked.
  The TaskFlow board reminder splits ready work by what the model owes: a step
  carrying a persisted `last_spawn_error` is listed as
  `dispatch failed: s1(...) — retry via taskflow(action='dispatch', step_ids=['s1'])`,
  ordinary ready work is only counted (`pending auto-dispatch: N step(s)`), and
  blocked steps are counted + listed with their `block_reason` (plus
  `waiting on upstream: <dep>` when the DAG is the cause; `next:` carries the
  status). Its cooldown shortens to `taskflow_reminder_cooldown_when_ready` (1)
  only while a failed spawn or a DECISION-blocked step (a recorded
  `block_reason`; dependency-blocked is normal mid-run state) is outstanding,
  and with either auto-dispatch wave disabled the old `ready_to_dispatch` /
  `parallelize` wording returns.
  The AI still supervises the exceptions — judge BLOCK, failures,
  planning and the final finish — instead of driving every step. A blocked step
  reaches every channel as `blocked`: `_try_auto_resume_taskflow` reads the
  post-resume step state, remembers a StepJudge BLOCK / caller-declared blocked
  verdict, and the completion notice, third-path marker
  (`[subagent:{name} blocked]`) and sub→sub internal injection all use it (a
  BUDGET_EXHAUSTED goal loop maps there directly). The plan-continuation gate
  sends `[SYSTEM DIRECTIVE: TASKFLOW BLOCKED]` instead of the normal
  continuation when every remaining step is blocked and no todo is actionable,
  naming replan / cancel / resume as the decisions. `taskflow(action="replan")`
  regenerates a flow's REMAINING steps from the goal, the done results and the
  failure reason (transitively invalidated steps go back to `blocked`; bounded by
  `REPLAN_MAX` replans per flow), and `taskflow(action="finish")`
  gained **Gate E** (`_goal_gate`): with a flow description present, an auxiliary
  model judges whether the collected results actually satisfy the goal (fail-open;
  a rejection names `taskflow(action="replan")`).
- TaskFlow dispatch is **serialized per flow** and planning is idempotent:
  `_dispatch.flow_dispatch_lock(flow_id)` (process-local, keyed by loop + flow)
  wraps the manual `taskflow(action="dispatch")` read → validate → spawn → persist body,
  the plan's initial-ready wave and the resume auto-dispatch wave, which re-checks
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
  `TASKFLOW_INFRA["max_parallel_dispatch"]` (2; 1 restores the historical
  sequential behaviour) through `asyncio.gather` + a semaphore — the three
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
- the code-intelligence index follows the SESSION's project directory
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
- the code-intel semantic layer is OPTIONAL and CODE-EMBEDDER-ONLY: BGE remains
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
  `server/service/session_dir_sweep.py` removes `SESSIONS_DIR/<id>/` folders NO
  store references (messages / todos / taskflows / checkpoints all probed,
  fail-open per store; symlinks and folders younger than
  `SESSION_DIRS["min_dir_age_seconds"]` are skipped)
- `.gitignore` line `*.db` ignores all SQLite files — DB files are never committed
- pre-push hook runs basedpyright on the entire diff — must be 0 errors before push
