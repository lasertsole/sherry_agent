# 🚦 Judgement Gates — Who Decides a Step or a Flow Is Done

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> Part of [Long-Running Tasks](../README.md): every gate between "a result came back" and "this step / flow is done" — the caller's declared outcome, the Tier 1 schema gate, the failure classifier, the CompletionJudge (the unified gate that replaced the retired step judge), and `taskflow(action="finish")`'s dag_completeness / unresolved_steps / evidence_reconciliation / evidence_reconciliation Phase 2 — plus the precedence between them.

A claim is not a fact. A child subagent says "done"; the engine has to decide whether that means anything. Two levels of decision, one per boundary:

| Level | Question | Gates |
| :--- | :--- | :--- |
| **Step** (`taskflow(action="resume")`) | Did this result satisfy what the caller asked for? | declared `step_outcome` → Tier 1 schema → failure classifier → Tier 2 CompletionJudge |
| **Flow** (`taskflow(action="finish")`) | Is this DAG actually finished? | A DAG completeness → B unresolved steps → C evidence → E goal judge |

**Source of truth:** `agent/tools/taskflow/tools/taskflow_resume.py`, `agent/tools/taskflow/tools/taskflow_finish.py`, `agent/tools/taskflow/tools/_retry.py`, `agent/tools/subagent/spawn/completion_judge.py`, `agent/tools/taskflow/evidence_collector.py`, `config/features/agent_side/completion_judge.py`, `config/features/agent_side/evidence_reconciliation.py`. Every constant, verdict and rejection text below was verified against that code.

## Precedence (the one rule to remember)

**A caller-declared outcome outranks every gate; nothing else short-circuits anything.** `step_outcome` is how the caller states how the run ended — `failure` marks the step `failed` and skips the judge entirely, `skipped` marks it `skipped` (its dependents cascade to `skipped`), and `success` / `partial` are recorded on the result while the gates still run. An unknown value is rejected before any state change. Everything below applies when the caller declared nothing.

## Step level (`taskflow(action="resume")`)

### 0. Failure detection — is this a failure at all?

Tier 1 schema validation runs **first** (see below) and produces `schema_validated`. That result is one of two signals the failure classifier consumes — the other is the result text:

