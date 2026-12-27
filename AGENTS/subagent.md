# Subagents

Part of [AGENTS.md](../AGENTS.md) index.

The subagent system — spawn shape (`SpawnRequest`/facade), spawn wall-clock and depth budgets, role containment, checkpoint retention, the restart state transition, `runtime/effects/`, `ExecutionAdvisorGate` and the lanes it waits in — is the middle of the original `## Architecture` block, verbatim; the overview and middleware chain stay in [AGENTS/middleware.md](middleware.md#architecture).

```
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

     Spawns are ROLE-CONTAINED around the two merged modes (`executor` /
     `explore`, types/functional_role.py): `SPAWN_ALLOWED_CHILD_ROLES` lets
     executor spawn executor / explore, and explore spawn explore only. An
     absent entry means same-role only, MAIN stays unrestricted, and the
     allow-list only ever adds read-only roles — that single-hop rule keeps
     multi-hop safe, so a read-only explore cannot hire a write-capable
     executor. The refusal names the allowed set and the way out, and
     `functional_role` rides on the tool for a same-role fan-out

  `ExecutionAdvisorGate` is a MAIN-agent-only middleware (never added to
  `_build_child_middlewares`, and `_active` also rejects any
  `:subagent:`/`:swarm:` session). It counts calls whose tool metadata declares
  `delegation_pressure="count"` per turn (`"exclude"` opts out) and
  advises at three levels through its own mid-turn `abefore_model` path, never
  blocking: at 5 (`plan_nudge_after`) one PLANNING NUDGE names the planning
  tools that are actually registered (`todo`, and
  `taskflow(action="plan")`); at 7 a `<system-reminder
  source="execution_advisor">` delegation warning; at 12 the escalated variant.
  When the turn already dispatched TaskFlow steps, the 7/12 messages switch from
  "call `sessions_spawn`" to "`wait_all` / `dispatch`, stop reading" — a TaskFlow
  dispatch IS delegation. A successful accepted/pending `sessions_spawn` or a
  successful TaskFlow dispatch wave (`taskflow(action="dispatch")` or the
  plan's auto-dispatch, detected from the answer text) resets the counter; a
  failed spawn/dispatch does not, and writes alone do not. `after_agent` clears
  everything — including the plan-tracking flags (`has_todo` /
  `has_taskflow` / `has_taskflow_dispatch`) — so a NEW turn is nudged to plan
  again. Browser debugging tools are excluded from counting.
```

## Onboarding — public interface

External callers must go through `agent/tools/subagent/__init__.py`: `spawn_subagent_direct()` (accepts a frozen `SpawnRequest` from `spawn/request.py`, plus the legacy keyword shape via `from_legacy`) and `announce_completion` from `registry/completion_events.py`. Tools exposed to the LLM are `sessions_spawn` and `sessions_messages` (token-budgeted, spawner-only). Middleware sets are declared in `agent/middlewares/specs.py::MIDDLEWARE_SPECS`, not assembled at call sites. Do not import `spawn/core.py` internals directly — it is a compatibility facade.

## Onboarding — internal architecture

`spawn/core.py` re-exports a facade over `handoff.py`, `validation.py`, `isolation.py`, `child_agent_factory.py`, `lifecycle.py` and `ptc_prefill.py`. Terminal transitions publish through `registry/completion_events.py` + `runtime/event_wait.py`, waking `taskflow_wait_all`, the sweeper and auto-turn's idle wait (the old poll interval remains only as a missed-notification fallback). `registry/delivery_state.py` and `taskflow/step_state.py` each own one transition table. `runtime/effects/` is an opt-in second layer: one intent row per `(kind, key)`, CAS on `(id, generation, status='in_flight')`, wall-clock `due_at`.

The two functional modes share one system prompt, full tool face, and model family (`SUBAGENT_LLM_*`); each run emits a separate internal role-switch `HumanMessage` (`[Mode: EXECUTOR]` / `[Mode: EXPLORE]`, metadata `provenance="role_switch"` + `run_mode`) before the pure task `HumanMessage` (`origin="user"`, `subagent_task=true`). The mode is also stamped in the state register (`FUNCTIONAL_ROLE`) and gates write/PTC tools at runtime through the child `SubagentToolRoleGate` middleware (CodeIntel/LSP/ast-grep/semantic tools are no longer injected; `search_files`/rg is the shared retrieval surface). Compression filters role-switch messages out of summaries (using their `run_mode` metadata only to track mode transitions, summarizing the current run's mode fully and collapsing cross-mode tool calls to one-line placeholders) and re-injects the current run's state-backed task snapshot (`subagent_current_task`; legacy sessions fall back to the latest tagged task message).

Child output is one JSON envelope: `agent/tools/subagent/handoff_schema.py` merges the step's business `output_schema` with `status`/`summary`/`details`/`errors`/`next_steps` + a `handoff` sub-object, injected by `StructuredOutputInjectMiddleware` (child binding 0, reading `StateKey.STEP_OUTPUT_SCHEMA`). Level 0 declares the merged schema at `create_agent` time (LangChain 1.3 ToolStrategy needs its tool upfront); levels 1/2 keep JSON mode + prompt guidance and validate the merged schema post-run. The lifecycle strips `handoff` and injected wrapper fields before storing `result_text` (schema-bound results keep only original business fields so TaskFlow resume validates unchanged), stores the normalized handoff separately, and delivery renders `summary`/`status`/`details` instead of echoing the full result. Task text lives only in the tagged initial HumanMessage (`subagent_task=true`) and its exact state snapshot (`subagent_current_task`, keyed by `task_run_id`); compression rebuilds the current run's snapshot, never an older step's anchor.

## Onboarding — invariants

- Every built-in child prompt carries `## Task Tracking` in its task-free static section (the task itself rides in the initial HumanMessage): 2+ step work uses the session-local `todo` list, which survives compaction because it lives in SQLite; `SubagentPromptContext(has_todo_tool=False)` suppresses the section for a tool-denied caller. The guidance is deliberately strong ("ALWAYS use the `todo` tool ... not optional for multi-step tasks") and tells EXPLORE-mode children to track examined/remaining files and symbols. The live todo reminder itself remains main-only (`DynamicReminderMiddleware` / `PlanContinuationEnforcer` are not in the child profile). TaskFlow child task messages (dynamic, never the static prompt) also append an acceptance checklist plus the generic Edge-Case Audit block; the CompletionJudge prompt asks for targeted boundary evidence before accepting `done`.
- The spawn timeout is a SUBTREE budget: a descendant is capped by its parent's remaining wall clock, with a 1 s fail-fast floor. A depth ladder triples the default per level above the leaf. `sessions_yield` clamps its `timeout_seconds` to the current depth's child timeout and declares `skip_heartbeat: True` so a long legal wait is not killed by the stale-heartbeat timer.
- A parent ending non-OK cascade-kills live descendants; no live child may remain to occupy a SUBAGENT lane.
- Role containment only ever adds the READ-ONLY `explore` mode to an executor's allow-list; a write role can never reach a write role through two hops.
- `time.monotonic()` is process-relative: every persisted monotonic timestamp must be rebased on restore.
- Result caps are frozen on the run record at spawn; every downstream reader must use that value.
- Same-flow completion coalescing (`SUBAGENT_INFRA["completion_coalesce_enabled"]`): while another step in the run's TaskFlow is still `DISPATCHED`, the completion skips the EventBus dual-path and auto-turn and only enters the steering queue; the last completion wakes main once and its `before_model` drain injects every queued carrier. The sweeper fails dead `DISPATCHED` steps whose child is TERMINAL past `TASKFLOW_INFRA["dispatched_orphan_grace_s"]` (300 s) as `child_dead_after_grace`, and `pending_injections` keeps consumed tombstones bounded (oldest pruned past 500) so a duplicate cannot revive an already-drained run; rows carry `flow_id` and are purged when the plan/TaskFlow is removed, pruned, GC-failed, or the session is cleared.

## Onboarding — common pitfalls

Treating a restored `RUNNING` run as alive (it must terminalize as `TIMEOUT` with `process_restart`); skipping the undelivered sweep so a step stays `DISPATCHED`; killing an `INTERRUPTED` run without `release_child_session_state`; letting a slow effects worker with an old `generation` complete a newer pending row; assuming `flow_id` stamping survives a restart (it is memory-only).
