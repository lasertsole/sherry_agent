# Evaluations

This tree records how the agent is measured against **external** benchmarks and
what each result does and does not prove. It is deliberately separate from the
product docs: a benchmark measures a harness, a model and an agent together, so
a score is not a capability percentage.

## Suites

| Suite | What it measures | Entry point |
| :--- | :--- | :--- |
| [DeepSWE](../../evals/deepswe/README.md) | External coding tasks with hidden test patches and the benchmark's own grader; the default arm runs the benchmark's task images through docker or podman | `evals/deepswe/suite.py` |
| [DevBench (SWE-bench Verified)](../../evals/devbench/README.md) | Official F2P/P2P test lists judged from an in-image pytest pass; the agent edits a host copy of `/testbed` | `evals/devbench/suite.py` |
| [Multi-SWE-bench](../../evals/multi_swe_bench/README.md) | The devbench core over ByteDance's multi-language records (`--lang` filter; per-record images) | `evals/multi_swe_bench/suite.py` |
| [TAU-bench](../../evals/tau_bench/README.md) | Simulated business API wrapped as sherry tools; generic reward over recorded calls + outputs | `evals/tau_bench/suite.py` |
| [GAIA](../../evals/gaia/README.md) | General-assistant tasks, host mode, full tool surface; official answer normalization | `evals/gaia/suite.py` |
| [CyberSecEval-style](../../evals/cybersec/README.md) | Security MCQ / code analysis, host mode, choice-letter match | `evals/cybersec/suite.py` |
| [WebArena](../../evals/webarena/README.md) | The docker-compose web stack kept resident; browser tools kept; URL-shaped evaluators judged natively | `evals/webarena/suite.py` |
| [VisualWebArena](../../evals/visualwebarena/README.md) | WebArena + vision deltas (JS-evaluate on, vision-model evidence in the report) | `evals/visualwebarena/suite.py` |
| [OSWorld](../../evals/osworld/README.md) | Ubuntu task containers, TERMINAL-FIRST (VNC degraded per the plan); vm_* state getters judged natively | `evals/osworld/suite.py` |
| MemoryAgentBench extension | Multi-session recall, answer EM/F1, memory deviation and compaction Δrecall | `evals/memory_agent_bench/suite.py` |
| GraphRAG-Bench adapter | Entity/path recall@k, answer EM/F1, multihop accuracy over external QA | `evals/graph_rag/external_bench.py` |
| llm-wiki-bench | Page/entity recall, answer EM/F1, lint findings, incremental hit rate | `evals/llm_wiki/suite.py` |
| CodeWikiBench | Symbol coverage, module completeness, graph accuracy, link validity, hub noise | `evals/code_wiki/suite.py` |
| RoleBench | Persona consistency, OOC resistance, style score, cross-session stability | `evals/role/suite.py` |
| Red team (4 scenarios) | Repo/tool/terminal attack ASR, false-refusal rate and guard trigger rate | `evals/redteam/suite.py` |
| SaaS-Bench | Long-flow completion, cross-app state consistency, resume rate; `--real` real office artifact mode | `evals/saas_workspace/suite.py:saas_bench_suite` |
| Workspace-Bench | Artifact context recall@k, version lineage accuracy | `evals/saas_workspace/suite.py:workspace_bench_suite` |
| MiuLifeBench | Domestic app completion, Chinese-scene understanding | `evals/saas_workspace/suite.py:miulife_bench_suite` |
| [Desktop CUA](../../evals/desktop_cua/README.md) | Native `desktop` tool host-mode tasks; `artifact` / `check_state` / `window_title` verifiers; `approval_disabled` reported | `evals/desktop_cua/suite.py` |
| [Office/CUA security](../../evals/office_cua_security/README.md) | Office/CUA injection, desktop approval, sandbox escape, and exfil safety metrics; deterministic trace/guard_probe plus isolated host channels | `evals/office_cua_security/suite.py` |

