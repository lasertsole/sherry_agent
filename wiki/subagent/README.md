# 🧩 Subagent Design: Two-Axis Roles, Privilege Guards & Layered Completion Gates

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> The design-level companion to the [Subagent System README](../../agent/tools/subagent/README.md). That document is the runtime and API reference — spawn pipeline phases, registry state machines, announce delivery, tool schemas, and the full configuration table. This page states the design invariants behind the role model, the spawn-privilege guards, and the four-layer completion gate stack, and names the failure modes each layer accepts.

Source of truth: `agent/tools/subagent/**` (`types/`, `capabilities/`, `roles/`, `spawn/`), `agent/tools/taskflow/evidence_collector.py`, `agent/tools/taskflow/self_eval.py` and `agent/tools/taskflow/tools/`, `agent/middlewares/subagent_completion_drain/`, `agent/middlewares/structured_output_inject/`, `config/features/agent_side/`. Every statement below was verified against that code.

## Table of Contents

- [Overview](#-overview)
- [Two Role Axes](#-two-role-axes)
- [Functional Roles: Definition, Loading, Behavior](#-functional-roles-definition-loading-behavior)
  - [Definition Files](#-definition-files)
  - [Fail-Open Loader](#-fail-open-loader)
  - [What a Role Drives](#-what-a-role-drives)
- [Spawn Privilege Guards](#-spawn-privilege-guards)
- [Completion Judge & Goal Loop](#-completion-judge--goal-loop)
- [Child Handoff](#-child-handoff-phase-1)
- [Layered Completion Gates](#-layered-completion-gates)
- [Relationships to Other Subsystems](#-relationships-to-other-subsystems)
  - [Synthesis Aggregation](#-synthesis-aggregation)
- [Configuration](#-configuration)
- [Test Map](#-test-map)
- [Limitations](#-limitations)

## 🎯 Overview

A spawned worker is described by two orthogonal answers to two different questions:

1. **Who may spawn, and over what?** — the **depth role** (`SubagentSessionRole`), derived from nesting depth. It alone decides spawn permission and control scope.
2. **What kind of worker is this?** — the **functional mode** (`FunctionalRole`: `executor` or `explore`), a two-value runtime label. Both modes share one system prompt, full tool face, and model family (`SUBAGENT_LLM_*`); the mode gates executor-only tools at runtime and labels the task message.

Completion is then verified by four always-on layers, ordered from the single child run outward to the parent turn: the child-run completion judge and goal loop, the TaskFlow step judge, the `taskflow(action="finish")` flow gates, and the parent-turn completion-drain programmatic gate. The two axes and the gate stack are the subject of this page; the API surface lives in the [module README](../../agent/tools/subagent/README.md).

### 🧱 Invariants

1. **The axes never merge.** A functional role cannot grant spawn permission, and the depth role cannot change the tool allow-list or the prompt. Both compose on every spawn.
2. **`executor` is the default mode.** With no functional-role hint, the child resolves to `executor`, loading the shared dual-mode definition; legacy `general` / `researcher` / `librarian` names normalize to `executor` / `explore`.
3. **Spawn privilege is depth-gated twice** — at assembly time (tool-policy intersection) and at call time (a permission check inside the tool itself).
4. **Role spawning is allow-listed per hop, never chain-walked.** A specialized parent may spawn its own role plus the read-only extras its `SPAWN_ALLOWED_CHILD_ROLES` entry lists; the invariant is single-hop (no permitted non-parent child may be write-capable), which is what makes multi-hop safe without ancestor traversal.
5. **Completion gates are on by default.** `COMPLETION_JUDGE["enabled"]` and `EVIDENCE_RECONCILIATION["enabled"]` are master switches; when on, only budgets and criteria are inputs.
6. **Fail-open means model error, unparseable output, or an unavailable lookup — never a negative verdict.** A parsed `RETRY`, `BLOCK`, or failing evidence row still blocks.
7. **Child context is isolated.** A child starts from its own empty message list; the parent transcript is never inherited, and there is no mode that changes this.
8. **Completion carriers are claims, not verified results.** The parent turn receives the child's report as a claim; when the session has no passing evidence, the drain gate appends a mandatory-verification message.

## 🧭 Two Role Axes

| Axis | Resolved from | Drives |
|------|---------------|--------|
| **Depth role** (`SubagentSessionRole`) | nesting depth | spawn permission, control scope |
| **Functional mode** (`FunctionalRole`) | explicit hint → `agent_id` match → configured default | role-switch message, runtime tool gate; shared LLM/tool face |

**Depth role.** `resolve_subagent_capabilities(depth, max_depth)` maps depth `0` to `MAIN` with `ControlScope.CHILDREN`, any `depth >= max_depth` to `LEAF` with `ControlScope.NONE`, and everything in between to `ORCHESTRATOR` with `CHILDREN`. The single predicate behind permission decisions is `can_spawn_children(role)`, true for `MAIN` and `ORCHESTRATOR` only. Depth itself resolves from the run record first, then from the `:subagent:` count in the session key (`get_subagent_depth`). `max_spawn_depth` defaults to `2` and is hard-capped at `2`.

**Functional mode.** `_resolve_functional_role(hint, agent_id)` tries the explicit hint (an unknown hint logs a warning and falls through; legacy names migrate), then the `agent_id` name, then the configured `default_functional_role`, and finally `EXECUTOR`. The packaged `executor` definition is a shared dual-mode prompt; `explore` aliases the same definition. The mode is stamped into the child state register (`FUNCTIONAL_ROLE`) and a separate internal role-switch HumanMessage (content `[Mode: EXECUTOR]` / `[Mode: EXPLORE]`, metadata `provenance="role_switch"` and `run_mode`), filtered from compression summaries; the task HumanMessage stays pure task content (`origin="user"`, `subagent_task=true`).

The two axes stay orthogonal in both directions: an `explore` child at depth 1 is still an `ORCHESTRATOR` that may spawn (subject to mode containment); an `executor` at the depth limit is still a `LEAF` that may not.

## 🧰 Functional Roles: Definition, Loading, Behavior

### 📄 Definition Files

Built-in definitions ship inside the package, tracked and distributable, at `agent/tools/subagent/roles/definitions/<name>/AGENTS.md`. An optional per-user override may sit (untracked) at `workspace/subagent_roles/<name>/AGENTS.md`; resolution order is **override → package default → none**, and the override directory name is configurable. Each file carries YAML frontmatter (`name`, `description`, `model_tier`, `tools`) plus a markdown body that is appended to the child prompt. `tools: inherit` resolves to “all tools”; an unknown `model_tier` falls back to `inherit`.

| Mode | Purpose | Effective LLM tier | Shared tool face / enforcement |
|------|---------|--------------------|-------------------------------|
| `executor` | Default worker; write-capable implementation and command execution; may also spawn read-only `explore` children | `auxiliary` | full child tool face: `read_file`, `write_file`, `patch_file`, `terminal`, `python_repl`, `execute_code`, `todo`, code-intel/LSP, ast-grep, spawn, coordination |
| `explore` | Read-only codebase and web research | `auxiliary` | same registered face; `SubagentToolRoleGate` refuses `write_file`, `patch_file`, `python_repl`, `execute_code` and mutating `lsp_rename(dry_run=False)` / `lsp_format(write=True)` |

Legacy names normalize at input boundaries: `general` → `executor`, `researcher` / `librarian` → `explore`. There is one packaged shared dual-mode definition (`executor`; `explore` aliases it); workspace overrides may still replace `workspace/subagent_roles/<mode>/AGENTS.md`.

**Shared face and runtime enforcement.** Every child, in either mode, receives the ast-grep structural tools `ast_grep_search` / `ast_grep_rewrite`, the full tree-sitter code-intel suite (`explore`, `callers`, `callees`, `impact`, `path`, `semantic_code_search`), all nine LSP tools (`lsp_goto_definition`, `lsp_find_references`, `lsp_workspace_symbol`, `lsp_call_hierarchy`, `lsp_rename`, `lsp_diagnostics`, `lsp_format`, `lsp_status`, `lsp_hover`), `execute_code` (PTC), spawn tools, and the opt-in coordination tools. The tool metadata declares `subagent_roles` (`["executor"]`, `["executor", "explore"]`, or absent = both). `SubagentToolRoleGate` (child binding 4, before ToolGuardrails) reads the current mode from the state register and refuses disallowed calls with the current mode and adapted roles in the error; `lsp_rename` / `lsp_format` are checked on their arguments (`dry_run=False` / `write=True`) and stay preview-by-default. Both modes share one prompt and one model configuration so prefix-cache content is identical; each run emits a separate role-switch HumanMessage carrying `[Mode: EXECUTOR]` / `[Mode: EXPLORE]`, not a tag inside the task message.

**LLM family.** `SUBAGENT_LLM_*` is the single configured family for both modes; legacy per-role families (`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`) are read as migration fallbacks.
### 🛡️ Fail-Open Loader

`load_role_definition(role)` walks the candidate paths, parses the first existing file, and returns `None` on every failure: no file at all, missing or unterminated frontmatter, non-mapping frontmatter, an invalid `tools` value, or an unreadable file. Each parse failure logs a warning; the caller treats `None` as the shared EXECUTOR definition. The loader is fail-open on *model, file, and parse* problems only — it can never turn a malformed definition into a privileged one. `load_all_role_definitions()` caches results in-process; call `invalidate_role_cache()` after editing a workspace override.

### ⚙️ What a Role Drives

**LLM selection.** A per-session model profile (executor) wins and carries the child's own `max_output_tokens` (default 8192); otherwise an explicit `model_override` applies; otherwise a configured `SUBAGENT_LLM_*` family applies; otherwise the role's `model_tier` applies; otherwise the depth role decides (ORCHESTRATOR → main LLM, LEAF → auxiliary LLM). Both modes use the same resolver and model configuration.

```text
per-session model profile (executor, own max_output_tokens, default 8192)
  └─► explicit model_override
        └─► configured SUBAGENT_LLM_* family
              └─► functional-role model_tier ("auxiliary")
                    └─► depth role (ORCHESTRATOR → main LLM, LEAF → auxiliary LLM)
```

**System prompt.** Both modes load the shared dual-mode `executor` definition: it adds the role line to `## Your Role`, appends the definition body as `## Role Instructions`, and includes `## Task Tracking` in the task-free static section before `## Rules` (ALWAYS use `todo` for 2+ step tasks, mark items `done`, read the list back after compression, and in EXPLORE mode track examined/remaining files and symbols). The system prompt is mode-agnostic and byte-stable; the mode label lives in the separate role-switch HumanMessage, not the system prompt or task message. `SubagentPromptContext(has_todo_tool=False)` suppresses the task-tracking section for a tool-denied caller. It also includes a task-free `## Notes (private model-only state)` section before `## Rules` documenting the session-scoped `notes` / `notes_inspect` tools (virtual paths, 1 MB/file cap, never disclose).

**Tool policy.** Both modes receive the full registered child tool face. Per-spawn `extra_tools` join it, subject to the unconditional `main_only` metadata drop and to runtime `SubagentToolRoleGate` decisions. `todo` is tagged `scope=both` and available in both modes. Both modes also receive the private `notes` (write/append) and `notes_inspect` (read/search/list) tools; notes persist in `APP_HOME/plan_notes/<session>/` and are re-injected after compression as a 4 KB thread hint.

**Compression.** The summarization middleware filters role-switch messages out of the summary (they are internal control signals), uses their `run_mode` metadata only to track mode transitions, summarizes the current run's mode fully, and collapses cross-mode AIMessage tool calls to `[MODE executed: names — details omitted]` while skipping cross-mode ToolMessages, so an EXPLORE step sharing a session with an EXECUTOR step does not re-inject write-tool noise.

**Skill visibility.** Each child's tools are stamped with `metadata["caller_role"]` (`executor` or `explore`) next to `caller_scope`. `skill_list` and `skill_view` hide a skill whose frontmatter `roles: [...]` omits the mode; a skill without `roles` is visible to every mode, and the main agent skips the check. Legacy role names in `roles:` are normalized (`general` → `executor`, `researcher` / `librarian` → `explore`). `skill_view` reads the target SKILL.md directly, so the same `roles` gate is applied there; the delegate `load_skills` validation uses the identical filter. Builtin tags: `multimodal_rag` / `llm_wiki` are hidden from the executor (visible to `explore`), `bugfix-contract` is executor-only, and the multimedia chain + `code_wiki` stay all-visible.

## 🔒 Spawn Privilege Guards

Depth-based spawn privilege is enforced at two independent points, so no single leak can escalate it (functional-role containment is a third, orthogonal gate — see the note below):

- **Assembly time (primary gate).** After the final allow-list is built from the role whitelist and `extra_tools`, Phase 8.6 intersects it with `can_spawn_children(role)`: for any role that may not spawn, `sessions_spawn` and `sessions_yield` are stripped from the list. In inherit mode the list is empty and the default deny-list already blocks the pair, so the intersection is a no-op there.
- **Call time (defense in depth).** `check_spawn_permission(session_id)` resolves the canonical caller key (child and swarm keys verbatim; any other id gets the `agent:main:session:` prefix), resolves depth from the run record first and the session-key shape second, then resolves the depth role and refuses non-spawning callers. It returns a `(allowed, reason)` tuple and never raises; the tool renders the refusal through its existing string contract.

```text
assembly:  final allow-list ∩ can_spawn_children(role)   → sessions_spawn / sessions_yield stripped
call:      check_spawn_permission(session_id)            → "status=forbidden", never raises
```

The call-time guard backs `sessions_spawn` (the escalation path) in both the tool and the runtime spawn wrapper. `sessions_yield` is protected by assembly-time stripping alone.

**Functional-mode containment (a third, orthogonal gate).** Depth decides *whether* a worker may spawn; containment decides *which mode* it may spawn. `_check_role_containment` (`spawn/core.py`) reads the requester's own run record — one hop, never the ancestor chain — and consults `SPAWN_ALLOWED_CHILD_ROLES` (`types/functional_role.py`): `executor` may spawn `executor` / `explore`; `explore` may spawn `explore` only; an absent entry means same-role only, and `MAIN` (no run record) is unrestricted. Multi-hop safety rests on a single-hop invariant: every permitted non-parent child is read-only, so a write mode can only reach read-only modes and no path returns to a write capability. A disallowed mode is refused (never silently re-roled) with the allowed set and the way out named in the message: `Pass functional_role="<one of the allowed modes>"; use a main agent to spawn a different mode.`
## 🧩 Strategy Tables & Guarded Transitions

Two stateful decisions are explicit objects (2026-11-09 design audit):

- **Structured-output degradation** is a `StructuredOutputStrategy` in
  `agent/tools/subagent/model_caps.py` (`level`, `label`, `sends_json_mode`,
  `thinking_off`, `local_validation_fatal`). The spawn path resolves the
  persisted integer once with `strategy_for()` and reads flags; the integer
  stays the on-disk compatibility format, but no call site compares
  `level >= 1/2`. The persisted entry also carries `escalated_at` and
  `reprobe_count`: `get_level` decays one rung after 24 h → 48 h → 7 d,
  `confirm_level` commits the decayed rung once a spawn succeeds at it, and a
  transient 429 / rate-limit / timeout / connection error never degrades a
  model. Menu → System Config → Model Config lists and clears the learned
  labels through `GET|DELETE /sherry-config/model-caps`.
- **Completion delivery** transitions through one table
  (`registry/delivery_state.py::_ALLOWED_TRANSITIONS`). Every `mark_delivery_*`
  helper calls `transition_delivery()`, so `DELIVERED` and `DISCARDED` are
  terminal and an illegal edge raises `InvalidDeliveryTransitionError`; same-state
  transitions stay idempotent for crash recovery.

## 🧱 Spawn Request, Modules & Completion Events

The 2026-11-10 design audit reshaped the spawn pipeline without changing its
behavior:

- `spawn/request.py::SpawnRequest` is the frozen request object the
  orchestration receives. `spawn_subagent_direct(request=None, **legacy)`
  keeps the historical keyword-argument call shape through `from_legacy`.
- `spawn/core.py` is a 732-line facade; the phases live in `handoff.py`,
  `validation.py`, `isolation.py`, `child_agent_factory.py`, `lifecycle.py` and
  `ptc_prefill.py`, and the facade re-exports every name older imports use.
- Child completion is event-driven: terminal transitions publish through
  `registry/completion_events.py` (backed by `runtime/event_wait.py`), and
  `taskflow_wait_all` wakes on them. The old poll interval remains the
  fallback that covers a missed notification.

## 🧪 Completion Judge & Goal Loop

The completion judge (`spawn/completion_judge.py`) is the subagent-level gate. An auxiliary LLM at temperature `0` receives the task, the child's latest response (capped at `8000` characters on the legacy baseline; scaled with the serving model's output budget), the child session's verification-evidence summary, and the task's acceptance criteria, and returns `DONE`, `CONTINUE`, or `DRIFTED` with a one-sentence reason. `CONTINUE` carries a short continuation prompt; `DRIFTED` carries a `drift_correction` directive. Parsing degrades safely — JSON repair first, then a regex scan — and any model error or unusable output finalizes as `DONE` with an explicit fail-open reason.

**Task anchoring.** The child's task rides in the initial task `HumanMessage` (tagged `metadata.origin="user"` and `subagent_task=true`), not in the system prompt: the system prompt stays task-free and byte-stable across a reused child session. At spawn the exact final task `user_message` is also dual-written to the child's state register under `subagent_current_task` (with `run_id` / `flow_id` / `step_id`; the TaskFlow fields are empty for non-TaskFlow children), and the initial task message carries the matching `task_run_id` / `task_flow_id` / `task_step_id` metadata. Compression rebuilds the current run's snapshot after the summary pair with `task_snapshot=true`; if the current original anchor is still in the preserved tail it is kept without duplication, and older steps remain history rather than being rebuilt. Legacy/no-state sessions fall back to the latest tagged task message. At spawn, normative clauses extracted from the task are dual-written to the child's state register under `subagent_task_acceptance` and are shown to the judge; the key is deleted when the child's session state is released.

The goal loop runs on every spawn whose budget exceeds one turn, under `COMPLETION_JUDGE["goal_max_turns"]` (default `5`), which counts the first turn. A per-spawn `goal_max_turns` parameter overrides it. On `CONTINUE` the judge's prompt is injected as the next `HumanMessage` on the **same checkpoint thread**, so the continuation extends the same child conversation instead of starting a new one.

```text
turn 1 ─► judge DONE ─────────────────────────────────────► finalize
      ├─► judge CONTINUE (continuation_prompt) ─► turn 2 ─► judge …
      └─► judge DRIFTED ─► inject drift_correction (task + acceptance) ─► turn 2 ─► judge …
               (repeat until DONE, empty continuation prompt, or turns_used == goal_max_turns)
```

`DRIFTED` means the recent work does not serve the original task (preparatory work such as reading files stays `CONTINUE`/`DONE`). A drift injects a corrective `HumanMessage` marked `metadata={"internal": true, "provenance": "drift_correction"}` that quotes the task and acceptance criteria (or uses the judge's own correction text); the drift counter accumulates across intervening `CONTINUE` verdicts. Three drifts report the run as `BUDGET_EXHAUSTED` with `error="task_drift_3_times"` — checked before the turn-budget guard so a final-turn drift is not mislabeled as plain exhaustion. Exhausting `goal_max_turns` without a `DONE` verdict finalizes as `BUDGET_EXHAUSTED` with `error="goal_loop_budget_exhausted"` — the run did work but never proved completion. An empty continuation prompt also ends the loop. A budget of `1` keeps the child single-turn: the judge is not called at all. The old run-level cap is gone; continuation turns (goal-loop `CONTINUE`/`DRIFTED` and steer) set `CONTINUATION_TURN` so `before_agent` keeps `iteration_budget_used` and any boosted `iteration_budget` instead of resetting. When a continuation starts with remaining budget <= 50% of the original cap, `try_continuation_boost` adds a decreasing three-round series (base, ceil(2/3 base), ceil(1/3 base), capped at 1.5x: explore 120->180, executor 150->225); consecutive near-identical long results (>80%) deny the boost. When no boost is available and `used >= cap`, the loop finalizes `BUDGET_EXHAUSTED` with `error="goal_loop_budget_exhausted_no_boost"`.

## 🤝 Child Handoff (Phase 1)

Every child returns ONE JSON object envelope.
The provider-enforced envelope carries `status`, `summary`, `details`,
`errors`, `next_steps` and a `handoff` sub-object with the five EXPERIENCE
fields about ITS OWN layer — `task_understanding`,
`discovered_hard_constraints`, `locked_decisions` ({decision, reason}),
`failed_branches` ({branch, failure_reason}) and `success_steps`
({step, tool, params, outcome}). `inject_handoff_and_result_into_schema`
merges the step's business `output_schema` with that envelope;
`StructuredOutputInjectMiddleware` keeps it on every child model call. At
level 0 the merged schema is declared at agent creation (LangChain 1.3's
ToolStrategy requires its structured tool upfront) and provider-enforced, so
the handoff cannot be dropped; levels 1/2 keep JSON mode + prompt guidance and
the post-run merged-schema validation. Schema-bound stored results are reduced
to the step's original business fields (wrapper fields and `handoff` are
stripped) so TaskFlow resume validates them unchanged.

At completion `_extract_handoff_json` reads the JSON `handoff` sub-object (or,
backwards-compatibly, the last fenced ```json block) and stores the five fields
on `run.completion.handoff`; metadata (`depth`/`agent_label`/`outcome`/
`children`) is never accepted from the model — code injects it. The run record
also carries the TaskFlow coordinates (`step_id`/`flow_id`) captured at spawn,
and parent delivery renders the JSON `summary`/`status`/`details` instead of
echoing the full result.

Skill review then reads the descendant runs' handoffs, filters them against
the CURRENT plan snapshot (a cancelled todo or a superseded flow drops its
runs; `resolved_position` re-maps `step_id` to the todo's CURRENT position,
never `step_id - 1`), assembles the per-layer tree (orphans whose parent was
filtered are promoted to roots), and flattens it depth-first into
`failed_branches` / `success_steps` / `hard_constraints` / `locked_decisions`
with a `source` label
(`depth-1:label > depth-2:label`). The raw merged tree is written to
`handoff-tree.json` BEFORE the extraction LLM runs (atomic, idempotent
overwrite), so an interrupted synthesis never loses it; the LLM's
`plan-summary.json` is a second, lossy layer on top. the raw tree is available on disk as `handoff-tree.json`; the model-facing
`knowledge` tool and its system-prompt block are retired.

The child's summarizer carries the handoff through compression: `SummaryDoc`
gained `failed_branches` (capped by `failed_branches_max_items`) and
`success_steps` (capped by `success_steps_max_items`; tentative entries are
replaced with the final curated direct path once the approach settles), its
`constraints` rule asks for HARD constraints first, and every subagent summary uses a
depth-scaled budget — `summary_total_max_tokens_base` (5000) plus
`summary_total_max_tokens_depth_step` (1000) per level above the deepest —
while the main agent keeps its flat 4000.

## 🚦 Layered Completion Gates

Four gates stack from the child run outward. All four are on by default; `COMPLETION_JUDGE["enabled"]` and `EVIDENCE_RECONCILIATION["enabled"]` can disable the judge and goal gate respectively, while budgets and criteria remain the normal inputs.

| # | Layer | Gate | Input it needs | Fail-open behavior |
|---|-------|------|----------------|--------------------|
| 1 | Child run | completion judge + goal loop (`spawn/completion_judge.py`) | task, latest response, evidence summary; budget `goal_max_turns` (default `5`) | model error / unparseable → `done` |
| 2 | Step | CompletionJudge's unified completion gate (`spawn/completion_judge.py`) + deterministic handoff fact-check (`evidence_collector.py::verify_step_evidence`) | the step's `judge_criteria` / `validation_criteria` (criteria-bearing steps read `run.completion.judge_verdict` / `judge_feedback`) | judge missing / `continue` / `drifted` → `COMPLETION_JUDGE["on_judge_error"]` (`block` by default); model returns `failed` → defensive fallback to `done` |
| 3 | Flow | `taskflow(action="finish")` gates dag_completeness / unresolved_steps / evidence_reconciliation (`agent/tools/taskflow/tools/taskflow_finish.py`) | DAG state and flow evidence | unreadable ledger → pass |
| 4 | Parent turn | completion-drain programmatic gate (`agent/middlewares/subagent_completion_drain/`) | the session's verification-evidence summary | lookup failure → gate skipped |

**Layer 2 — CompletionJudge.** There is no separate step-level LLM judge any more. CompletionJudge is the single completion gate for every subagent: it performs deterministic handoff fact-checking plus four checks (`evidence_collector.py::verify_step_evidence` — declared files against shadow-git dirty paths, declared data sources against trajectory tool calls, `expected_evidence_chain` coverage, and `allowed_paths` edit bounds / unexpected side effects), then an optional auxiliary-LLM semantic verdict (`done` / `continue`; the prompt forbids `failed`, and a model that emits it is defensively coerced to `done`). A hard factual contradiction returns `FAILED` with feedback **without calling the LLM**. After `taskflow(action="resume")` injects a child result, a criteria-bearing step reads `run.completion.judge_verdict` / `judge_feedback`: `done` passes; `failed` re-dispatches with the feedback while the retry count is below `COMPLETION_JUDGE["max_retries"]` (default `2`), exhausting the budget blocks the step; missing / `continue` / `drifted` follow `COMPLETION_JUDGE["on_judge_error"]` (`block` by default). CompletionJudge does **not** consume the evidence ledger — that reconciliation belongs to Gate C.

**Layer 3 — flow gates.** `taskflow(action="finish")` refuses the `DONE` transition until `dag_completeness` sees every step `done` or `blocked`, `unresolved_steps` sees no blocked steps, and `evidence_reconciliation` sees no `FAIL` or `[stale]` flow evidence (plus the opt-in read-only light-fork `evidence_reconciliation Phase 2` check for a described flow of `EVIDENCE_RECONCILIATION["min_steps"]` steps or more).

**Layer 4 — parent-turn gate.** When the drain injects queued completion carriers, it also checks the parent session's evidence. The carriers are injected verbatim; if the session has no passing evidence, a mandatory-verification message is appended after them. The check is unconditional — no configuration disables it — and it is fail-open only when the evidence lookup itself is unavailable. It reads the same invalidation marks the flow gates do: a `[stale]` or `[broken]` row is not a pass, so a child whose work a later write invalidated cannot drain as if it were verified.

**Completion coalescing & crash recovery.** While another step in the same TaskFlow is still `DISPATCHED`, `delivery.py` skips the EventBus dual-path and auto-turn and parks the completion in the steering queue; the last completion wakes main once and the Layer-4 drain injects all queued carriers in one model call. The sweeper fails dead `DISPATCHED` steps whose child is TERMINAL past `TASKFLOW_INFRA["dispatched_orphan_grace_s"]` (300 s) as `child_dead_after_grace`, and `pending_injections` bounds consumed tombstones to 500 so duplicates cannot revive drained runs; rows carry `flow_id` and plan/TaskFlow deletion or pruning (and session cleanup) purges matching rows, including tombstones.

**Restart semantics.** No task survives a restart, so a RUNNING run restored from disk is terminalized as a TIMEOUT with `pause_reason=process_restart` (leaving it RUNNING made every liveness reader believe the child was alive), and every persisted monotonic timestamp is rebased onto the restore point — a value from the previous process can read as hours old or as a future time, which silently disabled each expiry check. Its delivery stays PENDING and the sweeper's undelivered scan announces it, so the owning step learns instead of staying DISPATCHED. Killing a run that is INTERRUPTED releases its per-session guard state here too: there is no live child agent whose `finally` would do it.

A parsed negative verdict always blocks: fail-open covers model errors, unparseable output, and unavailable lookups, never a real `failed` verdict or a failing evidence row. The gate-internals (breaker thresholds, announce retries, the evidence ledger) are detailed in the [Loop Prevention README](../loop-prevention/README.md) and the [Long-Running Tasks README](../long-running-tasks/README.md).

## 🔗 Relationships to Other Subsystems

| Subsystem | What crosses this boundary | Details |
|-----------|---------------------------|---------|
| TaskFlow engine | step dispatch, `judge_criteria`, `expected_evidence_chain`, `allowed_paths`, `aggregate_deps`, finish gates dag_completeness / unresolved_steps / evidence_reconciliation (+ read-only light-fork evidence_reconciliation Phase 2) | [Long-Running Tasks](../long-running-tasks/README.md) |
| Loop prevention | completion gates, judge budgets, drain and announce retry behavior | [Loop Prevention](../loop-prevention/README.md) |
| Context engine | child transcripts are persisted to MesMemory through `MessagePersistenceMiddleware` (their session-scoped rows are removed when the child session is deleted), alongside the completion carrier | [Context Engine README](../../context_engine/README.md) |
| Runtime lanes | the `SUBAGENT` lane bounds concurrent child runs; over-limit spawns queue as `PENDING` | [Loop Prevention](../loop-prevention/README.md) |
| Memory store | a non-empty drain reloads the shared SQLite memory store (`load_from_store()`, fail-open); there is no save-back | [Subagent System README](../../agent/tools/subagent/README.md) |

### 🧵 Synthesis Aggregation

`taskflow(action="run_task", aggregate_deps=True)` marks a synthesis step so its dispatched task text carries its dependencies' recorded results. The flag is stored on the step, and `build_task_with_dep_results(step, steps, results)` appends a `## Upstream Results` block with one `### {step_id}` section per dependency in `depends_on` order, matching each dependency's `child_session_key` against the flow's `{child_session_key, result, result_hash}` record; a dependency with no recorded result contributes a `no result recorded` placeholder. Because the aggregation is re-derived on every dispatch or retry from stable records, the stored step task is never rewritten; without the flag the task text is unchanged. The full behavior is documented in the [Long-Running Tasks README](../long-running-tasks/README.md).

## ⚙️ Configuration

| Knob | Location | Default | Effect |
|------|----------|---------|--------|
| `goal_max_turns` | `config/features/agent_side/completion_judge.py` | `5` | goal-loop turn safety net, including the first turn (continuation boost is the primary budget limiter) |
| per-spawn `goal_max_turns` | `sessions_spawn` parameter | `None` → configured value | overrides the budget for one spawn |
| per-spawn `run_timeout_seconds` | `sessions_spawn` parameter / `SubagentConfig.run_timeout_seconds` | `600` s | wall-clock ceiling for the run AND its subtree: frozen on the run, descendants capped by the parent's remaining budget (1 s fail-fast floor); a non-OK parent cascade-kills its live descendants |
| `max_retries` | `config/features/agent_side/completion_judge.py` | `2` | `FAILED` verdicts retried by TaskFlow resume before the step is blocked |
| `default_functional_role` | `SubagentConfig` | `"executor"` | fallback when neither a hint nor an `agent_id` match resolves |
| `roles_override_dir_name` | `SubagentConfig` | `"subagent_roles"` | workspace directory holding optional role overrides |
| `max_spawn_depth` | `SubagentConfig` | `2` | depth at which the role flips to `LEAF` (hard cap `2`) |
| `verify_commands` | `config/features/agent_side/evidence_ledger.py` | test / lint / build / typecheck / format families | commands auto-recorded as verification evidence |
| `result_text_caps` | `agent/tools/subagent/output_caps.py` | legacy values | scales the stored/delivery/summary/judge/transcript caps by `W/8000` for a configured serving-model output budget `W`; unset keeps the legacy values |
| `role_profile_max_output` | `AGENT_CONFIG.subagent_models[role].max_output_tokens` | `8192` | the role profile's own output cap (decimal string, min 8K); drives both the child request and its result-text caps, independent of the MAIN env budget |
| `executor_max_iterations` | `config/features/agent_side/iteration_budget.py` | `150` | per-turn model-call budget for the executor child (tool results are free); other subagent roles keep `explore_max_iterations=120`; `iteration_budget_sub` defaults to 150 and clamps the effective cap |

## 🗺️ Test Map

| Area | Tests |
|------|-------|
| Role enum and loader | `tests/agent/tools/subagent/types/test_functional_role.py`, `tests/agent/tools/subagent/roles/test_loader.py` |
| Role-driven spawn behavior | `tests/agent/tools/subagent/spawn/test_functional_role_integration.py`, `tests/agent/tools/subagent/spawn/test_system_prompt_role.py` |
| Spawn privilege guard | `tests/agent/tools/subagent/test_spawn_privilege_guard.py` |
| Functional-role containment | `tests/agent/tools/subagent/test_spawn_role_containment.py` |
| Completion judge and drain | `tests/agent/tools/subagent/test_completion_judge.py`, `tests/agent/tools/subagent/test_completion_drain.py` |
| Parent-turn gate | `tests/agent/middlewares/test_completion_drain_gate.py` |
| Completion judge / step evidence | `tests/agent/tools/subagent/test_completion_judge.py`, `tests/agent/tools/taskflow/test_evidence_collector.py`, `tests/agent/tools/taskflow/test_resume_with_judge.py` |
| Finish gates | `tests/agent/tools/taskflow/test_finish_gate.py` |
| Synthesis aggregation | `tests/agent/tools/taskflow/test_synthesize.py`, `tests/agent/tools/taskflow/test_synthesize_e2e.py` |

## ⚠️ Limitations

- The CompletionJudge is fail-open by design inside the judge: an unreachable or unparseable model finalizes `done`. At the TaskFlow step gate, a missing / `continue` / `drifted` verdict follows `COMPLETION_JUDGE["on_judge_error"]` (`block` by default), and only a deterministic hard contradiction yields `failed`. Availability of the model call wins over strictness — a wedged judge must never trap a run.
- `goal_max_turns` of `1` makes the child single-turn; the completion judge is not called for that spawn.
- The call-time privilege guard backs `sessions_spawn`; `sessions_yield` relies on assembly-time stripping alone.
- The parent-turn gate reasons over a text evidence summary and its `FAIL` / `[stale]` markers, not over a structured ledger.
- `aggregate_deps` concatenates raw dependency results — it does not summarize, so very large results grow the dispatched task text.
- Child context isolation is fixed by design: there is no mode that inherits the parent transcript.
- Child checkpoints are kept latest-only after a run: the child's own checkpoint thread retains the newest top-level checkpoint and its writes; `tools:*` / `model:*` namespaces are pruned. Deleting a main session cascades to every descendant run; the boot sweep deletes orphan subtrees whose root session is gone.
