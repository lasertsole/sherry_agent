# DeepSWE

DeepSWE is an external coding benchmark: each task pins a repository commit,
ships a hidden test patch, and grades the agent's diff with its own
`tests/grader.py`. The suite uses the benchmark's Docker images and a separate
verifier image.

> The Docker-free host mode (`--local`, `evals/deepswe/local.py`) was removed on
> 2026-11-22 once the container path was proven on podman (GOLD 113/113, scored
> runs). Its results remain in [RESULTS.md](RESULTS.md); the worker-process
> hard-timeout scheme it used (`agent_worker.py`) lives in git history and is
> the sketch for the container mode's own hard kill (record bug #10).

## Commands

```bash
# Container-backed (official harness shape; docker or podman + MAIN_LLM_API_KEY)
uv run python evals/deepswe/suite.py --dry-run                 # dataset/task validation only
uv run python evals/deepswe/suite.py --preflight-only          # pull + verifier build + GOLD check, no model
SHERRY_EVAL_CONTAINER_BIN=podman uv run python evals/deepswe/suite.py --timeout 1800
uv run python evals/deepswe/suite.py --all --n-tasks 5 --keep-workdirs
```

## Layered regression

The 117-task benchmark is split into a 12-task **L1** regression set and the
remaining 105 tasks (**L2**). L1 covers all five languages, mixes baselined
with previously untested tasks, and is the only set that can opt into
experience extraction:

```bash
# L1 (~5h): rerun after each change; --experience-extraction is L1-only
SHERRY_EVAL_CONTAINER_BIN=podman uv run --no-sync python evals/deepswe/suite.py \
  --experience-extraction --timeout 3600

# L2 (105 tasks, ~53h): run only after L1 passes; no extraction override
SHERRY_EVAL_CONTAINER_BIN=podman uv run --no-sync python evals/deepswe/suite.py \
  --timeout 3600
```

The L1 IDs are defined as `L1_TASK_IDS` in
[`suite.py`](suite.py) (`actionlint-action-pinning-lint`,
`bandit-interprocedural-taint-checks`, `arktype-json-schema-refs-dependencies`,
`aiomonitor-task-snapshots-diff`, `abs-module-cache-flags`,
`bandit-incremental-cache-control`, `koota-entity-snapshot-rollback`,
`returns-validated-error-accumulation`, `langchain-request-coalescing`,
`happy-dom-abort-pending-body-reads`, `csstree-shorthand-expansion-compression`,
`pest-character-class-coalescing`). Selecting `L1_TASK_IDS` explicitly with the
flag is equivalent to the short command above. Passing the flag with no L1 task
selected is a usage error; non-L1 tasks in a mixed selection are left on the
historical arm.

Each result records `experience_extraction` (`enabled`, `forced`, `fired`,
`snapshot_hash`) and the report has an `experience_extraction` summary. For L1
tasks with `--experience-extraction`, the eval harness forces the product's
skill-review pass after the run instead of relying on the plan-completion hook,
so the same L1 run can measure both regression and whether extraction actually
produced output.

Task checkouts are staged under the OS temp dir
(`<temp>/sherry_evals/deepswe-work/<run_id>`, override with
`SHERRY_EVAL_WORK_ROOT`) — never inside the product checkout, whose self-path
guard refuses the agent's writes.

`SHERRY_EVAL_CONTAINER_BIN` pins the engine (`docker` / `podman`; the default
prefers docker). The container arm creates the task and verifier containers with
`--http-proxy=false` on podman — podman propagates the host proxy into every
container, and a stale proxy breaks the benchmark's own localhost tests — and
builds verifiers with `--network none` (WSL2 has no nftables).

## What the harness enforces

The agent runs for real, so the harness states its rules and then verifies them:

- `todo` plus one TaskFlow flow (`taskflow(action="plan")`) must exist
  before any file edit or child spawn; the mutating tools answer with the rule
  until they do, and per-tool usage is reported (`orchestration_compliant`). The
  counters are bucketed PER SESSION — one suite drives every task in one
  process, so an earlier task's planning never unlocks a later task — and a
  read-only `todo` is not planning. A child agent is counted but never
  gated (the gate applies to the main agent; a child may now have a session-local
  `todo`, but never `taskflow`). Each task's own numbers land in
  `orchestration_gate`; `orchestration.gate` is the run-wide total.
