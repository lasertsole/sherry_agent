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
uv run --no-sync pytest -q -m fsm tests/agent/tools tests/checks/test_check_fsm_coverage.py  # backend tool FSM matrices
uv run --no-sync pytest -q -m fsm tests/test_fsm_secondary_matrix.py  # backend secondary FSM matrices (separate process)
uv run --no-sync pytest -q -m fsm tests/server/queue/test_user_input_queue_matrix.py  # backend queue FSM matrix (separate process)
cd client && pnpm run test:fsm  # frontend FSM matrices
uv run --no-sync python scripts/checks/check_fsm_coverage.py  # FSM coverage ratchet gate (--update re-baselines deliberately)
uv run --no-sync python scripts/checks/check_recovery_coverage.py  # failure-recovery ratchet gate; shards come from `pytest -m recovery tests/recovery` + `cd client && pnpm run test:recovery` (clear temp/recovery-coverage first; --update re-baselines deliberately)
uv run --no-sync python scripts/checks/check_assertion_coverage.py  # tests-must-assert ratchet (CI step)
uv run --no-sync pytest -q -m scenario tests/agent/middlewares/humanInTheLoop/test_user_flows.py tests/skills/builtin/core/test_edge_cases.py  # backend scenario shards
cd client && pnpm run test:scenario  # frontend scenario shards
uv run --no-sync python scripts/checks/check_scenario_coverage.py  # scenario ratchet gate (workflow: coverage-ratchets.yml)
uv run --no-sync pytest -q -m "boundary or property"  # boundary + hypothesis property shards
uv run --no-sync python scripts/checks/check_boundary_coverage.py  # boundary ratchet gate (workflow: coverage-ratchets.yml)
uv run --no-sync pytest -q -m combination  # config/tenant/data/db-state combination shards
uv run --no-sync python scripts/checks/check_combination_coverage.py  # combination ratchet gate (workflow: coverage-ratchets.yml)
uv run --no-sync --group mutation mutmut run --max-children 4  # nightly experimental mutation diagnostic (mutation-coverage.yml; non-blocking)
uv run --no-sync --group mutation python scripts/checks/mutation_stats.py --mutants-dir mutants --output temp/mutation/stats.json  # normalize mutmut meta files (diagnostic)
uv run --no-sync --group mutation python scripts/checks/check_mutation_coverage.py --input temp/mutation/stats.json  # experimental mutation ratchet (not wired into CI)
uv run --no-sync python scripts/trace_bug.py <session_id> [--bug-pattern REGEX]  # merge the trajectory ledger, session logs, handoffs and shadow dirty paths
uv run --no-sync python scripts/check_docs_parity.py # four-language README parity gate
uv run --no-sync python scripts/check_doc_links.py   # Markdown dead-link + anchor gate
uv run --no-sync python scripts/check_doc_language.py # docs carry their own language (en: no CJK; ja/ko: no Simplified-only)
uv run --no-sync python scripts/dev/mock_searxng.py 8888  # throwaway SearXNG stand-in (the exercise-the-fallback instance)
uv run --no-sync lint-imports                        # import-linter contract check
uv run --with ruff ruff check . && uv run --with ruff ruff format --check .  # lint + format
uv run --no-sync basedpyright agent/                 # type check
cd client && pnpm test:unit && pnpm test:integration && pnpm run dpdm  # frontend tests
cd client && pnpm test:e2e:packaged -- --app <deb-extracted>/usr/bin/ema-ai-agent  # packaged WebDriver suite (Linux/WebKitWebDriver)
./scripts/verify_feature.sh                         # one-shot feature verification (--quick client-only; --full mirrors scripts/verify_steps.json / CI full commands)
uv run --no-sync python scripts/check_verify_parity.py  # verify_feature --full vs ci.yml command parity gate
```

## VerifyTodo

When `verify_todo_enabled` is on, the todolist service maintains a final system
verification item for a main agent's plan. Use the existing row, identified by
`metadata.kind == "verify"`. Its display text varies by language.

1. Finish or cancel the work items before closing VerifyTodo. The main agent
   owns acceptance. Check the delivered behavior against the user's goal and,
   when present, the approved Intent Anchor's requirements and exclusions.
2. Record the checks you ran and their observed results. Include `intent_match`
   and `intent_deviations` when checking an anchor. For example, for a session
   reload fix, reopen a saved session and check that the expected messages appear.
3. At completion, the service compares executor handoffs with the evidence
   ledger. A verified contradiction blocks completion. Reopen the affected work,
   fix it and repeat its acceptance check. If the approved plan has changed,
   re-enter plan mode with `replan=True` and obtain approval for the revision.

See the [todo transitions](agent/tools/todolist/service.py) and
[verification gates](agent/tools/todolist/verify_gate.py) for the exact checks,
including the read-only follow-up when shadow git reports changed files.

## Parallel Execution

Batch independent reads and checks when each can run on the same project
state. For example, inspect a component and its test together, then use both
results to decide the edit. Run a test that verifies the edit after saving it.

For TaskFlow, use sibling branches when each has its own inputs, outputs and
acceptance check. Express dependencies in the DAG when one branch consumes
another's output. Order writes to the same file or session state. Run checks
that share a database, port or generated output sequentially unless those
resources are isolated.

Inspect the result of each branch before accepting the combined change. If a
prerequisite fails, fix it and rerun the checks that depend on it. Independent
acceptance checks may run in parallel during VerifyTodo. The main agent reviews
their evidence together. See [tool scheduling and file ordering](AGENTS/middleware.md#tool-parallel-safety-agentsafe_tool_nodepy).

## Directory Structure

| Directory                            | Purpose                                                                                                                                                                              | Key entry point                                      |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------- |
| `agent/`                             | Agent core: middleware chain, tools, subagent system, checkpointer                                                                                                                   | `agent/core.py::built_agent()`                       |
| `agent/middlewares/`                 | Middleware pipeline (summarization, guardrails, HITL, intent, continuation, message_persistence)                                                                                     | `agent/middlewares/__init__.py`                      |
| `agent/tools/`                       | LLM-callable tools (taskflow, todolist, memory, subagent, file, search, ...)                                                                                                         | `agent/tools/__init__.py::build_main_tools()`        |
| `agent/tools/taskflow/`              | Task orchestration engine (DAG, budget, deadline, progress, board, step judge, bounded `aggregate_deps` upstream caps, expectation→actual closure, evidence collector)                                                       | `agent/tools/taskflow/config.py`                     |
| `agent/tools/board/`                 | Persistent cross-session task queue (cards), Dispatcher, sweeper reconcile, board worker context, comments and attachments; reuses TaskFlow/Subagent/lane/coordination mechanisms | `agent/tools/board/dispatcher.py`                    |
| `agent/tools/todolist/`              | Session-scoped todo planning layer                                                                                                            | `agent/tools/todolist/service.py`                    |
| `agent/tools/subagent/`              | Multi-level subagent system (spawn/registry/announce/sweeper, completion judge, functional roles)                                                                                    | `agent/tools/subagent/spawn/core.py`                 |
| `agent/tools/pub_base/`              | Shared tool infrastructure (`BaseSQLiteRepository` for the three SQLite stores, path utils, skill usage, the SQLite evidence ledger/recorder, the content-addressed artifact store, the optional PDF page renderer)                                                                             | `agent/tools/pub_base/sqlite_store.py`               |
| `agent/wrapper/`                     | Graph-level wrappers (repetition guard, context limit) + pluggable registry                                                                                                          | `agent/wrapper/registry.py`                          |
| `agent/state_port.py`                | The transcript port: read the live message list / pending HITL interrupt, heal an interrupted turn (server calls this, never the checkpoint API)                                     | `agent/state_port.py`                                |
| `agent/trajectory_events.py`         | Agent-side producers of trajectory events (reaches the server-side ledger through `runtime.hooks`)                                                                                   | `agent/trajectory_events.py`                         |
| `server/service/stream/trajectory.py` | The per-turn trajectory ledger: one row per tool call (start/end merged), plus turn/compact/error events                                                                             | `server/service/stream/trajectory.py`                 |
| `config/`                            | Centralized configuration (paths, features TypedDicts, schema, settings)                                                                                                             | `config/__init__.py`                                 |
| `config/features/`                   | Per-object feature config (96 TypedDicts)                                                                                                                                            | `config/features/__init__.py`                        |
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
| `skills/`                            | SKILL.md skill system (builtin/auto/plugins + pip site-packages)                                                                                                                     | `skills/loader.py::scan_skills()`                    |
| `wiki/`                              | Four-language subsystem docs (published to the GitHub Wiki)                                                                                                                                                         | `wiki/long-running-tasks/README.md`                  |
| `wiki/multi-agent-board/`            | Four-language docs for the persistent board queue, Dispatcher, and cross-card sharing/attachments                                                                                                                  | `wiki/multi-agent-board/README.md`                   |
| `wiki/context-governance/`           | Context governance docs (persistence, eviction, slices, overflow clip, summary filtering)                                                                                            | `wiki/context-governance/README.md`                  |
| `scripts/`                           | Dev tooling (git hooks, maintenance scripts)                                                                                                                                         | `scripts/hooks/`                                     |

## Architecture

```
User message → Robyn WS → agent.core.built_agent() graph
  ├─ middleware chain (before_agent → before_model → LLM → tools → after_model → after_agent)
  ├─ tools: build_main_tools() → taskflow(3 grouped over 19 actions) + todolist(2) + memory + subagent(8)
  │         + file_tools + web (search/fetch actions) + terminal + python_repl + question + ...
  ├─ graph wrappers: apply_graph_wrappers(inner)
  │    → ContextLimitGuard(RepetitionGuard(graph))
  ├─ lanes: runtime/lane/lane_slot() gates every dispatch point —
  │    MAIN(turn) / SUBAGENT(child) / BACKGROUND_REVIEW(memory) / NESTED(sessions.send)
  │    (the SUBAGENT lane ALSO sits behind the load gate, below)
  └─ subagents: spawn_subagent_direct() → accepted as PENDING when the
       SUBAGENT lane is full → RUNNING inside the lane slot (`started_at`
       stamped there) → detached child agents → announce pipeline → drain
