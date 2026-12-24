# ⏳ Long-Running Tasks: TaskFlow, Budgets, Deadlines, Memory & Continuity

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> How the agent runs work that outlives a single turn: a durable SQLite DAG engine (`taskflow` / `taskflow` / `taskflow_inspect`, 3 grouped tools over 19 actions) tracks dependent steps across conversation turns, dispatches each step to a detached child subagent, retries failed or dead steps per an opt-in policy, judges criteria-bearing step results with the TaskFlow decision LLM (`TASKFLOW_LLM_*`, auxiliary fallback unless configured) (`pass` / `retry` / `block`), aggregates token/cost spend against a budget, expires overdue or idle flows from a background sweeper, exposes a session-scoped flow board (every read filters the owning session in SQL; subagents never receive taskflow/todolist/knowledge tools), and carries context forward through a two-layer memory system, a summary↔TaskFlow bridge, one-line tool-output summaries, cross-session continuity, subagent-completion memory backflow, and automatic re-injection of active flows as per-turn `<system-reminder>` messages (the cached system prompt stays stable).

> **Storage (2026-11-13):** TaskFlow, todos, the subagent registry and the evidence ledger now share `src/data/registry.db` (`task_flows` / `todos` / `subagent_runs` / `evidence_events` tables). A boot-time migration copies the legacy per-store DBs into it and renames each to `*.bak`.

Source of truth: `agent/tools/taskflow/**`, `agent/tools/memory.py`, `agent/middlewares/summarization/core.py` (TaskFlow-context block), `agent/middlewares/subagent_completion_drain/core.py` (memory backflow), `agent/middlewares/task_intent/core.py`, `agent/middlewares/todo_continuation/core.py`, `context_engine/session_continuity.py`, `workspace/prompt_builder.py`, `pub/func/message/tool_output_prune.py`, `agent/tools/subagent/registry/sweeper.py`, `agent/wrapper/**`, `config/features/**`. Every constant, signature and line number below was verified against that code.

## Table of Contents