- The task text's decidable clauses become a numbered acceptance checklist in
  the prompt, and the gate appends it to every child `sessions_spawn` task,
  so the verdict is per clause.
- The production auto-turn trigger is a server hook; the harness drives plan
  continuation itself (up to 3 turns) and stops as soon as a continuation
  changes nothing (`no_progress_stop`). The reader is scoped to the task's OWN
  session: the plan registry is shared by every task in a run, so an unscoped
  read let one task's unfinished plan drive the next one.
- `--timeout` is the budget of the WHOLE drive: every driven turn (first or
  continuation) draws from one deadline, a turn that would start with nothing
  left does not start, and the report carries `budget_s`/`deadline_hit`.
- `python_repl` (which the host tool would run OUTSIDE the task container) is
  replaced by a container-backed one whenever the image ships Python; the probe
  runs once per task, and images without an interpreter keep the tool absent.
  This matters on tasks whose fastest experiment path is a Python snippet:
  without it a measured run used `write_file` + `python scratch.py` as its REPL
  (89 rewrites of one scratch file, 2850 s, 558 tool calls).
- A terminal provider error (`insufficient_balance`, `invalid_api_key`,
  401/402/403) stops the suite after TWO consecutive tasks: the remaining ones
  are never started and are reported as `not_run` (a 429 or a timeout never
  trips this). `aggregate` then carries `attempted`/`not_run` and
  `resolve_rate_all` beside the valid-run `resolve_rate`.
- `exploration` is a standing per-task metric over the MAIN agent and every
  descendant run: `aggregate.exploration_rate` (read-only investigation calls /
  all tool calls), `exploration_share` (excluding orchestration), `first_edit`
  (`exploration_before`, `calls_before`), per-agent `main`/`subagents` and
  `by_tool`. Source is `tool_node_ledger`: the `TOOL_CALL_OBSERVED` hook on
  SafeToolNode sees main, step children, nested children and forks — child tool
  calls never reach the trajectory ledger (they bypass the WS stream). Shell
  calls are classified per command segment (edit > verification > exploration >
  other). `source: "trajectory_main_only"` + `partial: true` means the observer
  was unavailable and only the main session's trajectory could be read.
- `tool_batching` is a standing per-task metric over the same main + descendant
  scope: `batching.by_size` (the size distribution of each `AIMessage.tool_calls`
  array), `batching.multi_tool_batch_rate` and `batching.max_batch_size` measure
  the tool concurrency offered by the model, while
  `multi_file_patch.multi_file_patch_calls` counts `patch_file` calls whose
  patch document touches 2+ distinct files (`patch_mode_calls` counts every
  non-empty `args.patch`, including single-file patch mode; `str_replace_calls`
  counts the `file_path`/`old_string`/`new_string` mode). Batch sizes come
  from `TOOL_BATCH_OBSERVED` at the model-response seam (the innermost
  `wrap_model_call`; LangGraph 1.3 fans each call out via `Send`, so ToolNode
  cannot see the batch) — the per-call ledger cannot reconstruct the grouping —
  while multi-file patch
  comes from the existing `TOOL_CALL_OBSERVED` ledger. `parallel_execution`
  complements the offered batch sizes with observed wall-clock overlap
  (`calls`, `parallel_calls`, `max_concurrency`, `parallel_clusters`,
  `concurrency_factor`, with `main`/`subagents` scopes) derived from each
  call's completion `ts` and `duration_ms`. A missing or empty ledger
  reports `available: false` instead of a fabricated zero. Both the per-task
  `tool_batching` block and the run-level `tool_batching` rollup are written to
  `eval_report.json`.