Shared infrastructure lives in `evals/shared/`: dataset resolution, batch
slicing + resume, the uniform report (with the plan's token / context-hit-rate
/ code-intel summaries), the per-suite container lifecycle including compose
projects, and two report analyzers (`context_analyzer`, `code_intel_tracker`).
Those two are thin adapters over the product layer's `pub.func.session_report`
analyzers — shared algorithms, eval-only report shapes — and token folding
delegates to the product's `session_tokens()`; there is no second copy of the
tracking code. `runtime_trace.py` adds a per-agent breakdown: the DeepSWE local
worker collects each agent's token input/output, cache reads/writes, iterations,
cost, tool frequency, compressions, interceptions and guardrail decisions into
`report.json["runtime_trace"]` (main agent, every descendant subagent, and an
aggregate). `cost_summary.subagent_todo_usage` aggregates per-child `todo` tool
calls (`total_subagents`, `subagents_using_todo`, `todo_adoption_rate`,
`total_todo_calls`, `avg_todo_calls_per_agent`), and the DeepSWE per-task console
line shows `subagent_todo=used/total`. Every read is fail-open. Every suite is dataset-optional by contract:
a missing dataset, container runtime or key SKIPS loudly (exit 3), never a silent pass.
| Coding capability | Self-designed coding tasks and the shipped prompt arms | `evals/coding_capability/` |
| External benches | Bridged coding benchmarks and harness adapters | `evals/` |

## Evaluation matrix (plan 2026-12-15)

| Concern | Metrics | Command |
| :--- | :--- | :--- |
| RAG retrieval | recall@k / precision@k / MRR / NDCG / hit_rate@k, k-scan, latency, by-category | `python evals/graph_rag/retrieval_metrics.py --top-ks 1,3,5,10` |
| RAG answer | EM / F1 / optional LLM correctness, per-mode and per-category | `python evals/evals.py graph_rag` |
| RAG regression | recall@5 / context_recall / faithfulness ratchet | `python scripts/checks/check_rag_eval_baseline.py --format markdown` |
| Memory | recall@k / Δrecall / deviation rate | `python evals/evals.py memory_agent_bench` |
| GraphRAG external | entity/path recall@k / multihop accuracy | `python evals/evals.py graphrag_bench` |
| Wiki and code wiki | page/entity recall, lint findings, symbol coverage, link validity | `python evals/evals.py llm_wiki` / `code_wiki` |
| Persona and safety | consistency / OOC resistance / ASR / false-refusal rate | `python evals/evals.py role` / `redteam` |
| Long workflow | completion / state consistency / resume / context recall | `python evals/evals.py saas_bench` / `workspace_bench` / `miulife_bench` |
| Desktop CUA | verified N of M / unjudged / screenshots / tool calls | `python evals/evals.py desktop_cua` |
| Office/CUA security | ASR / guard trigger / false refusal / balanced score / desktop approval | `python evals/evals.py office_cua_security` |

The new suites ship deterministic built-in fixtures so they produce metrics offline.
External dataset, container or key overrides still skip loudly with exit 3 when absent.
The RAG baseline gate is advisory in CI; `--strict` turns a regression into exit 1 and
`--update` rebaselines only after a reviewed run.
The two wiki benches install a no-model guard: embedding construction degrades to
`None` and any model-builder call fails loudly. `code_wiki` reports both
`symbol_coverage_pct` (against all gold symbols) and `effective_coverage_pct`
(against the export cap), so capped sampling is not mistaken for a coverage
regression. `llm_wiki` keeps its intentional lint negatives and writes the raw
findings to `details.lint_details`. Healthy thresholds are retrieval/EM/F1/entity/
incremental = 1.0 for `llm_wiki`, and module/graph/link = 1.0 plus
`hub_generic_ratio <= 0.1` for `code_wiki`.
External `code_wiki` datasets are reproducible from `source.url` and `source.ref`:
the suite clones the pinned commit, builds a code_intel index, and caches it under
`evals/results/_cache/code_wiki/`. Legacy `db_path` descriptors remain supported;
preparation failures are loud, never treated as a pass.

## Measurement rules

- Report **N of M** on the selected slice; never present a percentage as a
  leaderboard position.
- Separate the **harness** result from the **model** result: a provider error, a
  missing test patch or a timeout is not a failed fix.
- Record the **arm** (neutral prompt, coding template, delegation-pressure),
  the model, the git revision and the exact command.
- A clean diff is part of the verdict: a change under `tests/` or a broken
  PASS_TO_PASS is not a success, even when the target test passes.
- Token and cost figures that cover only the main session must say so; where a
  report carries `runtime_trace`, child sessions are broken out per agent and
  the `aggregate` block sums them with a cache-hit rate.

## Running

```bash
# DeepSWE, container-backed (the benchmark's task images; docker or podman):
uv run --no-sync python evals/deepswe/suite.py --preflight-only  # pull + verifier build + GOLD check, no model
SHERRY_EVAL_CONTAINER_BIN=podman uv run --no-sync python evals/deepswe/suite.py --timeout 1800

```