- **The structure.** `schema_validated=false` (Tier 1's output) is a failure text classification cannot see, and it re-dispatches here — **before** any judge call, so a broken shape never spends judge tokens.
- **The result text.** `classify_failure` (`_retry.py`) is a lowercased substring scan over a pattern table, with the negated phrasings pre-stripped (`cannot connect` must not read as a connection failure). A failure phrased outside the table is not caught — the classifier is a heuristic, not a verdict.

A step carrying a `retry_policy` re-dispatches a classified failure onto a replacement child instead of settling it, while the policy's budget lasts. `taskflow(action="wait_all")` cannot classify a dead child that returned no text, so it always consumes retry budget while one remains. No policy configured = the failure is recorded and the step settles (`failed` unless the caller said otherwise).

### Tier 1 — structure (free)

When the step declares `response_schema`, the result is parsed (`structured_result` when the caller passed one, else the result text) and validated against that schema (`validate_structured_output`):

- **A miss** is recorded as `schema_validated=false` with its error and is treated as a failure with the retry type `schema_error` — it never spends a judge call, and an unretried miss marks the step `failed`.
- **The miss teaches the retry.** A schema failure short-circuits BEFORE the judge, so `judge_feedback` is empty; the replacement child's task therefore carries the validator's own message (`Your previous output failed schema validation: <field path, expected/got>.`) as its `## Previous Attempt Feedback`, and the child inherits the step's full spawn contract (`response_schema` → its structured-output requirement, functional role, model override, run timeout) — a retry that could not see the schema or the reason could only guess.
- **The shape is also enforced at generation time.** When a step declares `response_schema`, the child agent is built with the **merged envelope** (`inject_handoff_and_result_into_schema`: the business schema plus `status`/`summary`/`details`/`errors`/`next_steps` and the `handoff` sub-object) as LangChain's `response_format` (a raw schema resolves to `AutoStrategy`: provider-native structured output where supported, else a structured-output tool call). A child without a business schema gets the unified `MERGED_SCHEMA` (`status`/`summary`/`handoff` required). `StructuredOutputInjectMiddleware` keeps the merged envelope on every child model call and preserves the declared strategy identity; the schema prompt rides at the end of the step's task HumanMessage (not the system prompt), and this Tier-1 check stays as the second net — a provider edge case or a model that never calls the structured-output tool still gets caught here. The lifecycle validates the merged envelope, strips `handoff` and wrapper fields not declared by the original business schema (keeping pure business JSON for resume), stores the normalized handoff on `run.completion.handoff`, and accepts a legacy business-only JSON. `sessions_spawn` exposes the same `output_schema` field, so a tool-driven child can be constrained the same way. A rejected structured-output request DEGRADES instead of failing: level 0 (default) hands the merged schema to LangChain; a 400 naming the strategy escalates to level 1 (the child sends `response_format={"type":"json_object"}` itself, keeps the schema in its task message, and the result is validated locally); a further error escalates to level 2 (level 1 plus thinking OFF). The rung is persisted per `(provider, model)` in `src/data/subagent_model_caps.json` with a re-probe clock: it decays one rung after 24 h → 48 h → 7 d, a successful spawn commits the decayed rung, and transient 429/rate-limit/timeout/connection errors never degrade a model. Menu → System Config → Model Config lists and clears the labels.
- **A pass** stores `structured_result` + `schema_validated=true` and continues to Tier 2. Structure alone never proves the content is right — that is the whole reason the second tier exists.

### Tier 2 — CompletionJudge (unified completion gate)

CompletionJudge is now the single completion gate for every subagent; the old `judge_step_result` / `step_judge.py` step-level LLM is gone. It first runs deterministic handoff fact checks (`evidence_collector.py::verify_step_evidence` — declared files against shadow-git dirty paths, declared data sources against trajectory tool calls, `failed_branches` against trajectory tool args, `expected_evidence_chain` coverage, and `allowed_paths` edit bounds / unexpected side effects including terminal writes outside `project_root`). Only explicit contradictions are hard failures; failed-branch and unexpected-impact signals are advisory for the judge. A hard factual contradiction returns `FAILED` with feedback **without calling the LLM**. Otherwise an auxiliary LLM at temperature 0 reviews the result — the validated `structured_result` when there is one, else the result text — and returns a semantic verdict (`done` / `continue`; the prompt forbids `failed`, and a model that emits it is defensively coerced to `done`). The `CONTINUE` rule also requires targeted evidence for an explicit boundary — restricted/partial enabled configuration, ordering or scope-end interaction, specific-vs-blanket precedence or counter/state classification, or default/empty/fallback input; ordinary tasks are not continued merely for lacking extra tests. For a criteria-bearing step, `taskflow(action="resume")` reads `run.completion.judge_verdict` / `judge_feedback`:

| Verdict | Effect |
| :--- | :--- |
| **`done`** | the step is marked `done` and its dependents unlock |
| **`failed`** | the step is re-dispatched through the shared `_retry` seam with the judge's `judge_feedback` appended as `## Previous Attempt Feedback` (`with_judge_feedback`), while its `retry_count` is below `COMPLETION_JUDGE["max_retries"]` (default 2); an exhausted budget marks the step `blocked` |
| **`continue` / `drifted` / missing** | follows `COMPLETION_JUDGE["on_judge_error"]` (`block` by default; `pass` is the legacy fail-open) — a blocked step records the judge's reason for the caller to fix, cancel that branch, or replan |

Details that change behaviour:

- **Deterministic checks come first.** `verify_step_evidence` checks handoff-declared files against shadow-git dirty paths, declared data sources against trajectory tool calls, `failed_branches` against trajectory tool args, `expected_evidence_chain` coverage, and `allowed_paths` edit bounds / unexpected side effects including terminal writes outside `project_root`; these are facts, not model opinions. The `1b_failed_branches` / `external_write` findings stay advisory and never enter `hard_failures`. CompletionJudge does **not** consume the evidence ledger — that human-readable trail is reserved for Gate C's reconciliation (see [Evidence Ledger](../gates/evidence-ledger/README.md)).
- **Fail-open on model error only.** A model error or an unparseable response degrades to `done` inside the judge. At the step gate a missing / `continue` / `drifted` verdict follows `COMPLETION_JUDGE["on_judge_error"]` (`block` by default); only a deterministic hard contradiction yields `failed`.
- **Settled steps only.** The gate verdict is consumed when the step is actually settled (`redispatched_key is None`); a step re-dispatched under the retry policy keeps its criteria stored and is judged on the eventual resume.
- **Passing `validation_criteria` to `taskflow(action="resume")` overrides** the stored value for that call — e.g. to tighten or correct it based on what the child actually did.
- **Result-text budget.** `COMPLETION_JUDGE["max_result_chars"]` (8000) bounds what the judge prompt sees.

### Then: `done` means "the configured gates passed"

A step's `done` never means "the work is right" by itself. With **no** expectation configured (`response_schema`, `judge_criteria` / `validation_criteria`, `retry_policy`) it degrades to the older meaning — "a result was injected" — so a child that reported an error can still land `done` and unlock successors. Declare an expectation (a `response_schema` is validated for free, before any judge call) or report `step_outcome="failure"` and the closure catches it: `failed` / `skipped` / `cancelled` are real step statuses, a failure never unlocks its dependents, and `taskflow(action="finish")` refuses to complete over an unresolved step. A goal-loop budget exhaustion reports `step_outcome="blocked"` instead: the step keeps its partial result and its dependents stay blocked, so the agent can retry, replan, or cancel.

## Flow level (`taskflow(action="finish")`)

`taskflow(action="finish")` gates the DONE transition on four checks, in order:

| Gate | Checks | Reject reason |
| :--- | :--- | :--- |
| **A — DAG completeness** | every step is `done` or `blocked` | `step(s) not done/blocked` |
| **B — no unresolved steps** | no step is `failed`, `skipped`, `cancelled` or `blocked` | the offending steps by id, each with its recorded reason |
| **C — evidence** | the flow's evidence carries no `FAIL`, no `[broken]` and no `[stale]` row (see [Evidence Ledger](../gates/evidence-ledger/README.md)) | `failing verification evidence` / `confirmed regression` / `stale evidence` |
| **E — goal judge** | a bounded read-only light fork checks whether the collected results satisfy the flow's `description` | a rejection that names `taskflow(action="replan")` |

`evidence_reconciliation Phase 2` and the regression replay are **fail-open**: a fork/model error, an unparseable verdict or a missing explicit verdict passes rather than blocking a finish. Phase 2 inherits the caller's system prompt with a fixed verification appendix (a dedicated fallback prompt is used when the caller prompt cannot be resolved) and accepts either `{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` or the legacy `GOAL_MET:` / `GOAL_NOT_MET:` line; `EVIDENCE_RECONCILIATION["fork_max_turns"]` (10) bounds the fork. `evidence_reconciliation`'s evidence READ is different : an unreadable collector is recorded in the flow state as `evidence_unavailable` and REJECTS the finish, so an unverifiable completion cannot slip through; a genuinely EMPTY ledger still passes. `evidence_reconciliation Phase 2` runs only for a flow with a `description` and at least `EVIDENCE_RECONCILIATION["min_steps"]` (3) steps — a one- or two-step flow is already covered by the child-level [completion judge](../../subagent/README.md), and a second verdict on the same work is that overlap; `EVIDENCE_RECONCILIATION["enabled"]` is its master switch and `EVIDENCE_RECONCILIATION["max_result_chars"]` (4000) bounds each result handed to it.

## Neighbouring gates (other pages, same idea)

This page owns the TaskFlow gates. The same "a claim is not a fact" rule recurs elsewhere, documented where it lives:

- **[Evidence Ledger](../gates/evidence-ledger/README.md)** — the recorded verification trail; its summary is `evidence_reconciliation`'s input. CompletionJudge does not consume it — its deterministic checks run through `verify_step_evidence` instead.
- **[Subagent completion gates](../../subagent/README.md)** — the per-child layers: the CompletionJudge goal loop (DONE / CONTINUE, bounded by `COMPLETION_JUDGE["goal_max_turns"]`, with the first call skipped when the child's ledger already shows a passing non-stale row) and the completion-drain programmatic gate (`SubagentCompletionDrainMiddleware`, parent-side).
- **[TodoList Enforcement](../todolist/enforcement/README.md)** — the plan side: the E1–E7 enforcement layers, including the turn-end continuation gate and its budget.
- **Loop prevention** — [wiki/loop-prevention](../../loop-prevention/README.md) collects the guards' altitude matrix (turn / step / subagent / pipeline) with the fail-open policy per layer.

## Configuration

| Knob | Default | Effect |
| :--- | :--- | :--- |
| `COMPLETION_JUDGE["max_retries"]` | 2 | `failed` verdicts retried by TaskFlow resume before the step is blocked |
| `COMPLETION_JUDGE["max_result_chars"]` | 8000 | result-text window in the judge prompt |
| `COMPLETION_JUDGE["on_judge_error"]` | `block` | how resume treats a missing / `continue` / `drifted` verdict (`pass` = legacy fail-open) |
| `EVIDENCE_RECONCILIATION["enabled"]` | True | master switch for evidence_reconciliation Phase 2 |
| `EVIDENCE_RECONCILIATION["min_steps"]` | 3 | smallest flow evidence_reconciliation Phase 2 runs for |
| `EVIDENCE_RECONCILIATION["max_result_chars"]` | 4000 | per-result window in the goal judge's prompt |
| `EVIDENCE_RECONCILIATION["fork_max_turns"]` | 10 | iteration ceiling of the read-only light fork |

## Testing

`tests/agent/tools/taskflow/` pins the layer: `test_validation.py` (criteria storage, verdicts, override, fail-open), `test_evidence_collector.py` (deterministic handoff / data-source / coverage / boundary checks), `test_completion_judge.py` (verdict parsing, hard-contradiction FAILED, prompt assembly), `test_resume_with_judge.py` (resume + judge: done / failed, retry-feedback injection, budget exhaustion), `test_finish_gate.py` (gates dag_completeness / unresolved_steps / evidence_reconciliation), `test_retry_policy.py` (classification + re-dispatch), `test_expectation_closure.py` (the expectation→actual closure rules) and `test_chain_smoke.py` (judge → retry feedback → goal loop → finish gate against a stub auxiliary LLM).