```

The full `## Architecture` section is kept verbatim but split by topic: the
overview and middleware chain annotations are in
[AGENTS/middleware.md](AGENTS/middleware.md#architecture), the spawn/subagent
half in [AGENTS/subagent.md](AGENTS/subagent.md), and the completion gates in
[AGENTS/taskflow.md](AGENTS/taskflow.md).

## Subsystem Docs

The subsystem documentation lives in `AGENTS/`; read the row you need. Every
`##` section was moved verbatim (titles unchanged), so searching for a
heading still finds its file.

| Doc | Sections it holds (moved verbatim, `##` titles unchanged) |
| --- | --- |
| [AGENTS/middleware.md](AGENTS/middleware.md) | **Agent overview + the agent core.** `## Architecture`'s head (overview diagram, middleware chain and its per-middleware annotations, thinking control) — it also serves as the architecture overview; ## Middleware Spec Table (`agent/middlewares/specs.py`); ## LLM Retry, Backoff & Retry Events (ZCode parity); ## Tool Parallel Safety (`agent/safe_tool_node.py`); ## Plan-Then-Execute Plan Mode (`agent/tools/plan_mode/`) |
| [AGENTS/tools.md](AGENTS/tools.md) | ## MCP Servers (`agent/tools/mcp_plugin.py`); ## WASM Plugins (`agent/tools/wasm_plugin/`); ## Background Commands: Command-Level Cancel (`agent/tools/terminal/bg_registry.py`); ## Web Search Backends (`agent/tools/web/web_search.py`); ## GraphRAG Query Paths (`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py`); ## Media Pipeline: Compression, Native Reads, History Budget, Artifacts & Image Generation; ## Multimodal Capability Catalog (`config/model_capabilities.py`); ## URL Fetching (`agent/tools/web/web_fetch.py`); ## Agent-Controllable Browser (`config/features/infra_side/browser_agent.py`); ## Code Graph; ## Code Intel Graph & Wiki Export; ## LLM Wiki Graph Layer; ## Skill Index & Per-Role Visibility (`skills/loader.py`) |
| [AGENTS/subagent.md](AGENTS/subagent.md) | The subagent half of `## Architecture` (verbatim): lanes + subagent lifecycle headline, `SpawnRequest`/facade spawn shape, wall-clock/depth budgets and result caps, checkpoint retention, the restart state transition, `runtime/effects/`, role containment, `ExecutionAdvisorGate` |
| [AGENTS/taskflow.md](AGENTS/taskflow.md) | The completion-gate tail of `## Architecture` (verbatim): Tier 1 schema gate, CompletionJudge (unified gate + goal loop), evidence ledger, `finish` gates: dag_completeness, unresolved_steps, evidence_reconciliation, evidence_reconciliation Phase 2, TaskFlow state-machine guards, child handoff, `SubagentCompletionDrainMiddleware`; ## TaskFlow Progress (`agent/tools/taskflow/progress_push.py`) |
| [AGENTS/replay.md](AGENTS/replay.md) | ## PTC Replay (`agent/tools/ptc/`); ## LDW Replay (`vendor/ldw/` / `agent/tools/ldw/`) |
| [AGENTS/context_governance.md](AGENTS/context_governance.md) | ## Compression Thresholds, Microcompact & Output Caps (ZCode/PI parity); ## Provider Prompt Caching (`models/LLMs/anthropic_cache.py`); ## Session Token Budget (`agent/middlewares/token_budget/`) |
| [AGENTS/frontend.md](AGENTS/frontend.md) | ## First-Run Onboarding (`OnboardingDialog.vue` / `use-app-flags.ts`); ## Desktop Window Frame (`TitleBar.vue` / `common/titlebar.ts`); ## Composer Input Triggers (`inputBox.vue` / `use-input-trigger.ts`); ## Keyboard Shortcuts (`use-shortcuts.ts` / `client/app/plugins/shortcuts.ts` / `ShortcutSettingsSection.vue`); ## In-Conversation Search (`use-conversation-find.ts` / `ConversationFindBar.vue`); ## Floating Conversation Column (`index.vue` / `common/floating-window.ts` / `stores/chat-float.ts`); ## Voice Input (`use-voice-input.ts` / `server/service/audio_transcribe_service.py`); ## System Notice — in-chat transient cards (`runtime/session/system_notice.py`); ## Command Palette (`client/app/components/CommandPalette.vue`); ## Shell Layout: Three Columns (`client/app/pages/home/index.vue`) |
| [AGENTS/fleet.md](AGENTS/fleet.md) | ## Fleet (`fleet/`) — process and container backends; ## Packaged Desktop App (Tauri) (`client/src-tauri/`) |
| [AGENTS/infra.md](AGENTS/infra.md) | ## Extraction Settings (`预设角色 → 高级`, `runtime/session/extraction.py`); ## Live-Stream Safety Filter (`agent/middlewares/safety_filter/`); ## Local Model Daemons (`models/daemon/base.py`); ## Project Directory Binding (`runtime/session/project_dir.py`); ## Command Interception (`agent/security/command_interception/`); ## Configuration Files (`.env` / `.models` / `.network`); ## Per-Session Agent Config (`server/service/config/agent.py`); ## User Login (`server/service/auth_service.py`); ## Cron Jobs & Skill Binding (`skills/builtin/core/cron/`); ## Concurrency Lanes (`runtime/lane/`); ## Key Configuration; ## Import Rules; ## Test Structure; ## Conventions; ## Known Pitfalls |
| [AGENTS/session.md](AGENTS/session.md) | ## Queued User Input (`server/service/stream/input_queue.py`); ## Interrupted-Answer Continuation & Message Edit (`server/service/interrupt/resumable.py`); ## Chat Selection Quote & Side Session (`ChatBox.vue` / `SideChatPanel.vue`); ## Log Tracing & the Trajectory Ledger (`server/service/stream/trajectory.py`); ## Stream Broadcast & Reconnect Resume (`runtime/session/ws_push.py`) |