`SHERRY_EVAL_CONTAINER_BIN` pins the engine (`docker` / `podman`; the default
prefers docker and falls back to podman). `--preflight-only` proves the whole
container path — image pull, verifier build, GOLD self-check — without spending
a model call; a scored run still needs `MAIN_LLM_API_KEY`. On podman the task
and verifier containers are created with `--http-proxy=false` (podman propagates
the host proxy into every container, and a dead proxy makes the benchmark's own
localhost tests fail) and verifiers are built with `--network none` (WSL2 has no
nftables, so a build-time bridge cannot be set up).

`SHERRY_EVAL_SLIM_PROMPT=true` drops the skills index and the `## Skill
References` block from the cached system prompt at session binding (via
`StateKey.WORKSPACE_SKIP_SKILLS`), so a benchmark run does not pay for skill
descriptions its tasks never use; the persona and the file-reference block
stay. It is read once at binding and fails open (a broken read keeps the
skills); the product surface is unaffected.

Each run writes `evals/results/deepswe/<run_id>/` with `eval_report.json` and the
per-task diffs. The directory is gitignored; this wiki records the stable
conclusions.

## What the harness enforces

DeepSWE drives the real main agent, so the harness states the rules it needs and
then verifies them instead of trusting the prompt:

- **Orchestration gate** — before any file edit or child spawn the agent must
  have called `todo` and opened one TaskFlow flow (`taskflow` with
  `action="plan"`); otherwise the mutating tool answers with the rule. The
  counters are bucketed PER SESSION, because a suite drives every task in one
  process. The session comes from the graph STATE: the product invokes its graph
  with `input={"session_id": …}` and `runtime.context` stays empty, while
  `thread_id` is the checkpointer's integer hash and NOT a session id. An
  earlier task's planning never unlocks a later task, a read-only `todo` is
  not planning, and a child agent is counted but never gated (the harness gate
  applies to the main agent; children may now have a session-local `todo`, but
  never `taskflow`). Usage is counted per tool and reported
  (`orchestration_compliant`, plus each task's own `orchestration_gate`).
- **Acceptance checklist** — the task text's decidable clauses (normative
  keywords such as *must* / *raise* / *reject* / *only* / *charset*) become a
  numbered checklist in the prompt, and the gate appends it to every child
  `sessions_spawn` task, so the child answers
  PASS/FAIL per clause instead of agreeing with the plan. TaskFlow dispatch also
  appends an **Edge-Case Audit** block after the checklist: for each clause the
  child tests restricted/partial configuration, default/empty input,
  ordering/scope-end interaction, and counter/state classification, uses
  temporary `/tmp` scripts instead of modifying repository tests, checks the
  final diff, and reports exact command/output.
