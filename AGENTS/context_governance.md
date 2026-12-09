# Context Governance

Part of [AGENTS.md](../AGENTS.md) index.

Eviction, compression, prompt caching and token budgets.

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

## Session Token Budget (`agent/middlewares/token_budget/`)

A session can carry two optional SESSION caps — a token CAP
(`StateKey.TOKEN_BUDGET_CAP`) and a USD cap (`StateKey.TOKEN_BUDGET_USD_CAP`) —
plus a per-turn token cap; all are set through `PUT /sessions/budget`. A cap is
optional and absent by default, so the middleware is a pure pass-through until
someone sets one. `TokenBudget` sits beside `IterationBudget` in the main chain
(always on, not gateable): `wrap_model_call` / `awrap_model_call` check BOTH
session caps and, once `TOKEN_BUDGET_USED >= cap` OR `TOKEN_BUDGET_COST >= usd_cap`,
return a terminal `AIMessage` WITHOUT calling the provider (the turn ends with a
summary request); whichever cap is reached first wins. After a normal response
it accumulates the provider-reported `usage_metadata` into `TOKEN_BUDGET_USED`
(exact) and `TOKEN_BUDGET_COST` (estimated USD), dual-written to the mem + DB
registers so a restart does not lose the counters. The USD cap is a TWO-level
opt-in: the app-level master switch `TOKEN_BUDGET_USD_ENABLED` (`sherry.jsonc`,
default `false`) must be turned on in the UI (Menu → System Config → App Config)
and the backend restarted, AND a session USD cap must be set. With the switch OFF
`effective_usd_cap()` returns `0` and every USD check is a pass-through regardless
of any stored session cap. When tripped it latches `TOKEN_BUDGET_USD_LIMITED`.
Both caps' park twins (`TOKEN_BUDGET_CAP_PENDING`, `TOKEN_BUDGET_USD_CAP_PENDING`)
use the same busy → park / turn-end promote rule as the thinking/model controls;
`POST /sessions/budget/reset` clears USED/COST/LIMITED (token and USD) and the
per-turn counters but keeps all caps. The UI is a SESSION-scoped right-sidebar tab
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
limited, pending, usd_cap, session_usd_cap, usd_limited, usd_pending,
usd_warn_threshold}` so the panel can say where each cap comes from. The response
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
(`config/features/infra_side/model_pricing.py::resolve_model_pricing`). By
default the cap uses tokens only and the cost is an estimate for display. The
USD dimension is **OFF by default** and needs TWO opt-ins: the app-level master
switch `TOKEN_BUDGET_USD_ENABLED` in `sherry.jsonc` (System Config → App Config,
then restart — `usd_cap_enabled()` in core caches it per process) AND a session
cap `TOKEN_BUDGET_USD_CAP`. With the switch off, `effective_usd_cap()` returns 0
so every USD check is a pass-through; `session_usd_cap` still reports the stored
value so it survives a switch-off/on. Only with both on does the estimate drive a
hard fence. `ChildTokenBudget` attributes a child's cost to the ROOT parent, so
nested subagents are covered by the parent's USD cap. A `budget_warning` event
fires once per dimension at `MODEL_PRICING["budget_warn_threshold"]` (0.80) and
a `budget_limited` event fires once when a cap is first reached; both are
best-effort WS pushes, and the USD events carry `scope: "usd"`. Warning latches
(`_WARNED`, `_USD_WARNED`, `_TURN_WARNED`) are per-dimension and cleared by
`reset_budget_notice`. `GET /sessions/budget` reports
`{cap, used, cost, limited, pending, usd_enabled, usd_cap, session_usd_cap,
usd_limited, usd_pending, usd_warn_threshold}`.