- [Overview](#-overview)
- [TaskFlow Engine](engine/README.md)
  - [TaskFlow DAG Engine](engine/README.md#-taskflow-dag-engine)
  - [Step Retry Policy](engine/README.md#-step-retry-policy)
  - [Token / Cost Budget](engine/README.md#-token--cost-budget)
  - [Task Deadline](engine/README.md#-task-deadline)
  - [Result Validation](engine/README.md#-result-validation)
  - [Progress Report](engine/README.md#-progress-report)
  - [Idle Detection](engine/README.md#-idle-detection)
  - [Session-Scoped Board & Isolation](engine/README.md#-session-scoped-board--isolation)
- [Memory & Continuity](memory/README.md)
  - [Layered Memory](memory/README.md#-layered-memory)
  - [Summary ↔ TaskFlow Coordination](memory/README.md#-summary--taskflow-coordination)
  - [Subagent Memory Backflow](memory/README.md#-subagent-memory-backflow)
  - [Tool Output Summarization](memory/README.md#-tool-output-summarization)
  - [Session Continuity](memory/README.md#-session-continuity)
  - [TaskFlow Auto-Resume](memory/README.md#-taskflow-auto-resume)
- [Judgement Gates](gates/README.md)
- [Evidence Ledger](gates/evidence-ledger/README.md)
- [Concurrency Lanes](lanes/README.md)
- [WorkMode Sub-Mechanisms](workmode/README.md)
- [Unreferenced-Flow Orphan GC](#-unreferenced-flow-orphan-gc)
- [Dispatch Serialization & Idempotent Planning](#-dispatch-serialization--idempotent-planning)
- [Configuration Registry](#-configuration-registry)
- [Architecture Diagram](#-architecture-diagram)
- [API Reference](#-api-reference)
- [Testing](#-testing)
- [Known Limitations](#-known-limitations)

## 🎯 Overview

The long-running-task stack lets the main agent decompose a multi-turn job into a **durable flow** whose steps may depend on each other, dispatch each ready step to a child subagent, and survive process restarts. Six subsystems cooperate:

| # | Subsystem | Entry point | Durable where |
| :- | :--- | :--- | :--- |
| 1 | **TaskFlow DAG engine** | `agent/tools/taskflow/` | `src/data/registry.db` (SQLite, WAL) |
| 2 | **Token / cost budget** | `taskflow(action="budget")`, `taskflow(action="resume")` | `task_flows.total_tokens` / `total_cost` / `token_budget` |
| 3 | **Deadline** | `taskflow(action="create", deadline_hours=…)` + sweeper | `task_flows.deadline_ts` |
| 4 | **Idle detection** | sweeper `_scan_stale_waiting_taskflows` | `wait_json` stale markers |
| 5 | **Continuity / auto-resume** | `context_engine/session_continuity.py`, `workspace/prompt_builder.py` | `src/data/session_continuity/*.json` + prompt blocks |
| 6 | **Unreferenced-flow orphan GC** | sweeper `_unreferenced_flow_sweep` / `_liveness_sweep` | `task_flows.updated_at` / active `todos` |

The design contract throughout is **error-as-text**: tools never raise business errors at the model; they return human-readable strings beginning with `Error:`. Every background hook is **fail-open** — an unavailable registry or crashed sweeper degrades to "no long-running-task context", never to a broken turn.

## ♻️ Unreferenced-Flow Orphan GC

A TaskFlow is kept alive by an **active todo root**. `taskflow(action="create")` and `taskflow(action="plan")` bind a flow-level `pending` todo at birth (one row, no `step_id`); the todo may only be completed after the flow is terminal, and `todo` must carry it forward. Prefer the local `patch`/`add`/`remove` actions, which preserve `todo_id` and `flow_id`; a full `replace` reissues ids and can orphan the root. The sweeper then runs two complementary passes at boot and every tick:

| Pass | Condition | Action |
| :--- | :--- | :--- |
| Unreferenced-flow mark | todo status `pending`/`in_progress` with a `flow_id` | the flow is marked reachable |
| Unreferenced-flow sweep | non-terminal, non-superseded flow with no active root and `updated_at` older than `unreferenced_flow_grace_seconds` (300 s) | `failed` / `orphan_unreferenced` |
| Child liveness | session key is `agent:*:subagent:*` or `agent:*:swarm:*`, no live run, older than the same grace | `failed` / `session_dead` |
| Flow liveness | main session inactive for `stale_action_hours` (12 h), no live child | `failed` / `stale_swept` or `session_dead` |
| Zombie todo | active todo references a failed/cancelled flow | todo `cancelled` |
| Prune | more than `max_total_flows_per_session` (200) terminal/superseded rows | oldest deleted |

A live child vetoes collection; the grace window covers the create/bind race between the `todos` and `task_flows` tables; session-level liveness only acts on already-stale flows, so a boot with no sockets cannot mass-fail recent work. Every mutation stamps `updated_at`; terminal transitions record `terminal_reason`; a superseded predecessor becomes `cancelled` / `superseded`. `taskflow(action="finish")` has three independent budgets (nudge, consecutive failures, protocol violations) that auto-fail, record detached children, and KILL them unless `auto_kill_on_detach` is off — a failed flow can never collect their results, so leaving one alive only holds a lane. A `depends_on` cycle is refused at create/update time (depth-first, ids already validated) instead of pinning the flow until the inactivity sweep; `supersede` bumps `expected_revision`, so a writer holding the pre-supersede revision loses its CAS instead of resurrecting a cancelled flow; and the stale-WAITING marker writes its payload WITHOUT touching `updated_at`, because that column is the very inactivity clock the sweep reads. `todo` full replacement is one transaction, so the root query never sees the empty window between DELETE and INSERT.

A full replacement that drops a root no longer waits for the grace window: `update_todos` compensates the orphaned flow immediately (policy: `TODOLIST_INFRA["orphan_flow_on_drop"]`), a session-scoped sweep runs right after it, and a terminal flow notifies its root todo at once. Creating a flow whose goal resembles an active one is warned about unless `ack_dup` is set.

Source: `agent/tools/taskflow/registry/store_sqlite.py`, `agent/tools/subagent/registry/sweeper.py`, `agent/tools/todolist/service.py`, `agent/tools/taskflow/tools/taskflow_create.py`, `agent/tools/taskflow/tools/taskflow_finish.py`, `agent/tools/taskflow/tools/_shared.py`, `config/features/agent_side/taskflow_infra.py`; tests: `tests/agent/tools/taskflow/test_unreferenced_flow_gc.py`, `tests/agent/tools/taskflow/test_reference_integrity.py`.

## 🔒 Dispatch Serialization & Idempotent Planning

- `taskflow(action="plan")` auto-generates a **stable** id, `plan-<sha256(session_id + goal)[:10]>`; repeating the same goal in the same session returns the existing **non-terminal** flow as an idempotent success instead of creating a second one. A terminal flow still errors (pass another id, or create its successor). The session id is part of the seed because `flow_id` is a global primary key while ownership is per-session. After creating the flow it **auto-dispatches every initial ready step** (the no-dependency siblings) through the same batch path a manual dispatch uses; a failed spawn is fail-open (the step stays `ready`). The printed plan shows the post-dispatch statuses. `taskflow(action="replan")` and `taskflow(action="update_steps")` auto-dispatch their new ready steps the same way (`auto_dispatch=False` leaves them ready).
- `taskflow(action="resume")` auto-dispatch scans the **whole flow**, not only the downstream steps it just unlocked: `newly_ready ∪ all_ready` is dispatched in one bounded concurrent wave. That is what starts a sibling branch that was ready but never named; Already-dispatched steps are filtered and re-checked under the flow lock, so the wider scan cannot double-spawn.
- A step can opt out of automatic dispatch with `auto: false` (default `true`): plan/resume/replan/update_steps skip it even when its dependencies are complete, leaving it `READY` for a main-agent review checkpoint. `taskflow(action="wait_all")` and the completion-drain hint name such steps under `Manual dispatch checkpoint`; review upstream results (and adjust the task via `update_steps` if needed), then call `taskflow(action="dispatch", step_ids=[...])` explicitly. Explicit dispatch is the only path that starts an `auto: false` step.
- `taskflow(action="complete_step")` is the **main-executor path**: when the main agent does a READY step itself (for example on a host where every child command is refused), it records the result with `executor="main"`, validates the step's `response_schema` first, and unlocks dependents only on success. A dispatched step is refused (resume owns it) and the CompletionJudge verdict is not consumed here — a `failed` verdict would re-dispatch to a child. The flow-level finish gates still apply.
- The TaskFlow board reminder highlights only work that needs the model: a ready step carrying a persisted `last_spawn_error` is listed as `dispatch failed: s1(...) — retry via taskflow(action='dispatch', step_ids=['s1'])`; ordinary ready work is shown as a neutral `ready: N` count (no dispatch prompt — auto-dispatch starts it, and `auto: false` checkpoints are announced event-driven by `wait_all` / the completion drain). Blocked steps are counted and listed with their `block_reason` (plus `waiting on upstream: <dep>` when the DAG is the cause), and the `next:` hint carries the step's status. The cooldown shortens to `TASKFLOW_INFRA["taskflow_reminder_cooldown_when_ready"]` (1) only while a failed spawn or a DECISION-blocked step (a recorded `block_reason`; merely waiting on an upstream is normal mid-run state) is outstanding — otherwise the normal 5 turns, and `only_if_changed` still suppresses a byte-identical board.
- **Planner constraint propagation and guards:** `taskflow_plan` / `taskflow_replan` carry the full source task's explicit hard constraints (including the `---` harness wrapper tail; `read_current_user_task` keeps a bounded head + tail so constraints survive the 16k cap) into the planner/replan prompt and each child task's `## Hard constraints (authoritative)` block. After parsing, both paths call `reduce_transitive_deps()` to remove only redundant transitive `depends_on` entries (true diamonds preserved), so `step-3 depends_on=[step-1, step-2]` becomes `[step-2]` and stays on one chain; `validate_plan_against_constraints()` rejects forbidden commit/test-writing steps, overlapping `allowed_paths` on independent branches, and single-file over-splitting, retrying the planner once and failing without creating/updating the flow if violations remain. (`taskflow_plan`'s default `max_steps=8` and prompt rules are unchanged.)
- `taskflow(action="create")` treats a duplicate **non-terminal** `flow_id` as an idempotent success (returns revision + status); a terminal flow, or an id that belongs to another session, remains an error.
- Manual `taskflow(action="dispatch")` and the plan/resume/replan/update_steps auto-dispatch waves share `_dispatch.flow_dispatch_lock(flow_id)`: the whole read → validate → spawn → persist sequence is serialized per flow, and the wave re-checks that each step is still `ready` after acquiring the lock. The lock is **process-local** (one backend process, TaskFlow tools are main-only); a multi-process deployment would need a DB-backed lease.
- **Linear-chain session reuse** (always on; `chain_max_steps`=4, `chain_max_tokens`=5000000): on `taskflow(action="plan")` / `update_steps` / `replan`, serial DAG segments (split at in-degree > 1, out-degree > 1, or the step cap) get `chain_id` / `chain_position` (`head` / `intermediate` / `tail`). One child session per chain, persisted in `chain_session_keys`; later steps start a new run on that session via `continue_subagent_session` (new `run_id` / generation, same checkpoint). Branch children fork the parent checkpoint through `skip_inherited_marks` + `fork_from_session_key` (when the inherited messages reach `min(int(window * 0.60), window - 2 * max_output)` tokens, dispatch prepares one fork-only compressed snapshot in a process-local bounded LRU keyed by the predecessor session; sibling branches reuse it, the predecessor checkpoint/context is never rewritten, and failures fall back to the raw fork messages); join nodes spawn fresh; a step exceeding `chain_max_tokens` rolls over to a new session (`chain_retired_session_keys`). Auto-resume/result idempotency route by `(flow_id, step_id)` and `find_runs_by_child_session_key` returns generation-ordered history; the evidence recorder stamps `step_id`, and `verify_step_evidence` isolates a run's tool calls by run-id turn scope. Cleanup keeps a chain checkpoint until the chain is terminal (and fork children are dispatched), then prunes via `prune_session_checkpoints`; judge/schema retries continue the same session while timeout/crash replacements allocate a new one.
- **Mutating-repeat measurement (2026-10-22):** 204 tool calls across 225 checkpoint threads — 122 `ast_grep_search`, 34 `terminal`, 23 `execute_code`, 10 `explore`, 5 `ast_grep_rewrite`, 5 `question`, 3 `write_file`, 1 `python_repl`, 1 `sessions_spawn` — produced **zero** consecutive same-name + same-args successful mutating runs. A separate `ToolCallSignature` middleware was therefore not implemented; `ToolGuardrails` remains the loop detector, and a mutating-repeat counter is reconsidered only if telemetry shows real repeats.

Source: `agent/tools/taskflow/tools/_dispatch.py`, `agent/tools/taskflow/tools/taskflow_plan.py`, `agent/tools/taskflow/tools/taskflow_create.py`, `agent/tools/taskflow/tools/taskflow_dispatch.py`, `agent/tools/taskflow/tools/taskflow_resume.py`, `workspace/prompt_builder.py`, `agent/middlewares/reminder_catalog/`; tests: `tests/agent/tools/taskflow/test_no_double_dispatch.py`, `tests/agent/tools/taskflow/test_plan_replan_loop.py`, `tests/agent/tools/taskflow/test_concurrent_dispatch.py`, `tests/agent/tools/taskflow/test_taskflow_plan_auto_dispatch.py`, `tests/agent/tools/taskflow/test_taskflow_resume_all_ready.py`, `tests/agent/middlewares/test_taskflow_reminder_ready.py`.

## 🧩 Per-Role Models & Heterogeneous Judges

- `SUBAGENT_LLM_*` is the single model family shared by both functional modes (`executor` / `explore`). A configured family (provider or api_base, or `MODEL_LOCAL=true`, which reuses the MAIN model's local GGUF) serves every child; an EMPTY family keeps the role definition's tier (`model_tier: auxiliary`). Legacy per-role keys (`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`) are migration fallbacks only.
- The child-LLM precedence is: the session's model profile → a named model override → a CONFIGURED `SUBAGENT_LLM_*` family → the role's model tier → the depth role. The output-cap resolver and the persisted structured-output degradation key mirror that order, and the spawn log plus one `subagent_model` trajectory event name the resolved model and its source (`role_profile` / `model_override` / `role_family` / `tier_*` / `depth_*`).
- `GET /sherry-config/model-roles` answers every judge/role's `{family, configured, local, source, effective_provider, effective_model, max_output_tokens}`. The Model Config tab renders the single subagent model family as an ordinary model-profile card (Test button included) and shows the "keeps the role default tier" badge plus that effective-model line.
- Heterogeneous judges: the CompletionJudge runs on `AUXILIARY_LLM_*` (there is no CJ_LLM family), the opt-in 1–10 self-evaluation on `TASKFLOW_LLM_*` (auxiliary fallback), and the executor on `SUBAGENT_LLM_*` or its tier. Pointing a judge at a different family from the executor reduces correlated blind spots (the same model failing the same way on the same input); nothing is forced, and an empty configuration keeps every inheritance as before.

## ⚙️ Configuration Registry

All tunables live under `config/features/`, which is a **per-object `TypedDict` package** — not a single monolithic module. It is split into three parts:

| Part | Contents |
| :--- | :--- |
| `config/features/agent_side/` | **62** agent-side config modules (middlewares, tools, LLM client, memory, TaskFlow, tool parallel safety) |
| `config/features/infra_side/` | **33** infra-side config modules (server, login, queues, skills, context engine, runtime, web search, model pricing, local model downloads, local model daemons, log retention, WS rate limits) |
| `config/features/_env.py` | The single shared env helper |

Each module defines `class XxxConfig(TypedDict)` plus a module-level constant `XXX: XxxConfig = {…}`. Env-aware modules define a builder `def _build_xxx(env: Mapping[str, str] | None = None) -> XxxConfig` that reads `env or os.environ` and materialises the constant at import time. The env helper is `_env_int(name, default, env)` (`config/features/_env.py:9`), which accepts `1/true/yes/on` and `0/false/no/off/""` and never raises.

The registry currently holds **95 feature objects** — 62 agent-side + 33 infra-side — re-exported through each package `__init__.py` and aggregated by `config/features/__init__.py`, so a consumer imports either one half or the whole registry from a single place. Consuming code imports the constant and indexes it directly (for example `ITERATION_BUDGET["default_max_iterations"]`); there is no `get_feature`/`load_feature` accessor. `config/__init__.py:38-39` derives `API_HOST`/`API_PORT` from `GATEWAY`.

The constants most relevant to this document:

| Config object | Field | Value |
| :--- | :--- | :--- |
| `TASKFLOW_INFRA` (`agent_side/taskflow_infra.py`) | `busy_timeout_ms` | 5000 |
| | `init_wait_timeout_s` | 10.0 |
| | `persist_max_attempts` | 3 |
| | `wait_all_min_poll_interval_seconds` | 0.05 |
| | `wait_all_default_timeout_seconds` | 300.0 (deprecated fallback; wait_all default 0 = DAG critical path) |
| | `wait_all_default_poll_interval_seconds` | 0.5 |
| | `waiting_timeout_hours` | 24 |
| | `max_steps_per_flow` | 20 |
| | `max_flows_per_session` | 20 |
| `MODEL_PRICING` (`infra_side/model_pricing.py`) | `model_pricing_per_m_tokens` | `glm-5` / `deepseek-chat` / `kimi-latest` / `_default` |
| | `budget_warn_threshold` | 0.80 |
| `SUMMARIZATION` (`agent_side/summarization.py`) | `prune_protect_tokens` | 40000 |
| | `prune_min_reduction_tokens` | 5000 |
| | `protected_tools` | `{"memory", "skill_view", "skill_list"}` |
| `MES_MEMORY` (`infra_side/mes_memory.py`) | `busy_timeout_s` / `connect_attempts` | 10.0 / 5 |

## 🏗️ Architecture Diagram

```
                    ┌────────────────────────────────────────────────────────┐
                    │              agent/wrapper/ registry                   │
                    │  apply_graph_wrappers() → innermost-first chain:       │
                    │  RepetitionGuardWrapper → ContextLimitGuardWrapper     │
                    └───────────────────────────┬────────────────────────────┘
                                                │ wraps the compiled graph
                          ┌─────────────────────▼────────────────────────┐
                          │                MAIN AGENT                     │
                          │  create_agent + middleware chain             │
                          └───────────────┬──────────────────────────────┘
                                          │
        ┌─────────────────────────────────┼─────────────────────────────────────────┐
        ▼                                 ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ taskflow_* tools  │          │  memory tool         │                 │ prompt_builder         │
│ (14, main_only)   │          │  add/replace/remove  │                 │ build_system_prompt    │
└────────┬──────────┘          └──────────┬───────────┘                 └───────────┬────────────┘
         │                                │                                         │
         ▼                                ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ TaskFlow store    │          │ MemoryStore (L1)     │                 │ ─ MEMORY/USER snapshot │
│ task_flows (WAL)  │          │  agent/tools/        │                 │ ─ Pending TaskFlows    │
│ state_json DAG    │          │  memory.py           │                 │ ─ Last Session         │
│ + retry/validation│          │                      │                 │                        │
└────────┬──────────┘          └──────────────────────┘                 └────────────────────────┘
         │ dispatch_child()                                                       ▲
         ▼                                                                        │ continuity json
┌───────────────────┐     announce/settle     ┌────────────────────────┐           │
│ child subagent    │ ──────────────────────▶ │ taskflow(action="resume")        │           │
│ sessions          │                         │ (+ token_usage budget) │           │
└───────────────────┘                         └───────────┬────────────┘           │
         │                                                │                        │
         │ drain                                          │                        │
         ▼                                                │                        │
┌──────────────────────────────┐                          │                        │
│ SubagentCompletionDrain      │                          │                        │
│ _backflow_shared_memory      │                          │                        │
└──────────────────────────────┘                          │                        │
         ┌────────────────────────────────────────────────┘                        │
         ▼                                                                         │
┌──────────────────────────────┐    every sweep    ┌───────────────────────────┐   │
│ SUBAGENT SWEEPER             │◀─────────────────▶│ Summarization middleware  │   │
│ _expire_overdue_taskflows    │                   │ prune → summary           │   │
│ _scan_stale_waiting_taskflows│                   │ (+TaskFlow)               │   │
└──────────────────────────────┘                   │                           │   │
                                                   └───────────┬───────────────┘   │
                                                               │ clear_session      │
                                                               ▼                    │
                                                   ┌───────────────────────────┐    │
                                                   │ session_continuity JSON   │────┘
                                                   └───────────────────────────┘
```

The compiled graph is wrapped by the **`agent/wrapper/`** package, which owns the guards. `agent.wrapper.registry` exposes a process-global, ordered, pluggable chain (`register_graph_wrapper`, `unregister_graph_wrapper`, `apply_graph_wrappers`, `reset_graph_wrappers`) with `GraphWrapperFactory` entries applied **innermost-first**; the default entries are `RepetitionGuardWrapper(phantom_stream_guard=True)` then `ContextLimitGuardWrapper(context_window=main_llm_max_tokens)`. The stream repetition guard lives in `agent/wrapper/repetition_guard.py` and the context-window guard in `agent/wrapper/context_limit.py`. The **memory backflow** is performed by `SubagentCompletionDrainMiddleware` in `agent/middlewares/subagent_completion_drain/core.py`.

## 📚 API Reference

### TaskFlow tools

| Tool | Signature | Returns |
| :--- | :--- | :--- |
| `taskflow(action="create")` | `(flow_id, description="", initial_state=None, session_id, deadline_hours=None)` | created id/status/revision (+ deadline) |
| `taskflow(action="run_task")` | `(flow_id, task, label=None, expected_revision=None, depends_on=None, validation_criteria=None, retry_policy=None, session_id)` | dispatched step, or `blocked` with pending deps |
| `taskflow(action="dispatch")` | `(flow_id, step_ids, expected_revision=None, session_id)` | dispatched step ids + revision |
| `taskflow(action="wait_all")` | `(flow_id, poll_interval_seconds=0.5, session_id)` | whole-flow wait report (auto critical-path timeout; follows auto-dispatched waves and retry replacements; complete, stopped, or partial on timeout)
| `taskflow(action="resume")` | `(flow_id, child_session_key="", result="", expected_revision=None, token_usage=None, validation_criteria=None, auto_dispatch=True, session_id)` | resumed status, unlocked ids, every ready step auto-dispatched (downstream + siblings), step-status counts, criteria echo, judge verdict, retry note |
| `taskflow(action="complete_step")` | `(flow_id, step_id, result, step_outcome="success", structured_result=None, expected_revision=None, session_id)` | new step status, unlocked ids, status counts; `response_schema` validated first; `executor=main` recorded |
| `taskflow(action="set_waiting")` | `(flow_id, wait_reason="", expected_revision=None, session_id)` | waiting status + revision |
| `taskflow_inspect(action="summary")` | `(flow_id, session_id)` | full flow state incl. wait/deadline status |
| `taskflow_inspect(action="progress")` | `(flow_id, session_id)` | completion %, breakdown, in-flight steps, next steps, est. remaining |
| `taskflow(action="budget")` | `(flow_id, action="query", token_budget=None, expected_revision=None, session_id)` | budget report, or set confirmation |
| `taskflow_inspect(action="list")` | `(status_filter="active", session_id)` | this session's board (`active` / `all` / status name) |
| `taskflow(action="finish")` | `(flow_id, summary="", expected_revision=None, session_id)` | terminal `done` (dag_completeness / unresolved_steps / evidence_reconciliation — Phase 1 ledger READ hard-rejects unreadable as `evidence_unavailable`; replay + Phase 2 fork fail-open) |
| `taskflow(action="replan")` | `(flow_id, reason="", blocked_step_id=None, keep_done=True, auto_dispatch=True, session_id)` | remaining steps regenerated from the goal + done results + failure reason (done/in-flight kept, downstream of a changed step re-blocked, new ready steps auto-dispatched unless `auto_dispatch=false` or the step has `auto: false`, ≤ 3 replans) |
| `taskflow(action="update_steps")` | `(flow_id, steps, expected_revision=None, auto_dispatch=True, session_id)` | full step-list replacement; ready steps whose deps are done auto-dispatch unless `auto_dispatch=false` or the step has `auto: false` |
| `taskflow(action="plan")` | `(goal, flow_id="", context=None, max_steps=8, session_id)` | a new flow decomposed into dependency-ordered steps; initial ready siblings are auto-dispatched (except steps with `auto: false`) |
| `taskflow(action="fail")` | `(flow_id, reason="", expected_revision=None, session_id)` | terminal `failed` |
| `taskflow(action="cancel")` | `(flow_id, reason="", expected_revision=None, session_id, rollback_files=True)` | terminal `cancelled`; every unfinished step becomes `cancelled` (done stays done). By default the flow's file changes are rolled back to its start checkpoint (evidence-precise when available, else the whole shadow window); `rollback_files=false` keeps files. A live dispatched child is NOT killed, so prefer `rollback_files=false` (or kill/wait first) when children still run |

### Memory tool actions

| Action | Signature | Returns |
| :--- | :--- | :--- |
| `add` / `replace` / `remove` | `memory(action, target="memory"\|"user", content, old_text)` | JSON success/error |

### Key functions & constants

| Symbol | Location | Role |
| :--- | :--- | :--- |
| `TaskFlowStatus` / `StepStatus` | `agent/tools/taskflow/config.py:11,21` | Lifecycle / DAG enums |
| `update_flow` | `agent/tools/taskflow/registry/store_sqlite.py` | Optimistic-locked session-scoped mutation |
| `get_active_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | Session-scoped active-flow read (SQL `session_id` filter) |
| `get_overdue_flows` / `get_waiting_flows` | `store_sqlite.py` | Sweeper queries (deliberately cross-session) |
| `deps_satisfied` / `unlock_dependents` | `agent/tools/taskflow/tools/_shared.py:115,153` | DAG transitions |
| `update_flow_with_conflict_retry` | `_shared.py:191` | Never-lose-a-spawned-child persist |
| `_expire_overdue_taskflows` | `agent/tools/subagent/registry/sweeper.py:123` | Deadline enforcement |
| `_scan_stale_waiting_taskflows` | `sweeper.py:154` | Idle detection marker |
| `_get_taskflow_context_sync` | `agent/middlewares/summarization/core.py:122` | summary coordination |
| `_build_taskflow_block` | `workspace/prompt_builder.py:145` | Auto-resume prompt block |
| `prune_tool_outputs` | `pub/func/message/tool_output_prune.py:104` | One-line tool summaries |
| `auto_save_on_session_end` | `context_engine/session_continuity.py:117` | Continuity save hook |
| `append_entries` | `agent/tools/memory.py` | Batch `memory` / `user` target append (usage-aware facts eviction on overflow) |
| `get_all_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | Session board read (SQL `session_id` filter) |
| `classify_failure` / `should_retry_failure` | `agent/tools/taskflow/tools/_retry.py:56,103` | failure classification |
| `plan_settled_retries` / `persist_retry_actions` | `agent/tools/taskflow/tools/_retry.py:218,273` | wait_all retry planning/persist |
| `_backflow_shared_memory` | `agent/middlewares/subagent_completion_drain/core.py:93` | memory backflow reconcile |
| `judge_completion` | `agent/tools/subagent/spawn/completion_judge.py` | unified subagent completion gate (deterministic fact-check + auxiliary LLM `done` / `continue`) |
| `collect_evidence_summary` | `agent/tools/taskflow/evidence_collector.py:22` | judge-prompt evidence summary |
| `apply_graph_wrappers` | `agent/wrapper/registry.py:69` | Pluggable graph-wrapper chain |

### Step skill bindings (`skills`)

A step may declare `skills: ["browser", "code-wiki"]`. At dispatch the system prepends each named skill's SKILL.md — wrapped in the same `[IMPORTANT: The user has invoked the "X" skill…]` header cron jobs use — to the step's task text, so the CHILD receives the skill's instructions directly and the orchestrator never spends its own context `skill_view`-ing a skill just to relay it (nor paraphrases it through a second LLM hop). The order is skills → step task → `## Upstream Results` → input parameters → judge feedback. A binding that no longer loads (the skill was deleted or renamed) is logged and skipped: the step still dispatches (fail-open). The prepend lives inside the shared task-text builder, so every dispatch path (dispatch / run_task / resume / auto-dispatch / retry) carries it. `taskflow(action="plan")`'s planner may emit the field, and `taskflow(action="update_steps")` can add or change it on an existing step. Loading a bound skill bumps its usage telemetry (the curator sees the skill as active), and the assembled prompt gets the same warning-only injection scan as cron.

### Synthesize aggregation (`aggregate_deps`)

`taskflow(action="run_task", aggregate_deps=true)` marks a synthesis step whose dependency
results are appended to the dispatched task as a `## Upstream Results` block.
`build_task_with_dep_results(step, steps, results)` matches each dependency's
`child_session_key` against the flow's `{child_session_key, result, result_hash}`
records (in `depends_on` order) and falls back to a `no result recorded`
placeholder when a result is missing. The aggregation is re-derived at every
re-dispatch from the stable results, so the stored step task is never rewritten;
omitting the flag keeps the legacy dispatch text unchanged; a **join step**
(`depends_on` length >= 2) gets this upstream handoff automatically when
`TASKFLOW_INFRA["join_handoff_enabled"]` is on (default true) unless it
explicitly sets `"aggregate_deps": false`. The injected block is
BOUNDED: each dependency gets at most `aggregate_result_per_dep_max_chars`
(4000) and the whole block at most `aggregate_result_total_max_chars` (16000),
allocated by water-filling in `depends_on` order. Over-budget text is head+tail
clipped with a visible marker that says how much was dropped (the receiver is a
subagent, which cannot read the flow's results itself); a result that fits is
byte-identical to the legacy text.

## 🧪 Testing

The TaskFlow suite lives under `tests/agent/tools/taskflow/` (forty-eight `unit` test files plus a shared `conftest.py`):

| Test file | Covers |
| :--- | :--- |
| `test_store_sqlite.py` | CRUD, revision bumping, optimistic-concurrency conflict, WAL, sync accessors, active/waiting/terminal filters, session isolation (`session_id` scoping, cross-session update refusal), current-schema columns, session purge |
| `test_step_graph.py` | `deps_satisfied`, `mark_step_done`, `unlock_dependents`, legacy status derivation, self-dependency guard |
| `test_summary_dag.py` | `taskflow_inspect(action="summary")` DAG rendering |
| `test_resume_dag.py` | Resume marks done, unlocks dependents, partial completion, idempotent no-op |
| `test_taskflow_resume_all_ready.py` | Resume scans the whole flow: unlocked downstream + ready siblings, opt-out, no double spawn, partial failure |
| `test_taskflow_plan_auto_dispatch.py` | Plan auto-dispatches the initial ready set, keeps dependents blocked, per-step auto=false checkpoint, fail-open, finish dag_completeness fallback |
| `tests/agent/middlewares/test_taskflow_reminder_ready.py` | Failed-spawn/blocked attention and cooldown, callable cooldown, readiness filtering |
| `test_taskflow_tools.py` | Full create→run→resume→finish across restart, conflict, terminal transitions |
| `test_taskflow_dispatch.py` | Batch dispatch, all-or-nothing validation, mid-batch failure persistence |
| `test_dag_e2e.py` | Full parallel DAG flow across a process restart |
| `test_conflict_persistence.py` | Spawned-children persistence after conflict, retry exhaustion |
| `test_taskflow_wait_all.py` | Whole-flow wait across auto-dispatched waves, timeout partial report, unrelated live child |
| `test_run_task_dag.py` | Blocked registration, satisfied dispatch, unknown-dependency error |
| `test_taskflow_progress.py` | Completion/breakdown/next-steps/est-remaining/waiting |
| `test_token_budget.py` | Token aggregation, cost math, budget query/set/warning/exceeded |
| `test_deadline.py` | `deadline_hours`, summary rendering, sweeper expiry |
| `test_idle_detection.py` | Active/stale wait status, sweeper marker, live-child skip |
| `test_retry_policy.py` | policy validation, failure classification, re-dispatch, exhaustion |
| `test_validation.py` | criteria storage, judge verdicts (`done`/`failed`), override, fail-open |
| `test_completion_judge.py` | CompletionJudge response parsing, hard-contradiction FAILED, fail-open to `done`, prompt assembly |
| `test_resume_with_judge.py` | `taskflow(action="resume")` + judge: done/failed, retry-feedback injection, budget exhaustion, on_judge_error |
| `test_evidence_collector.py` | evidence summary rendering for judge prompts; staleness derived from later `stale` rows |
| `test_finish_gate.py` | finish gates dag_completeness / unresolved_steps / evidence_reconciliation: DAG completeness, blocked steps, failing/stale evidence |
| `test_chain_smoke.py` | integrated judge → retry-feedback → goal-loop → finish-gate smoke against a stub auxiliary LLM |
| `test_taskflow_list.py` | session board rendering, status filters, last-activity timestamp |
| `test_index_audit.py` | SQLite index upgrade path and query-plan audit |
| `test_update_steps.py` | full steps replacement: add/remove/rewrite/reorder and the dispatched/done safety rules |

Cross-cutting suites: `tests/agent/middlewares/test_lt5_memory_backflow.py` (memory reconcile on completion drain), `tests/agent/middlewares/test_subagent_completion_drain_reminder.py` (completion-carrier verification gate), `tests/agent/middlewares/test_completion_drain_gate.py` (unconditional programmatic gate), `tests/agent/tools/subagent/test_completion_judge.py` + `test_goal_loop.py` (completion judge and the bounded goal loop), `tests/agent/tools/test_evidence_auto_record.py` + `test_evidence_stale.py` + `tests/agent/tools/pub_base/test_evidence_ledger.py` (evidence recording, stale events, ledger views), `tests/context_engine/test_session_continuity.py` (continuity save/prompt), `tests/agent/middlewares/test_plan_continuation.py` (turn-end continuation), `tests/pub/func/message/test_tool_output_prune.py` (one-line summaries), and `tests/workspace/test_prompt_builder_taskflow.py` (pending-flow prompt injection), `tests/server/test_session_project.py` (project-directory binding: park/promote, boot priming) and `tests/server/test_project_files.py` + `tests/agent/tools/test_session_project_root.py` (the file browser's `resolve_within` gate re-run on the tools' boundary).

Run just this area with the standard uv/pytest tooling:

```bash
uv run pytest tests/agent/tools/taskflow -q
uv run pytest tests/context_engine/test_session_continuity.py -q
uv run pytest tests/pub/func/message/test_tool_output_prune.py -q
```

For the full process-isolated suite use `uv run python tests/run_tests_split.py` (Group A runs the `unit` files, Group B runs the `module`/`integration` files).

## ⚠️ Known Limitations

- **`taskflow_inspect(action="list")` is session-scoped.** Every read filters the owning `session_id` in SQL, so a session can no longer enumerate another session's flows; there is no global board. Pre-isolation rows (`session_id = ''`) are invisible to session reads but still resolved by the sweeper's cross-session deadline/idle scans.
- **`done` is not success by itself.** A step's `done` means "a result was injected and the step's configured gates passed"; with no expectation configured (`response_schema`, `judge_criteria`/`validation_criteria`, `retry_policy`) it degrades to "a result was injected", so a child that reported an error can still land `done` and unlock successors. Declare an expectation — or report `step_outcome="failure"` — and the closure catches it: `failed` / `skipped` / `cancelled` are real step statuses now, a failure never unlocks its dependents, and `taskflow(action="finish")` refuses to complete over an unresolved step.
- **`taskflow(action="wait_all")` is whole-flow scoped by design.** It waits until the given flow has no dispatched steps left (following auto-dispatched waves and retry replacements), becomes terminal, or times out; it still polls only that flow's child sessions, and unknown/already-cleaned runs count as settled. There is no global "wait for every active flow" primitive.
- **Idle detection is advisory.** The sweeper stamps `stale_detected_at` / `stale_child_session_key` into `wait_json` but never auto-fails a stale `waiting` flow; a human or the model must act on the marker.
- **Continuity is channel-bound.** `build_continuity_prompt` requires both a channel id and a chat id, so sessions without a channel binding receive no continuity block. Storage is per-key JSON on disk, not a database.
- **Three duplicate active-flow scans.** `prompt_builder._build_taskflow_block`, `summarization._get_taskflow_context_sync`, and `session_continuity._get_active_taskflow_ids_sync` implement the same query independently; they must be kept in sync.
- **Registry size is 95.** The config registry holds 95 feature objects (62 agent-side + 33 infra-side); the infra-side contract test covers 21 of them (GATEWAY plus 20 data-driven cases) and omits `DESKTOP_AGENT`, `MODEL_PRICING`, `HTTP_CLIENT`, `FILE_BROWSER`, `TRAJECTORY`, `SESSION_DIRS`, `WEB_SEARCH_CONFIG`, `MODEL_DOWNLOADS`, `LOCAL_DAEMONS`, `LOGS`, `WS_RATE_LIMIT` and `WASM_PLUGINS` (their defaults are covered by dedicated tests or the feature's own suite).
- **Package re-export gap.** `agent/tools/taskflow/__init__.py` re-exports only eleven names; `taskflow(action="dispatch")` and `taskflow(action="wait_all")` are reachable through `build_taskflow_tools()` but omitted from the package `__all__`.
- **The TaskFlow block is LLM-prompt only.** The deterministic fallback summary used on LLM failure does not include `## Current TaskFlow State`.
- **Token accounting is caller-supplied.** Cost is computed only when `taskflow(action="resume")` receives a `token_usage` dict; steps whose results are injected without it contribute zero tokens and zero cost.
- **Result validation is judge-enforced when criteria exist.** A criteria-bearing step is reviewed by the TaskFlow decision LLM's step judge (`TASKFLOW_LLM_*`; auxiliary fallback unless configured) on resume: `retry` re-dispatches it within the step's own retry budget, and `block` (or an exhausted budget) marks it `blocked`. The judge is fail-open, so a model error or an unparseable response degrades to `pass` — there is still no hard guarantee that a result met its criteria, only a best-effort verdict before the step is accepted.
- **Retry classification is text-based.** `classify_failure` is a substring heuristic over the result text: a failure phrased outside the pattern table (or a genuine failure hidden by a negated phrase) will not trigger a retry, while an empty `retry_on` retries every classified failure. `taskflow(action="wait_all")` cannot classify a dead child with no result text, so it always consumes retry budget while one remains.
- **`taskflow_inspect(action="list")` is session-scoped.** There is no global cross-session board: every read filters the owning `session_id` in SQL, so a session cannot enumerate another session's flows. Pre-isolation rows (`session_id = ''`) are invisible to session reads but still resolved by the sweeper's cross-session deadline/idle scans.
- **Legacy knowledge store (the model-facing `knowledge` tool is retired).** The storage layer is still keyed by plan identity, not by plan name. Access is gated by ownership (`ownership.is_plan_associated()`: the session's `plan_ref`, a todo `plan_ref`, or a boulder work whose `session_ids` include the session), and the storage directory derives from the canonical plan path — `sha1(repo-relative path)[:12]` under `workspace/knowledge/plans/<plan_key>/`, with a `meta.json` recording the readable `plan_name` / `plan_ref`. Two sessions that hold same-named plans **in different plan files are physically isolated** (each writes its own key directory); sessions collaborating on **one plan file** through boulder `session_ids` resolve the same path and share one directory. A session whose plan file does not resolve writes under the fallback identity `session-<sha1(session_id)[:8]>` (the full-id hash keeps ids sharing an 8-char prefix apart). Legacy name-keyed directories remain readable; writes always land in the key directory, and `clear_session` deletes the session's private identity directories while retaining plans shared with another session. The subagent boundary stays absolute — `knowledge` is `main_only`. Subagent handoffs feed this store deterministically: each child run keeps a 5-field handoff (`run.completion.handoff`), skill review filters the runs against the LIVE plan snapshot (cancelled/superseded branches out, `resolved_position` re-mapped), flattens the per-layer tree depth-first and writes `handoff-tree.json` BEFORE the extraction LLM (the raw data survives an interrupted synthesis), and the task/plan knowledge gains `hard_constraints` / `failed_branches_tree` / `success_steps` (plan-level `aggregate_success_steps`); the child's `SummaryDoc` carries `failed_branches` / `success_steps` through compression with a depth-scaled budget.
