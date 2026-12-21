# Middleware & Agent Core

Part of [AGENTS.md](../AGENTS.md) index.

Chain order, the middleware spec table and the cross-cutting model/execution mechanisms (retry, plan mode, tool-node safety).

## Architecture

Subagent system: [AGENTS/subagent.md](subagent.md). Completion gates / TaskFlow state guards: [AGENTS/taskflow.md](taskflow.md).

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
  │     whose graph is still suspended lives in `server/service/interrupt/boot_recovery.py`,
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
  │    → MessagePersistence → LLMRetry → Summarization → InvalidToolCallRepair → PlanContinuationEnforcer(E3; gates the plan = todos + open TaskFlow flows; delivered through the auto-turn trigger, which DEFERS past the ending turn's own `ws_task`/`answering` busy signals — up to `TODOLIST_INFRA["continuation_self_idle_wait_s"]` (30 s) — because the enforcer's hook runs while that stream is still draining; a directive still refused at the cap means a real user turn took over and is dropped. The client cannot stream that turn (it sends no `turn_started`), so `use-chat-stream.ts` refetches the newest turn page on its `done` — without that, the continuation ran but stayed invisible until a manual reload. The gate is BOUNDED by a consecutive-continuation ceiling: `mark_injected` counts every CONFIRMED delivery (a `busy`/`already_pending` answer from the trigger counts as none and is retried next turn end, except that a continuation fired from inside a running auto-turn chains behind that in-flight task via `_AUTO_TURN_CTX`), and at `TODOLIST_INFRA["max_continuation_turns"]` (15) the gate delivers one final `[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]` directive and latches the session silent until a turn it did NOT inject — a real user message, or a subagent completion — resets the counter and the latch)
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
  │     chain also has `LLMRetryMiddleware` with no fallback chain, so the resend
  │     re-calls the child's model directly),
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
  │     When every tool call of a pass is blocked/denied (no revised call left),
  │     HITL's after_model returns the refusal ToolMessages plus `jump_to="model"`
  │     (`@hook_config(can_jump_to=["model"])`) so the model gets a recovery call
  │     instead of the graph ending.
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

## Onboarding — public interface

`agent/middlewares/__init__.py` re-exports the middleware classes plus the hook
mixins (`BeforeAgentHooksMixin`, `AfterAgentHooksMixin`), `require_session_id`
and `args_hash`, and the scaffolding guards (`validate_required_middleware`,
`MAIN_REQUIRED_CLASSES`, `SUBAGENT_REQUIRED_CLASSES`). `specs.py` owns the single
declarative table `MIDDLEWARE_SPECS`; `build_main_middlewares()` /
`build_child_middlewares()` are the only chain builders and `catalog.main_middleware_order`
is derived. Chain assembly happens in `agent/core.py::_build_middlewares` and
`agent/tools/subagent/spawn/child_agent_factory.py::_build_child_middlewares` —
callers should not import a middleware's private submodule. Graph-wide wrappers
are applied through `agent/wrapper/registry.py::apply_graph_wrappers(inner)`.

## Onboarding — internal architecture

Six functional groups concatenate into `MIDDLEWARE_SPECS`; each `MiddlewareSpec`
carries one binding per profile (position + builder), a `required_in` safety
baseline, and where the profiles differ a child replacement class
(`TokenBudget` → `ChildTokenBudget`). Import-time `_validate_table()` enforces
unique contiguous positions per profile and that every required member has a
binding. The order is load-bearing: `after_model` nodes run in REVERSE
registration order and `wrap_model_call` layers outermost-first, so moving one
row silently changes semantics. `agent/safe_tool_node.py::SafeToolNode` is
patched into the LangGraph ToolNode factory at `agent/core.py` import and
schedules a model's tool batch by resource (`agent/tools/parallel_safety.py`),
not blindly in parallel.

## Onboarding — invariants

- One row per middleware in `specs.py`; the builders, scaffolding required
  sets and `catalog.MIDDLEWARE_ORDER` are DERIVED and must never be edited as a
  second source.
- `required_in` is the safety baseline; demoting an entry needs a recorded
  reason and an update to the non-required test.
- `ExecutionAdvisorGate` is MAIN-only at build time and re-checks at runtime
  (rejecting `:subagent:` / `:swarm:` sessions).
- `LLM_CLIENT_DEFAULTS["*_max_retries"]` is 0: `LLMRetryMiddleware` is the
  single retry budget, so the provider SDK must not add a hidden second one.
- Only tools with explicit `concurrent_safe` metadata may run in parallel;
  unknown metadata defaults to unsafe, and `idempotent` is NOT a concurrency
  signal (`memory` is idempotent but writes session state).
- Plan mode's read-only face is `PlanModeToolGate`; `sessions_spawn` is
  deliberately absent from the whitelist because a child has its own state.
- A headless turn has no operator (`resolve_turn_operator` returns None), so
  approval gates must auto-deny rather than suspend.

## Onboarding — common pitfalls

Editing `catalog.MIDDLEWARE_ORDER` or `_MAIN_REQUIRED` instead of the spec row;
adding a `wrap_model_call` middleware without accounting for outermost-first /
reverse-after_model ordering; treating `idempotent` metadata as concurrency-safe;
rebuilding live reminders into the cached system prompt (they freeze until the
next rebuild); assuming a short user request is always a task (TaskIntent is
rules-only and fails open to "not a task").