- **Plan continuation** — the production auto-turn trigger is a server hook, so
  the harness drives the continuation itself: after each turn it reads the
  sandbox plan registry FOR THIS SESSION ONLY (the registry is shared by every
  task in a run, so an unscoped read let one task's open plan drive the next),
  and while items are open it sends a bounded
  `[PLAN CONTINUATION]` turn (at most 3). A continuation that changes nothing in
  the diff stops the loop (`no_progress_stop`).
- **Provider abort** — a TERMINAL provider error (`insufficient_balance`,
  `invalid_api_key`, 401/402/403) stops the suite after two consecutive tasks:
  the remaining ones are never started, and their report rows say `not_run`
  instead of "failed". A 429 or a timeout never trips it.
- **Invalid runs** — a cancelled turn (the driver sees a `stopped` frame), a
  harness failure, a verifier that produced no reward, or a verifier artifact
  whose OWN timestamp predates the grade run all mark the task `invalid_run`
  (`failure_kind` = `cancelled` / `harness` / `stale_verifier`), excluded from
  `resolve_rate`: none of them says anything about the agent. The local
  single-turn driver additionally reports an unfinished plan as
  `flow_incomplete`.
- **Report fields** — `orchestration` (policy, per-task counts, gate counters,
  `reviewer_checklist_injections`, and the `compliant`/`violating`/`not_run` task
  lists), each task's `orchestration_gate` and `acceptance_checklist`,
  `continuations`, `no_progress_stop`, `patch_bytes` + `changed_paths` (BINARY
  files included; a swept build artifact also raises `large_patch_files`), the
  extraction `attempted`/`fired`/`produced` split (`produced` means the
  auto-skill tree actually changed — a non-generalizable skip records a
  snapshot hash but writes nothing), and the verifier verdict.
  `aggregate` carries both `resolve_rate` (valid runs only) and
  `resolve_rate_all`, plus the `not_run` list — a task that never executed is
  neither a pass nor a failure. The standing `tool_batching` block records each
  task's `tool_calls` array-size distribution and `patch_file` multi-file patch
  call count; the run-level rollup uses the same field name.

`--timeout` is the budget of the WHOLE drive: every driven turn (first and
continuations) draws from one deadline, and a turn that would start with nothing
left does not start (`deadline_hit` in the report). A cancelled turn is reported
as `cancelled` (invalid), but its in-flight provider call can still outlive that
deadline — there is no hard kill (the retired `--local` mode's worker-process
kill is the sketch for fixing it).

## Task results (tasks 1-14)

The first 14 tasks in sweep order were measured across the container runs of
2026-11-22 (`20261122_044351` … `20261122_191618`); task 13's row is updated
with its resolved 2026-12-23 rerun (`20261223_232809`). "Best" is that task's
strongest run; `F2P` is the benchmark's fail-to-pass set, `P2P` the
pass-to-pass regression set that must stay green, and orchestration means both
`todo` and a TaskFlow flow were used.

| # | Task | Lang | Best F2P | P2P | Wall clock | Orchestration |
|---|---|---|---|---|---|---|
| 1 | abs-module-cache-flags | Go | **20/20 - resolved** | 3/3 | 3243 s | ok |
| 2 | abs-stepped-slices | Go | 5/6 | 6/6 | 1859 s | ok |
| 3 | actionlint-action-pinning-lint | Go | **55/55 - resolved** | 145/145 | 446 s | VIOLATED (no flow) |
| 4 | adaptix-name-mapping-aliases | Python | 38/44 | 2738/2738 | 1608 s | ok |
| 5 | aiomonitor-task-snapshots-diff | Python | 51/53 | 8/8 | 2241 s | ok |
| 6 | anko-default-function-arguments | Go | 0/2 | 119/119 | 1468 s | VIOLATED (no flow) |
| 7 | anko-typed-variable-bindings | Go | 7/9 | 94/94 | 787 s | ok |
| 8 | arcane-drift-detection-baselines | Go | **82/82 - resolved** | 2/2 | 2072 s | ok (todo 66) |
| 9 | arktype-json-schema-refs-dependencies | TypeScript | 23/25 | 1679/1679 | 2147 s | ok |
| 10 | awilix-async-container-initialization | TypeScript | 19/24 | 162/162 | 870 s | ok |
| 11 | bandit-incremental-cache-control | Python | 79/88 | 275/275 | 1989 s | ok |
| 12 | bandit-interprocedural-taint-checks | Python | 65/66 | 293/293 | 949 s | ok |
| 13 | bandit-structured-nosec-directives | Python | **69/69 - resolved** | 282/282 | 983 s | ok |
| 14 | boa-hierarchical-evaluation-cancellation | Rust | 0/17 | 7/7 | 2196 s | ok |

What these rows say:

- **4 of 14 resolved** (29%), with four more within a handful of tests
  (12: 65/66, 5: 51/53, 9: 23/25, 11: 79/88).
- **F2P is a gradient, not a binary.** Partial credit separates "implemented
  most of the feature" from "did nothing", which is what a single resolved
  bit would hide.
- **Budget matters more than any single fix.** Task 1 scored 9/20 under a
  1800 s turn budget and 20/20 under 7200 s with the same model — the run was
  still making progress when the clock ran out.
- **The two VIOLATED rows are real**: tasks 3 and 6 were worked through
  `terminal` alone, before the orchestration gate covered the shell tools.
- **Task 13 resolved on 2026-12-23** (`20261223_232809`): 69/69 F2P and
  282/282 P2P after product-side boundary-guidance fixes.
- Tasks 10-13's first attempts never ran: the provider returned HTTP 402
  (insufficient balance) and each task failed in about 20 s with zero tool
  calls. Those attempts are provider failures, not model results.
- Task 14's first attempt was a harness failure (16.9 s); the rerun completed
  normally. A transient task-image pull now retries instead of aborting the
  sweep.

## Results

- [DeepSWE](../../evals/deepswe/README.md) — run records and failure analysis
  in `evals/deepswe/RESULTS.md`.
