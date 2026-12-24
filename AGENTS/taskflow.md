# TaskFlow

Part of [AGENTS.md](../AGENTS.md) index.

The completion gates (Tier 1 schema, CompletionJudge, the evidence ledger, `finish` gates: dag_completeness, unresolved_steps, evidence_reconciliation, evidence_reconciliation Phase 2), the TaskFlow state-machine guards and the child handoff are the tail of the original `## Architecture` block, verbatim; the overview and middleware chain stay in [AGENTS/middleware.md](middleware.md#architecture).

```
  completion gates (all always-on; ``evidence_reconciliation``'s evidence READ is the one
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
      ALSO enforced at generation time: the child agent is built with the
      merged envelope (`inject_handoff_and_result_into_schema(response_schema)`
      — the business schema plus status/summary/details/errors/next_steps and
      the handoff sub-object) passed as LangChain's `response_format`
      (AutoStrategy: provider-native structured output, else a
      structured-output tool call with a FORCED tool_choice). A child without
      a business schema gets the unified `MERGED_SCHEMA`. The schema prompt
      rides at the end of the step's task HumanMessage (not the system prompt,
      which stays byte-stable), and sessions_spawn exposes the same
      output_schema field so a tool-driven child can be constrained the same
      way. `StructuredOutputInjectMiddleware` (child binding 0, reading
      `StateKey.STEP_OUTPUT_SCHEMA`) keeps the merged envelope on every child
      model call and preserves the declared strategy identity. Structured
      output DEGRADES on a provider rejection
      (`agent/tools/subagent/model_caps.py`): level 0 (default) is LangChain's
      `response_format`; a 400 naming the structured-output strategy escalates
      to level 1 — the child sends `response_format={"type":"json_object"}`
      ITSELF via `NormalizingChatModel.with_request_options` (it survives
      `bind_tools`, which returns the inner model; tools are bound strict
      because OpenAI's auto-parse path demands it), keeps the schema in its
      task message, and the local validation FAILS the run on a shape miss —
      and, if that already errors, level 2 adds thinking OFF. The rung is
      PERSISTED per
      `(provider, model)` in `src/data/subagent_model_caps.json` with
      `escalated_at` + `reprobe_count`; `get_level` decays one rung once the
      backoff interval (24 h → 48 h → 7 d) passes, `confirm_level` commits the
      lower level after a successful spawn (a spawn at the persisted level is a
      no-op, so steady use cannot pin a degradation), and re-reaching the same
      rung refreshes the clock instead of restarting it. TRANSIENT errors
      (429/rate-limit/timeout/connection) never degrade a model even when their
      text mentions `response_format`. The learned labels are visible and
      clearable in 系统配置 → 模型配置 (GET/DELETE
      `/sherry-config/model-caps`, `server/service/models/caps.py`), so a
      provider that later accepts the default strategy can be retried without
      editing the JSON by hand. The runner retries from a clean checkpoint
      thread under ONE shared wall-clock budget)
    · CompletionJudge step gate — every subagent's unified gate
      (spawn/completion_judge.py): deterministic handoff fact-check +
      verify_step_evidence checks 1 / 1b / 2 / 3 / 4 (1b failed-branch and
      check-4 external-write findings are advisory, never hard failures),
      then auxiliary-LLM done / continue (model "failed" coerced to done;
      explicit boundary requirements without targeted evidence return continue).
      TaskFlow child tasks append an acceptance checklist + generic Edge-Case
      Audit (restricted config, boundary order, counters, /tmp temp scripts),
      and dedicated verification steps must carry boundary evidence.
      taskflow(action="resume") reads
      run.completion.judge_verdict / judge_feedback for criteria-bearing steps:
      done passes, failed retries within COMPLETION_JUDGE["max_retries"],
      missing / continue / drifted follows on_judge_error; a caller-declared
      step_outcome outranks both
    · CompletionJudge goal loop — every spawn, bounded by
      COMPLETION_JUDGE["goal_max_turns"] and gated by its master switch
      (COMPLETION_JUDGE["enabled"]; off = no judge call at all, whatever budget
      a caller passes); continue injects a follow-up turn. The judge's FIRST
      call is skipped when the opening turn produced a result AND the child
      session's ledger shows a passing, non-stale row — the ledger already
      carries the verdict a simple spawn would otherwise pay a model call for.
      Continuation turns (goal-loop CONTINUE/DRIFTED and steer) set
      `CONTINUATION_TURN` so `IterationBudget.before_agent` keeps the
      accumulated `iteration_budget_used` and any boosted
      `iteration_budget`; `try_continuation_boost` extends the per-turn cap in
      a decreasing 3-round series (base, ceil(2/3 base), ceil(1/3 base), max
      1.5x: explore 120->180, executor 150->225) when remaining <= 50% of the
      original cap, denying consecutive >80%-similar long results. Without a
      boost and with `used >= cap`, the goal loop finalizes
      `RunOutcomeStatus.BUDGET_EXHAUSTED` with
      `goal_loop_budget_exhausted_no_boost`; the old `RUN_ITER_CAP` /
      `RUN_ITER_USED` keys are removed and each new run/step resets
      `CONTINUATION_BOOST_COUNT` / `CONTINUATION_BOOST_TOTAL` /
      `CONTINUATION_TURN`.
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
    · taskflow(action="finish") gates dag_completeness + unresolved_steps — DAG completeness, no unresolved steps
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
      ``evidence_reconciliation Phase 2``'s goal judge (only for a flow with a description and
      at least EVIDENCE_RECONCILIATION["min_steps"] = 3 steps): a light fork
      (`agent/fork.py::fork_agent`, the taskflow model + a read-only
      verification face — read_file / search_files / terminal / code-intel —
      gated by `ForkToolGate`, `EVIDENCE_RECONCILIATION["fork_max_turns"]` = 10 iterations,
      BACKGROUND_REVIEW lane, sandbox) so the verdict can check a claim instead
      of judging a text summary alone. It inherits the caller's system prompt
      with a fixed verification appendix (dedicated fallback prompt when
      unresolvable) and accepts either JSON
      `{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` or the
      legacy `GOAL_MET:` / `GOAL_NOT_MET:` line; no explicit verdict, a fork
      error or an unparseable answer still fails open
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
    · Child handoff — every child returns ONE JSON object envelope carrying
      `status` / `summary` / `details` / `errors` / `next_steps` plus a
      `handoff` sub-object with five EXPERIENCE fields about ITS OWN layer
      (task_understanding / discovered_hard_constraints / locked_decisions /
      failed_branches / success_steps).
      At completion `_extract_handoff_json` reads the raw JSON `handoff`
      sub-object (legacy compatibility: last fenced ```json block), fail-open
      → None; lifecycle strips `handoff` from stored `result_text` (and strips
      wrapper fields not declared by a schema-bound step's original schema)
      and stores the normalized handoff on `run.completion.handoff`; the run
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

## Onboarding — public interface

Callers use the `taskflow` tool actions: `create` / `update_steps` / `plan` / `auto-dispatch` / `dispatch` / `resume` / `wait_all` / `finish` / `cancel` / `set_waiting` / `fail`. `wait_all` defaults its deadline to the DAG critical path using the configured maximum spawn depth (step timeout or max-depth subtree budget + 30s per node; serial sum / parallel max), while an explicit timeout is clamped between the depth-1-only critical path floor and the default max-depth critical path ceiling; the model-facing `taskflow` schema hides and drops `timeout_seconds`, so the main agent cannot shorten the wait; only direct Python callers/tests can pass an override. The merged `taskflow` tool declares action-scoped `skip_heartbeat_actions=('wait_all',)` (and the legacy `taskflow_wait_all` declares `skip_heartbeat=True`) so a long whole-flow wait skips stale-heartbeat tracking; `sessions_yield` likewise declares `skip_heartbeat=True`. Steps default to `auto: true`; a step with `auto: false` is never auto-dispatched by plan/resume/replan/update_steps and stays READY as a manual-review checkpoint until `taskflow(action='dispatch', step_ids=[...])` starts it; `wait_all` and the completion drain name it under `Manual dispatch checkpoint`. `validate_steps_list()` is the public guard against cyclic `depends_on`; `taskflow_plan`'s planner prompt folds verification/test-only work into the adjacent implementation step unless it needs an independent role or isolated environment. `shadow_git.restore_flow()` is the only supported rollback entry. Evidence is read through the collector API, not by opening its SQLite file. Frontend consumers use the `taskflow_updated` websocket event and the `taskflow_refresh` snapshot — never polling.

## Onboarding — internal architecture

Completion is a chain of gates: Tier 1 schema validation (generation-time merged-envelope `response_format` plus resume-time validate), the CompletionJudge unified gate and goal loop, the SQLite evidence ledger, `finish` gates: dag_completeness, unresolved_steps, evidence_reconciliation, evidence_reconciliation Phase 2, and state-machine guards (`expected_revision` CAS, stale-WAITING marker, inactivity sweep, `_auto_fail_finish`). Child handoff is the `handoff` sub-object of the child's single JSON envelope (legacy fenced blocks still parsed) extracted by `_extract_handoff_json`, filtered against the live plan snapshot and written to `handoff-tree.json` before the extraction LLM. `progress_push.py` fans each mutation out to the float panel and the board store; `SubagentCompletionDrainMiddleware` is the final programmatic check. `taskflow_adapter.run_taskflow_fallback` is the LDW L2 repair path.

- **Linear-chain session reuse** (always on; controlled only by step/token caps): `compute_chains` splits serial DAG segments at in-degree/out-degree > 1 and `chain_max_steps`; step JSON carries `chain_id` / `chain_position`, flow state `chain_session_keys` / `chain_retired_session_keys`. Chain heads spawn/fork (`fork_from_session_key`, `skip_inherited_marks`), successors continue the same child session with a new run via `continue_subagent_session`; `chain_max_tokens` rolls over. Branch dispatch prepares one fork-only compressed snapshot per predecessor session when inherited messages reach `min(int(window * 0.60), window - 2 * max_output)` (process-local LRU, predecessor checkpoint untouched, fail-open to raw messages, plus per-child plan-notes copies). Auto-resume/result idempotency route by `(flow_id, step_id)`, evidence payloads carry `step_id` and `verify_step_evidence` filters by the run-id turn scope, and cleanup preserves checkpoints until chain terminal/fork-dispatched. Plan/replan extract hard constraints from the full source task (bounded head+tail) into planner/replan prompts and child tasks, enforce transitive-`depends_on` reduction (`reduce_transitive_deps`, true diamonds preserved), and validate commit/test-write/scope-overlap/single-file-over-split violations with one corrective retry then fail-closed (planner prompt rules and default `max_steps` unchanged).
## Onboarding — invariants

- `finish` requires DAG completeness, no unresolved step (blocked/failed/skipped/cancelled are reported by id), and readable evidence with no FAIL/[stale]/[broken] row.
- Cycles are rejected at create/update time; `expected_revision` must be bumped on supersede so a stale writer loses its CAS.
- An EMPTY flow-scoped evidence read falls back only to the flow's own sessions; an UNREADABLE collector is a rejection, never an empty pass.
- `BUDGET_EXHAUSTED` is never `OK`: a child that did work without a DONE verdict keeps partial results and blocks dependents.
- A cancelled flow refuses resume; its DISPATCHED children are NOT killed by cancel.

## Onboarding — common pitfalls

Running a bare rewriting formatter in the regression gate (`black`/`prettier`/`ruff format` need `--check`/`--diff`); matching evidence paths by substring so `a.py` stales `bla.py`; omitting the flow stamp and reading the whole session instead of the flow's own sessions; using `step_id - 1` for a todo's current position after filtering; calling `resume` on a flow whose children are still running after cancel.