- `diagnostics` is the consolidated per-task report: `turns` (main/subagent model
  calls from the IterationBudget observer, continuations, tool calls), `tools`
  (the exploration classification), `search` (rg / non-pipe grep / pipe grep /
  `search_files` / grep blocks / rg share), `gates` (orchestration counters +
  every `gate` trajectory event with attempts/passed/failed and reasons +
  completion-judge verdicts from the registry), and `experience` (skills
  available/loaded/produced + outcome; PTC compile/prefill events; LDW replay
  events with `disabled`/`below_min_replays`/`ok`/`degraded` status), and
  `join_handoff` (Phase-1 join handoff observations: per join step
  `upstream_chars`/`upstream_tokens`, `deps_with_results`/`deps_missing_results`,
  whether the handoff was applied, the mapped child session's pre-edit
  exploration calls, and the child's first-turn input/cache-hit/cache-miss/
  output tokens; zero/empty when no join was dispatched). Gate, experience, and
  join-handoff events are emitted by the product through
  `record_gate_event`/`record_experience_event`/`record_trajectory_event` and
  captured even outside a turn scope by the eval event ledger. `limits` names
  what could not be observed (PTC disabled, LDW threshold not reached, no
  ledger).
- Prompt-cache health is a standing per-task metric (`cache_health`). It reads
  the sandbox MesMemory store and separates *dilution* (a large appended block
  lowered `cache_read/input` while the cached prefix stayed intact) from
  *prefix breaks* (`cache_read_tokens` below 85% of the previous prompt), then
  attributes each break to compression / an injection turn / unexplained.
  Compression is the designed cause, so only `non_compression_breaks` counts as
  a regression. A *cliff* is a non-compression prefix break whose hit-rate drop
  exceeds 10 percentage points; health is analyzed separately for the main agent
  and each descendant subagent (`cache_health_by_agent`), and the run-wide
  `cache_cliff_events` / `cache_cliff_count` / `cache_cliff_by_agent` report
  fields plus the console line carry the flagged cliffs.
- The report also carries the shared `token_summary` and `context_summary`
  blocks (`evals/shared/score_reporter.py`) alongside DeepSWE's richer
  `cost_summary`: `token_summary` is the main-session token total and
  `context_summary` summarizes any per-task `context` hit-rate records; full
  main + subagent cost attribution lives in `cost_summary`.
- Experience extraction is ON for every task by default
  (`--no-experience-extraction` opts out). `experience_extraction.outcome`
  records what happened: `produced`, `no_op`, `skipped_non_generalizable`,
  `no_plan_context`, `cooldown` or `failed`; `produced_paths` lists the skill
  files that changed (usage-sidecar churn is excluded).
- `--skill-eval` runs a per-task A/B: baseline -> forced extraction -> a second
  run of the SAME task whose session selection names the extracted skills. The
  report's `skill_eval` block carries the auxiliary-judge accuracy scores
  (`skill_created`/`grounded_in_run`/`reusable`/`quality`), whether the reuse
  session's prompt actually indexed the skill (`skill_loaded`), and the deltas
  (`turns_saved` = baseline AI calls - reuse AI calls, `tool_calls_saved`,
  `duration_saved`, `f2p_passed_delta`, `exploration_rate_delta`, and each
  arm's `exploration_calls`/`exploration_rate`). Turns are MAIN-session model
  calls; subagent tool calls are covered by `exploration`, not by the turn
  count. This doubles a task's runtime.
- `--experience-root <dir>` makes the EXPERIENCE arm persist across runs:
  `<dir>/skills` (learned skills, PTC and LDW scripts), `<dir>/knowledge/plans`
  (LDW replay counters and plan knowledge) and `<dir>/workflow_runs.db` (the LDW
  journal). Repeated runs of the same plan then reach LDW's `min_replays`.
  `--skill-eval` also pins `PTC["ptc_prefill_enabled"]=True` for that arm so PTC
  compile/prefill has data (restored afterwards); normal runs report it disabled.
- `--skills-root <dir>` points the sandbox's readable+writable skill tree at a
  shared directory (`<dir>/auto/...`), so a later invocation sees the skills an
  earlier one extracted. Without it each run is isolated under
  `<results>/sandbox/skills`. For a cross-run check: run once with
  `--skills-root X --skill-eval`, then again with the same `X` plus
  `--no-experience-extraction` (warm start) and compare the baseline metrics and
  `skills_before`.

## Verified locally (2026-11-01)

- GOLD self-check, both default tasks: `httpx-streaming-json-iteration`
  1404/1404 P2P + 108/108 F2P; `cattrs-partial-structuring-recovery` 7/7 P2P +
  69/69 F2P.

Failure records are kept in [RESULTS.md](RESULTS.md) (the retired local mode's
runs and the container runs are all there).
