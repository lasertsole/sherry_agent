# EMA Agent Middleware System

[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-blue)](<>)
[![LangChain 1.3+](https://img.shields.io/badge/LangChain-1.3%2B-orange)](<>)

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

The middleware layer of the EMA AI Agent: `AgentMiddleware` components that shape every model call and tool call — context engineering, multimodal input handling, iteration budgets, tool guardrails, transcript repair, working-directory change notices, heartbeat staleness detection, human-in-the-loop approvals, message persistence at every model boundary and tool return (`MessagePersistenceMiddleware`), context summarization, and classified LLM error retry with model fallback (`LLMRetryMiddleware`) — plus an output repetition guard and stream-level graph wrappers (`RepetitionGuardWrapper`, `ContextLimitGuardWrapper`).

> Every claim in this document was verified against the source code (installed `langchain 1.3.9`, `agent/core.py`, `agent/tools/subagent/spawn/core.py`, and the modules under `agent/middlewares/`). Class names, file names, defaults, and state keys below all exist in code.

---

## Table of Contents

- [Architecture Overview](#architecture-overview)
- [Middleware Chain](#middleware-chain)
- [Middleware Reference](#middleware-reference)
  - [system_prompt_injection](#system_prompt_injection)
  - [WorkspaceNoticeMiddleware](#workspacenoticemiddleware)
  - [PlanModeToolGate](#planmodetoolgate)
  - [MultimodalProcessor](#multimodalprocessor)
  - [IterationBudget](#iterationbudget)
  - [StructuredOutputInjectMiddleware](#structuredoutputinjectmiddleware)
  - [ToolGuardrails](#toolguardrails)
  - [ToolCallNormalize](#toolcallnormalize)
  - [PathGuard](#pathguard)
  - [SubagentCompletionDrainMiddleware](#subagentcompletiondrainmiddleware)
  - [TaskIntentMiddleware](#taskintentmiddleware)
  - [PlanContinuationEnforcer](#plancontinuationenforcer)
  - [DynamicReminderMiddleware](#dynamicremindermiddleware)
  - [HeartbeatStaleness](#heartbeatstaleness)
  - [HumanInTheLoop](#humanintheloop)
  - [MessagePersistenceMiddleware](#messagepersistencemiddleware)
  - [ContextEvictionMiddleware](#contextevictionmiddleware)
  - [LLMRetryMiddleware](#llmretrymiddleware)
  - [Summarization](#summarization)
  - [MaxTokensBoostMiddleware](#maxtokensboostmiddleware)
  - [InvalidToolCallRepairMiddleware](#invalidtoolcallrepairmiddleware)
  - [ThinkingControlMiddleware](#thinkingcontrolmiddleware)
  - [OutputRepetitionGuard & RepetitionGuardWrapper](#outputrepetitionguard--repetitionguardwrapper)
  - [ContextLimitGuardWrapper](#contextlimitguardwrapper)
- [Shared State System](#shared-state-system)
- [Configuration](#configuration)
- [Lifecycle & Data Flow](#lifecycle--data-flow)
- [Writing a Custom Middleware](#writing-a-custom-middleware)
- [Appendix](#appendix)

---

## Architecture Overview

### What Is a Middleware?

A middleware extends `langchain.agents.middleware.AgentMiddleware` and hooks into the agent loop at well-defined points. The system uses four hook families (each available in sync and async form):

| Hook family          | Sync                           | Async                            | Runs                                                                                         |
| -------------------- | ------------------------------ | -------------------------------- | -------------------------------------------------------------------------------------------- |
| Before / after agent | `before_agent` / `after_agent` | `abefore_agent` / `aafter_agent` | Once per conversational turn, around the whole model–tool loop                               |
| Before / after model | `before_model` / `after_model` | `abefore_model` / `aafter_model` | Around each individual model request                                                         |
| Model-call wrap      | `wrap_model_call`              | `awrap_model_call`               | Intercepts the model request itself (modify messages / system prompt, short-circuit the LLM) |
| Tool-call wrap       | `wrap_tool_call`               | `awrap_tool_call`                | Intercepts each tool execution                                                               |

### Hook Ordering Semantics

Verified against the installed `langchain 1.3.9` source (`langchain/agents/factory.py` and `langchain/agents/middleware/types.py`):

- `before_agent` hooks run in **list order** — the first registered middleware runs first.
- `after_agent` hooks run in **reverse list order** — the last registered middleware's `after_agent` runs first (it is the exit-node chain in the compiled graph).
- `after_model` hooks are compiled into one graph node per middleware and chain in **reverse list order** — `model` → `after_model[last]` → … → `after_model[first]`. The last registered middleware that implements the hook is therefore the first to run after the model.
- `wrap_model_call` / `wrap_tool_call` compose with the **first middleware in the list as the outermost layer** and the last one as the innermost (closest to the LLM / tool).

> ⚠️ Older middleware frameworks used `awrap_before_agent`-style hooks; LangChain 1.3 does not. The async forms are direct prefixes: `abefore_agent`, `abefore_model`, `aafter_model`, `aafter_agent`, `awrap_model_call`, `awrap_tool_call`.

### State Persistence

Middleware state does **not** live in the LangGraph state (with a few framework-managed exceptions). Cross-call state is kept in session-scoped runtime registers:

- `state_register_mem` (`StateRegisterMeM`) — in-memory dict, volatile (cleared on process restart).
- `state_register_db` (`StateRegisterDB`) — SQLite-backed (`src/data/state_register.db`), survives restarts.
- `timer_call_register` (`TimerCallRegister`) — background countdown timers (1–60 minutes) used by `HeartbeatStaleness`.

Details in [Shared State System](#shared-state-system).

---

## Middleware Chain

### Main Agent (`agent/core.py`)

```python
middleware = [
    PlanContinuationEnforcer(),
    system_prompt_injection,
    WorkspaceNoticeMiddleware(),
    PlanModeToolGate(),
    MultimodalProcessor(),
    IterationBudget(ITERATION_BUDGET["main_agent_max_iterations"]),
    TokenBudget(),
    ToolGuardrails(),
    ToolResourceLockMiddleware(),
    MediaBudgetProjectionMiddleware(),
    UserHooksMiddleware(),
    ContextEvictionMiddleware(),
    ToolCallNormalize(),
    PathGuard(),
    SubagentCompletionDrainMiddleware(),
    TaskIntentMiddleware(),
    DynamicReminderMiddleware(),
    InputSafetyFilter(),
    LLMModerationMiddleware(),
    OutputRepetitionGuard(),
    MaxTokensBoostMiddleware(),
    ThinkingControlMiddleware(temperature=temperature),
    HeartbeatStaleness(),
    HumanInTheLoop(HITLConfig()),
    MessagePersistenceMiddleware(),
    LLMRetryMiddleware(fallback_chain=fallback_chain),
    OutputSafetyFilter(),
    Summarization(
        need_update_system_prompt=True,
        model=compression_llm or auxiliary_llm,
        main_llm_context_window=main_llm_max_tokens,
        trigger=[("tokens", resolve_compression_threshold(
            main_llm_max_tokens, max_output_tokens,
            fallback_ratio=COMPRESSION_TRIGGER_RATIO,
        )[0])],
    ),
    InvalidToolCallRepairMiddleware(),
    TerminalGate(include_code_intel=False),
]
# ExecutionAdvisorGate is appended BEFORE TerminalGate when
# EXECUTION_ADVISOR["enabled"] is on. The terminal gate is LAST and blocks any
# terminal grep invocation while ripgrep is usable (compound commands,
# pipelines, subshells, xargs and find -exec included); when ripgrep is
# unavailable (or a terminal result reports rg missing) it degrades to
# pass-through. It also blocks terminal file-write commands (sed -i, >, >>,
# tee, cp/mv, rm, ...) and tells the agent to use patch_file/write_file.
# On a child with code-intel tools + an existing index, rg symbol searches
# additionally receive an advisory code-intel tip (explore/callers/impact);
# the rg command still runs, and main never gets the tip.
```

### Worker / Subagent Pipeline (`agent/tools/subagent/spawn/core.py`)

```python
middleware = [
    StructuredOutputInjectMiddleware(
        inject_response_format=not self_structured,
    ),
    LLMRetryMiddleware(),
    Summarization(
        model=auxiliary_llm,
        main_llm_context_window=main_llm_max_tokens,
        summary_total_max_tokens=_effective_child_summary_tokens(spawn_depth),
        trigger=[("messages", 40), ("tokens", _compression_threshold_for_children(main_llm_max_tokens))],
    ),
    IterationBudget(iteration_limit),
    ChildTokenBudget(),
    ToolGuardrails(),
    ToolResourceLockMiddleware(),
    MediaBudgetProjectionMiddleware(),
    ContextEvictionMiddleware(),
    OutputRepetitionGuard(),
    MaxTokensBoostMiddleware(),
    ToolCallNormalize(),
    HeartbeatStaleness(),
    InvalidToolCallRepairMiddleware(),
    MessagePersistenceMiddleware(),
    TerminalGate(code_intel_available=True),
]
# the child graph is wrapped the same way:
child_agent = RepetitionGuardWrapper(child_graph, phantom_stream_guard=True)
```

Differences vs the main agent:


- Summarization triggers on message count (40) **or** tokens (80 % of the context window) instead of only tokens.
- A role-dependent iteration budget: executor 150, other workers 120 (main is 210).
- No `system_prompt_injection` (`@dynamic_prompt`), no `MultimodalProcessor`, no `HumanInTheLoop`, no `PathGuard`, no `TaskIntentMiddleware`, no `PlanContinuationEnforcer`, no `WorkspaceNoticeMiddleware`.
- `LLMRetryMiddleware` runs in the child chain too (no fallback chain): classified transport/provider exceptions retry instead of aborting the whole child run and losing its result.
- `StructuredOutputInjectMiddleware` runs first (outermost) in the child chain only: it keeps the merged step-schema + handoff/result `response_format` on every child model call (see its reference section).
- `MessagePersistenceMiddleware` runs in the child chain too, registered before `TerminalGate` (binding 16, matching the main chain's relative order): child transcripts are persisted to MesMemory like the main chain. When cleanup deletes a child session, `delete_subagent_session_for_cleanup` removes that session's MesMemory rows (messages, FTS entries, watermark, embeddings, leaf, compaction checkpoints, locks, epochs and events).
- `ContextEvictionMiddleware` runs in the child chain too, with the SAME configuration as the main chain: tool results over 20 000 chars are written to the child's own `SESSIONS_DIR/<session_id>/evicted/` and `read_file` results are sliced. Human-message eviction matches only `origin="user"`: the initial child task message carries it (subject to the size threshold), continuation/drift messages do not.
- `OutputRepetitionGuard` runs as a real middleware here.
- `MaxTokensBoostMiddleware` takes its non-streaming path: children run via
  `ainvoke`, so the `is_stream_turn` flag is never set for a child session id.
- `InvalidToolCallRepairMiddleware` runs in the child chain too (innermost,
  like the main chain) and takes the non-streaming path for the same reason:
  a child's `is_stream_turn` is never set, so the resend never strips callbacks.
- When a child session finishes, the spawn code deletes the six `OutputRepetitionGuard` state keys (`SESSION_STATE_KEYS`) from `state_register_mem` in its `finally` block.

### Effective Per-Turn Order (main agent)

| Phase                                     | Order                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `before_agent` (list order)               | MultimodalProcessor → IterationBudget → ToolGuardrails → OutputRepetitionGuard → HeartbeatStaleness → HumanInTheLoop → Summarization                                                                                                                                                                                                                                                                                                         |
| `before_model` (list order)               | ContextEvictionMiddleware (P1-9: tag the trailing oversized HumanMessage; the `before_agent` chain has already run, so media hints are in the text) → ToolCallNormalize → SubagentCompletionDrainMiddleware → TaskIntentMiddleware (both injectors sit after the sanitize rewrite, so their messages survive the injection turn)                                                                                                             |
| `wrap_model_call` (outermost → innermost) | system_prompt_injection → MultimodalProcessor → IterationBudget → MediaBudgetProjectionMiddleware → ContextEvictionMiddleware → OutputRepetitionGuard → MaxTokensBoostMiddleware → HeartbeatStaleness → LLMRetryMiddleware → Summarization → InvalidToolCallRepairMiddleware (InvalidToolCallRepairMiddleware sits closest to the LLM; Summarization is wrapped by LLMRetry's T4/T5 recovery from the outside and sits inside MaxTokensBoost so it only sees genuine truncations)                                                          |
| `after_model` (reverse order)             | MessagePersistenceMiddleware → HumanInTheLoop (persistence runs first: it is the last registered middleware implementing the hook, and it is fail-open, so neither HITL's denial rewrite nor a `GraphInterrupt` can skip the flush)                                                                                                                                                                                                          |
| `wrap_tool_call` (outermost → innermost)  | ToolGuardrails → ToolResourceLockMiddleware → ContextEvictionMiddleware → PathGuard → HeartbeatStaleness → HumanInTheLoop → MessagePersistenceMiddleware (innermost, closest to the tool: it flushes the returned `ToolMessage`s; HITL's interrupt/denial short-circuit skips it, and those denials persist at the next model boundary. Eviction sits outside persistence, so the raw result is flushed first and only the preview travels on to state) |
| `after_agent` (reverse order)             | HeartbeatStaleness → MultimodalProcessor → PlanContinuationEnforcer (HeartbeatStaleness is the last registered `after_agent` implementer, so it runs first; the enforcer registered first runs last and sees the finished turn)                                                                                                                                                                                                              |

Only the middlewares that implement a given hook appear in that phase's row.

---

## Middleware Reference

### system_prompt_injection

**Module:** `agent/middlewares/system_prompt/core.py` · **Middleware:** `system_prompt_injection` (an `AgentMiddleware` instance created by LangChain's `@dynamic_prompt`)
**Hooks:** `wrap_model_call` / `awrap_model_call`

Second in the list, right after `PlanContinuationEnforcer` (which implements no model-call wrap), therefore the outermost **wrap** layer. The decorator's generated class registers both `wrap_model_call` and `awrap_model_call` (the decorated function is sync and is also called from the async wrapper).

**System-prompt injection**

1. Resolve `session_id` with `require_session_id` — a missing/blank id raises `RuntimeError("Not pass session_id")`.
2. Look up `system_prompt` in `state_register_mem`.
3. Fall back to `state_register_db`; if still missing, rebuild via `workspace.prompt_builder.build_system_prompt(session_id)` and **dual-write db + mem**.
4. Same-content skip: `@dynamic_prompt`'s generated wrapper _unconditionally_ calls `request.override(system_message=...)`. When the request already carries a `SystemMessage` with the same content, the decorated function returns **that same message object**, so the override re-applies identical bytes — the model-visible prefix stays byte-identical for provider prefix caching; only a real change (or a missing message, e.g. the first call) returns a fresh `SystemMessage`.

> The `system_prompt` mem key is a contract with the compression pipeline: `Summarization` reads it for token estimation (`_estimate_system_prompt_tokens`) and rewrites it (mem + db) after a compression — which is why a cache miss always dual-writes.

**Persistence is no longer part of the compression pipeline.** `MessagePersistenceMiddleware` flushes every new message to MesMemory at each model boundary (see its section below); the memory-review / skill reviews are still scheduled by `Summarization` from the compact seam. `system_prompt_injection` overrides none of the lifecycle hooks (`before_agent` / `after_agent` / `before_model` / `after_model`); its only job is the system-prompt wrap.

> The previous version of this document claimed knowledge-graph maintenance (`after_turn`) and a `MemoryCache`. **Neither exists in the current code.** System prompts come from the state registers and `build_system_prompt()`; there is no knowledge-graph call anywhere in the middleware layer.

### WorkspaceNoticeMiddleware

**Module:** `agent/middlewares/workspace_notice/core.py` · **Class:** `WorkspaceNoticeMiddleware(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent` — a `before_agent` node runs once per turn, BEFORE any `before_model` hook

Registered right after `system_prompt_injection`: the prompt renders the CURRENT working directory, and this layer tells the agent when it — or the git branch/HEAD it sits on — moved. Without it, a request arriving after a project-directory switch was answered against the old tree, and a request arriving after a branch switch edited files from a revision that is no longer checked out.

1. Read the effective root (`runtime.session.project_dir.current_project_dir` — the session binding, else the process default) and compare it with `StateKey.PROJECT_DIR_ANNOUNCED`, the root the agent was last told about.
2. Read that root's git branch + HEAD (`runtime.session.git_head.read_git_head`, one bounded `git rev-parse`, `<branch>@<short-hash>`) and compare it with `StateKey.GIT_HEAD_ANNOUNCED`. `None` (not a repository, no git binary, a failed read) means nothing to announce and no baseline to advance.
3. First turn of a session (no baseline): record each silently — a change that never happened needs no notice.
4. A kind that differs: build ONE notice `HumanMessage` and splice it immediately BEFORE the turn's `HumanMessage`, then advance that baseline. A directory switch re-bases the git token in the same turn and words its notice as "the working directory moved to X, whose repository is on Y" — the old token belonged to a different repository. Unbinding gets the "no project directory bound" wording instead of a plain switch, so the agent asks which project to work in before touching files. The update is a whole-list rewrite (`RemoveMessage(REMOVE_ALL_MESSAGES)` + the rewritten list), because the `messages` reducer only appends.

Coalescing is by construction — only the comparison at send time matters: any number of switches between two messages produce a single notice per kind naming the FINAL state, a switch that ends where it started produces none, and a baseline advances only when a turn actually starts. Both values are written to both state registers (`record_announced_project_dir` / `record_announced_git_head`) and `prime_mem_from_store()` / `prime_git_head_from_store()` re-warm them at startup, so a restart cannot silently re-baseline a change the agent still needs to hear about.

The notices are `HumanMessage`s — the injected-carrier role — carrying `metadata={"origin": "project_dir", "internal": True, "provenance": "workspace_notice"}` (with `git_head` as the origin for the branch notice). The persistence layer keeps that origin on the human row, so the chat renders it as a neutral system card (labels **Working directory** / **Git branch**, folder and branch glyphs) instead of a user bubble — `client/app/composables/use-chat-turn-groups.ts::isBackgroundTask` treats a non-`user` origin as a carrier on USER rows as well as AI rows (the legacy shape, written while the notice was an `AIMessage`).

Because a notice is a human message by role but was never written by the user, every scanner that walks human messages skips it through `pub.func.message.workspace_notice.is_workspace_notice`: `split_into_turns` (a notice is not a turn boundary, so compression's turn budget is unaffected), HITL's `_is_headless_turn` (a trailing notice must not make a turn operator-less) and the summarizer's serializer (labelled `[System notice]` / `system`, never `[User]`).

The real `HumanMessage` keeps its place LAST: `TaskIntentMiddleware` steers only when the last human message is final, and `ContextEvictionMiddleware` tags the trailing human message. A transcript without a human message (a resumed or carrier turn) appends the notices instead. Fail-open: any error is logged and the hook returns `None`.

### PlanModeToolGate

**Module:** `agent/middlewares/plan_mode_gate/core.py` · **Class:** `PlanModeToolGate(AgentMiddleware)`
**Hooks:** `wrap_model_call` / `awrap_model_call` + `wrap_tool_call` / `awrap_tool_call`

Enforces plan mode's read-only tool face. While `StateKey.PLAN_STATUS` is `planning`/`needs_replan` (Plan-Then-Execute, `agent/tools/plan_mode/`), `wrap_model_call` narrows `request.tools` to `PLAN_MODE["allowed_tools"]` (plus `enter_plan_mode` / `exit_plan_mode`, which must stay reachable) and `wrap_tool_call` refuses any write tool that still gets called (a stale checkpoint or a hallucinated name) with "Plan mode is active".

The gate applies only while a plan is open; a session outside plan mode sees the full process-wide tool list. The **tool set and the middleware chain are not user-configurable**: every built-in tool is always available (the preset panel's tool tab was removed) and every registered entry always runs (the middleware tab was removed), so there is no per-session switch to consult. Fail-open: an unreadable plan status or a missing feature config means "idle / no gating".

### MultimodalProcessor

**Module:** `agent/middlewares/media_pipeline/core.py` · **Class:** `MultimodalProcessor(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent`, `wrap_model_call` / `awrap_model_call`, `after_agent` / `aafter_agent`

`before_agent` processes the **last** `HumanMessage` when its content is a multimodal list:

- **Text** items pass through (at most one).
- **`image_url`**: remote `http(s)` URLs are kept as-is; `data:` / base64 payloads are decoded and saved with PIL under `src/<session_id>/mutil_temp/<timestamp><ext>` (extension inferred from magic bytes via `_IMAGE_MAGIC`), with a durable content-addressed copy in `artifacts/` (SHA-256 name; identical bytes deduplicate; `artifact_store_enabled=false` keeps the legacy `media/` copy).
- **`audio_url`**: downloaded to a temp file (30 s timeout). **`audio_bytes` / `video_url` / `video_bytes`**: decoded and saved the same way (`_AUDIO_MAGIC` / `_VIDEO_MAGIC`).
- **Size limit**: before anything is written, a payload over `max_media_bytes` (20 MiB, matching DeepAgents' CLI hard limit) is skipped — no disk write, never recorded as a path, a warning logs the actual byte count, and the notice lands in `MediaPaths.skipped`, which the processor appends to the message's text block as an `[Uploaded media] ... was skipped` line. A remote URL is judged by `Content-Length` when present and otherwise by a capped streaming read, so a wrong header cannot force an oversized write. A payload exactly at the limit is allowed; a zero-byte / invalid payload keeps its existing failure path.
- The `main_llm_native_multimodal` config picks the path: `"true"` keeps the media blocks for the model itself, `"false"` always takes the skill path, and `"auto"` decides per media family (vision / audio / video) through a process-level capability cache keyed by `"{provider}/{model_name}"`.
- Under `"auto"`: if **every** present family is cached `"unsupported"` the whole message takes the skill path; a **mixed** message (some families supported, some unsupported) keeps its native blocks and the per-request scrub replaces only the unsupported ones; an unprobed (`"auto"`) family keeps its block and records the per-turn native-attempt flags (`_multimodal_trying_native` / `_multimodal_native_model`). The `"[Uploaded media]"` instruction block is appended only on the skill path, telling the model to inspect the files with the `skill_view` tools `image_to_text` / `speech_to_text` / `video_text_to_text`.
- A model rejection classified as `multimodal_not_supported` makes `LLMRetryMiddleware` write `"unsupported"` for the media families actually present and rewrite the request onto the skill path, so later sessions and turns in the same process skip the native probe. The rejection is cached against the **serving** model: when the call was rebound to a fallback candidate, `LLMRetryMiddleware` rewrites `_multimodal_native_model` to that candidate before caching (see its section).
- **Silent-degradation detection** (`main_llm_silent_degradation_detection`, default on): when a native attempt **succeeds** but the reply self-reports media blindness or asks the user to describe the attachment, `LLMRetryMiddleware` caches every media family present as `"unsupported"` against the serving model, so later turns skip the doomed native probe. The detector (`media_pipeline/degradation.py::detect_media_blindness`) is a precision-first regex over EN/ZH/JA/KO: a blindness/describe phrase only counts when a media word sits near it. The literal "the reply never mentions the media" heuristic is deliberately absent — a capable model can describe an image without any media keyword, and a false positive would force the slower skill path forever.
- Persisted image references (`sherry-artifact://<session_id>/<name>`, or legacy media paths) and audio/video paths are stored in `additional_kwargs["images"]` / `["audios"]` / `["videos"]` and later written to MesMemory for history rendering.
- History media projection moved to `MediaBudgetProjectionMiddleware` (registered in BOTH chains): this processor keeps the upload / persistence / capability-scrub half; the shared budget layer below projects history media on every model request.

`wrap_model_call` / `awrap_model_call` runs on **every model request** (auto mode only) and scrubs the request copy: each media block whose family is cached `"unsupported"` is replaced by a text placeholder naming the stripped media, its on-disk path and the matching skill (`image_to_text` / `speech_to_text` / `video_text_to_text`); supported and unprobed blocks pass through untouched. The rebuild is `request.override(messages=...)` — state, checkpointer and MesMemory are never touched — and the original request object is returned unchanged when nothing needs scrubbing. The capability lookup uses the env main-model key (`get_model_key()`): this layer wraps outside `LLMRetryMiddleware` and so cannot observe a sticky fallback candidate rebound deeper in the chain; that candidate's rejection is still covered by the `multimodal_not_supported` → skill-path rewrite, which stamps the serving candidate into `_multimodal_native_model` before caching.

`after_agent` cleans `mutil_temp`: deletes files whose stem is not a pure numeric timestamp or that are older than 7 days.

### MediaBudgetProjectionMiddleware

**Module:** `agent/middlewares/media_pipeline/budget_projection.py` · **Class:** `MediaBudgetProjectionMiddleware(AgentMiddleware)`
**Hooks:** `wrap_model_call` / `awrap_model_call`

Keeps history media newest-first within `history_media_budget_bytes` (75 MiB) in BOTH the main and child chains. It measures `image_url` / `audio_url` / `video_url` data-URL payloads, protects the latest real user message's media, and replaces only the blocks that no longer fit with a type-named text placeholder. Remote URLs cost nothing and are kept; a budget of `0` drops every non-protected block (the explicit skill-path mode also drops the latest user media). The checkpoint is never rewritten. `required_in=_BOTH`: a subagent that reads several images cannot accumulate unbounded media history even though `MultimodalProcessor` is main-only.

### IterationBudget

**Module:** `agent/middlewares/iteration_budget/core.py` · **Class:** `IterationBudget(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent`, `wrap_model_call` / `awrap_model_call`

Hard cap on **model calls** within one turn. A tool-call pair costs exactly ONE unit: the model call that produced the calling `AIMessage`; its `ToolMessage` result is free. `HumanMessage` / `SystemMessage` / injected system reminders never charge on their own — only the next model call does. Constructor: `__init__(max_iterations: int = 120, *, floor: int = 1)`; the main agent registers `IterationBudget(210, floor=210)`, the executor subagent `IterationBudget(150, floor=120)`, other worker agents `IterationBudget(120, floor=120)`.

- `before_agent` resets `iteration_budget = max_iterations` and `iteration_budget_used = 0` on normal turns; when `CONTINUATION_TURN` is set (goal-loop CONTINUE/DRIFTED or steer), it keeps the accumulated `iteration_budget_used` and any boosted `iteration_budget` and clears the flag.
- **Continuation boost (`try_continuation_boost`)**: goal-loop continuations set `CONTINUATION_TURN`; when remaining `<= original_cap * 0.50`, the cap is extended by a decreasing 3-round series (base, ceil(2/3 base), ceil(1/3 base), max 1.5x: explore 120->180, executor 150->225), only incrementing `CONTINUATION_BOOST_COUNT` when a boost fires; consecutive >80%-similar long results deny the boost. When no boost remains and `used >= cap`, the loop finalizes `BUDGET_EXHAUSTED` with `goal_loop_budget_exhausted_no_boost`. The old `RUN_ITER_CAP` / `RUN_ITER_USED` keys are removed.
- `wrap_model_call` consumes 1 per model call; when the budget is exhausted it returns a terminal `AIMessage` **without calling the model**.
- There is deliberately **no** `wrap_tool_call` hook. A budget that runs out after a tool-requesting `AIMessage` still lets that tool call and its result complete (the pair stays intact), and the NEXT model call returns the terminal `AIMessage` instead.

### StructuredOutputInjectMiddleware

**Module:** `agent/middlewares/structured_output_inject/core.py` · **Class:** `StructuredOutputInjectMiddleware(AgentMiddleware)`
**Hooks:** `wrap_model_call` / `awrap_model_call`

Child-chain only (binding 0, outermost wrap layer; main never carries it). On every child model call it reads the current step's business schema from `StateKey.STEP_OUTPUT_SCHEMA` (memory then DB; written/cleared by the subagent lifecycle at run start/release), merges it with the handoff/result envelope via `inject_handoff_and_result_into_schema`, and ensures the request uses that merged `response_format`. When the request already carries a LangChain structured-output strategy whose schema is the merged envelope, it returns the request unchanged so `ToolStrategy` keeps the tool identity declared at `create_agent` time; a different pre-declared strategy is also left untouched rather than forcing an undeclared tool. With `inject_response_format=False` (the level-1/2 JSON-mode path) it is a no-op; post-run merged-schema validation owns that path. Fail-open on malformed requests.

### ToolGuardrails

**Module:** `agent/middlewares/tool_guardrails/core.py` · **Class:** `ToolGuardrails(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent`, `wrap_tool_call` / `awrap_tool_call`

Detects the failure pathologies below and reacts with a four-level escalation `ALLOW → WARN → BLOCK → HALT` (the `GuardrailAction` enum):

| Pathology                      | Trigger                                                                                                                            | WARN after                          | BLOCK after                          | hard-stop mode |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------- | ------------------------------------ | -------------- |
| Exact failure repetition       | Same tool + same arguments (MD5 of the JSON args, `sort_keys`) failing                                                             | 2 (`exact_failure_warn_after`)      | 5 (`exact_failure_block_after`)      | HALT at 5      |
| Same-tool failure accumulation | Same tool failing with **different** arguments                                                                                     | 3 (`same_tool_failure_warn_after`)  | 8 (`same_tool_failure_halt_after`)   | HALT at 8      |
| Idempotent no-progress         | Same idempotent tool (metadata `idempotent: true`) returning a result hash an earlier call of that tool already produced this turn | 2 (`no_progress_warn_after`)        | 5 (`no_progress_block_after`)        | HALT at 5      |
| Ping-pong                      | Unbroken A → B → A → B bouncing between two tools where both consecutive calls are stagnant                                        | 4 (`ping_pong_warn_after`)          | 6 (`ping_pong_block_after`)          | HALT at 6      |
| Argument churn                 | Same idempotent tool cycling through argument variants whose result stays unchanged (stagnant)                                     | 3 variants (`arg_churn_warn_after`) | 5 variants (`arg_churn_block_after`) | HALT at 5      |
| Signature streak (status-blind) | Same tool + same args hash repeated, regardless of the result status (terminal declares 5 via metadata)                     | 3 (`streak_warn_after`)             | warning budget spent → that exact signature | HALT in hard-stop mode |
| Result repetition              | A non-idempotent tool returns a byte-identical result on consecutive calls with different arguments                        | 3 (`result_repetition_warn_after`)  | 6 (`result_repetition_block_after`)  | HALT at 6      |

- `before_agent` resets the per-turn guard state (key `tool_guardrail_state` in `state_register_mem`) — strictly turn-scoped, so a fresh turn starts clean.
- `wrap_tool_call` pre-checks blocked tools and halt state (returns an error `ToolMessage` without executing), runs the tool, then evaluates the result:
  - `warn` appends a warning to the `ToolMessage`;
  - `block` records the tool in `blocked_tools`;
  - `halt` sets a sticky halt for the rest of the turn (`halt_decision`).
- **Recovery mode** (`recovery_mode_enabled=True` by default): the first BLOCK does not brick the turn. The turn enters recovery, and the _precheck_ path releases the blocked tool so the retry is evaluated fresh. Each further BLOCK increments a violation counter; once the counter exceeds `recovery_max_violations` (default 1), the action escalates to HALT — a managed retry window instead of an immediate wall.
- **No progress means stagnation** (`is_stagnant`): a successful idempotent call only counts as no-progress when the _same tool_ already produced this exact result hash earlier in the turn; a changed result is progress. **Ping-pong pairs** hash the two tool names of adjacent calls and accumulate only while _both_ consecutive calls are stagnant. Any error, a changed (non-stagnant) result, or a successful non-idempotent (mutating) call zeroes every accumulated pair streak. A changed idempotent result likewise stops counting toward argument churn, and a successful non-idempotent call clears the argument-churn state entirely.
- **Test-file read exemption:** a `read_file` targeting a test path (`tests/` segment, `test_*.py`, `*_test.py`) is acceptance feedback, not probing: it does not advance the signature streak and the no-progress/pair paths skip it. Only `read_file` is exempt; terminal/search and source reads keep the normal counting.
- `ToolCallGuardrailConfig` defaults: `warnings_enabled=True`, `hard_stop_enabled=False`, `recovery_mode_enabled=True`, `recovery_max_violations=1` — with `hard_stop_enabled=True` every _block_ threshold converts into HALT (the old strict wall); `recovery_mode_enabled=False` restores the immediate block behavior.

▶️ Full details: [wiki/loop-prevention/README.md](../../wiki/loop-prevention/README.md) · [中文](../../wiki/loop-prevention/README.zh.md) · [한국어](../../wiki/loop-prevention/README.ko.md) · [日本語](../../wiki/loop-prevention/README.ja.md)

### ToolCallNormalize

**Module:** `agent/middlewares/tool_call_normalize/core.py` · **Class:** `ToolCallNormalize(AgentMiddleware)`
**Hooks:** `before_model` / `abefore_model` only

Repairs tool-call / tool-result pairing after context trimming to prevent "Message ordering conflict" errors from the provider. Delegates to `pub.func.sanitize_tool_use_result_pairing(state["messages"])` (defined in `pub/func/transcript_repair.py`), which:

- deduplicates `ToolMessage`s by `tool_call_id`;
- drops empty `ToolMessage`s;
- inserts a placeholder `ToolMessage` ("tool result missing after context trim.") for missing results;
- clears `invalid_tool_calls` on error-status `AIMessage`s so they are not serialized as OpenAI tool calls.

When the sanitizer changed nothing the hook returns `None` — no state write, no message rebuild, so the model-visible prefix is left untouched. Only an actual repair returns a full message replacement: `[RemoveMessage(id=REMOVE_ALL_MESSAGES), *repaired]`. Note that the prefix-cache criterion is the serialized content sent to the model, not Python object identity: skipping the no-change rebuild avoids a pointless checkpointer state write and rules out content drift from the rebuild path.

### PathGuard

**Module:** `agent/middlewares/path_guard/core.py` · **Class:** `PathGuard(AgentMiddleware)`
**Hooks:** `wrap_tool_call` / `awrap_tool_call` only

Defense-in-depth for the per-tool `resolve_project_path()` / `resolve_external_path()` pattern: a tool that forgets its own path checks still cannot be driven to a traversal or hard-denied path. Registered in the main agent directly after `ToolCallNormalize`; because list order composes wrap hooks outermost-first, it runs **inside** `ToolGuardrails` (`ToolGuardrails` → `ContextEvictionMiddleware` → `PathGuard` → tool) and a rejection is a normal error `ToolMessage` that ToolGuardrails evaluates like any other tool failure. Not registered in the worker pipeline: child tools keep their own gates, and subagent external access is hard-denied anyway.

Screening is deliberately conservative:

- only string values under the argument names `file_path` / `path` / `directory` / `dir` are considered; URL-shaped values (`scheme://`) are skipped, so non-path semantics are never misread as filesystem paths;
- `..` traversal components (URL-decoded, backslash-normalized — the shared `has_traversal_component` predicate) are rejected;
- a value `resolve_project_path()` accepts passes through untouched;
- a value resolving outside `ROOT_DIR` is passed through **unless** it hits the hard-deny floor (the YOLO deny list / `/etc/passwd`, `/etc/shadow`, `/etc/sudoers`);
- every other external path is left to the tool's own `resolve_external_path()` HITL flow — the middleware never approves, rewrites args, or raises an interrupt, because the tool re-runs the same gate during execution (intercepting here would decide twice);
- shell command strings (`terminal` `commands` / `python_repl` `query`) get their own static screen against the hard-deny floor and the sherry-self read/write allow-lists: the command is split on `&&` / `||` / `;` / newline, literal `cd` targets update the effective root per segment, and relative targets resolve against that root (an unbound session defaults to `resolve_default_project_dir()`, i.e. `SHERRY_PROJECT_DIR`).

On a rejection the middleware returns a structured error `ToolMessage` (`status="error"`, the original `tool_call_id` / tool name) without executing the tool. Related external-path details: [wiki/sandbox/isolation/README.md §5](../../wiki/sandbox/isolation/README.md#5-external-file-path-gate-file-tools).

### SubagentCompletionDrainMiddleware

**Module:** `agent/middlewares/subagent_completion_drain/core.py` · **Class:** `SubagentCompletionDrainMiddleware(AgentMiddleware)`
**Hooks:** `before_model` / `abefore_model` only

Registered in the main agent after `ToolCallNormalize`, so the messages it injects bypass the sanitize rewrite on the injection turn. At `before_model` it rehydrates and drains the session's `SteeringQueue` — completion carriers queued by the announce pipeline while the parent was busy — and returns `{"messages": [carrier, ...]}`, injecting the rebuilt completion-carrier `HumanMessage`s right before the next model call.

- Each drained queue item is marked `CONSUMED` in the queue's SQLite store, so a carrier is injected exactly once (checkpoint persistence keeps HITL-resume replays safe); consumed tombstones are pruned oldest-first once over 500, while PENDING rows stay untouched. Rows carry `flow_id`; TaskFlow/plan deletion or pruning (and session cleanup) purges matching rows, including tombstones.
- **Completion coalescing** (`SUBAGENT_INFRA["completion_coalesce_enabled"]`, default on): while another step in the same TaskFlow is still `DISPATCHED`, `delivery.py` skips EventBus/auto-turn and parks the completion in this queue; the last completion wakes the parent turn, whose `before_model` drain injects every queued carrier in one model call.
- **Manual review checkpoints**: when a drained completion belongs to a TaskFlow that now has READY steps with `auto: false`, the middleware appends a `Manual dispatch checkpoint` hint after the carriers/gate (fail-open; lookup errors add nothing), so the parent knows to review upstream results and dispatch those steps explicitly.
- Fail-open: a blank/missing `session_id`, an empty queue, or any error is swallowed (log + no-op) — the drain never breaks the parent turn, and the queue survives for retry.
- **Programmatic gate (flow-aware)**: every drained batch is checked against the session's verification evidence (`agent/tools/taskflow/evidence_collector.py`); when all drained completions belong to a fully-done TaskFlow, passing flow-scoped evidence (child sessions stamped with `flow_id`) satisfies the gate, otherwise the parent-session check still applies. A drained flow whose steps are all done but which is not closed also gets an advisory `[TaskFlow] ... call taskflow(action='finish')` hint. Missing, failing, or stale evidence appends the mandatory-verification message after the carriers — the carriers themselves are injected verbatim. The lookup is fail-open: an unavailable evidence collector never blocks the turn.
- The injected carrier is written to MesMemory with `origin='subagent_completion'` at the `after_model` boundary of the very model call it was injected into (`MessagePersistenceMiddleware`); before that boundary it lives only in the checkpoint and is not visible in the messages table.

### TaskIntentMiddleware

**Module:** `agent/middlewares/task_intent/core.py` · **Class:** `TaskIntentMiddleware(AgentMiddleware)`
**Hooks:** `before_model` / `abefore_model` (the async hook is the production path; the sync twin delegates only when no event loop is running)

Registered in the main agent immediately after `SubagentCompletionDrainMiddleware`, so the message it injects bypasses the sanitize rewrite on the injection turn. Two behaviors are fused in one hook:

- **Arming:** the first user turn that looks like a work request while no plan is active gets the full orchestrator steering prompt; later qualifying turns get a short reminder. The armed ledger (`_armed_sessions`) is process-level; `rearm_after_compact(session_id)` clears the entry after a successful compression (called by `Summarization`), so the full prompt is injected again after a compact. Candidate matching uses keyword / question / chat patterns (`_TASK_KEYWORDS`, `_QUESTION_PATTERNS`, `_CHAT_PATTERNS`).
- **Plan-active steering:** when the boulder file (`config.path.resolve_boulder_path`) holds an active/paused work whose plan file exists and contains a checkbox, the plan-active reminder is appended instead and arming is skipped — plan-active steering has priority.

Injection happens only on the first model call of a turn (the last non-directive `HumanMessage` must be the final message). A drained completion carrier (`metadata.internal` + `provenance == "subagent_completion"`), `[SYSTEM DIRECTIVE` / `<sherry-plan-active>` directives (the legacy `<sherry-ulw-execute>` tag is still filtered), and `metadata.internal` messages never trigger steering, so injected directives cannot re-arm the middleware. Fail-open: any internal error is logged and the hook returns `None`.

### PlanContinuationEnforcer

**Module:** `agent/middlewares/todo_continuation/core.py` · **Class:** `PlanContinuationEnforcer(AgentMiddleware)`
**Hooks:** `aafter_agent` only (async turn-end hook)

Registered FIRST in the main-agent list, so its `after_agent` runs LAST — `after_agent` hooks execute in reverse list order, and the enforcer must observe the truly finished turn. It gates the whole **plan**: the session's todo list (`pending` / `in_progress`) AND its non-terminal TaskFlow flows (`ready` / `blocked` / `dispatched` steps, plus a flow whose steps are all settled but which was never closed) — either surface keeps the turn alive, and the directive names the remaining steps together with the board call that closes them. Delivery is fire-and-forget through the server-owned auto-turn hook (`runtime.hooks.MAYBE_TRIGGER_AUTO_TURN`, resolved at call time; an unregistered hook degrades to a no-op that leaves the session retryable).

- Abort-class turn errors (user cancel / timeout, `stagnation_tracker.is_abort_error`) never continue; an empty or fully complete todo list resets the stagnation tracker.
- Stagnation handling (`agent/tools/todolist/stagnation_tracker.py`): an unchanged list across attempts enters recovery mode with `_RECOVERY_PROMPT`; `is_in_cooldown` throttles repeat injections; the trigger is recorded via `mark_injected` only after a successful delivery.
- **Continuation budget**: `mark_injected` also counts the turn, so the counter is the number of consecutive continuation turns actually DELIVERED (a directive the trigger refused — `busy` / `already_pending` — is not counted and is retried at the next turn end; recovery directives count too). At `TODOLIST_INFRA["max_continuation_turns"]` (15) the gate delivers one final `[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]` directive, latches the session, and stays silent until a turn it did not itself inject — a real user message, or a subagent completion — resets the budget and the latch. This bounds the shape the stagnation check cannot see: a plan edited just enough each turn to keep the snapshot moving.
- Fail-open: any error is logged and the turn ends normally.
- **todo nudge**: the hook counts turns without a `todo` (`stagnation_tracker.record_turn` / `record_todo`, reset by a `todo` call in the turn) and, past `TODOLIST_INFRA["todo_write_nudge_turns"]` (10), APPENDS a `[REMINDER: TODO TRACKING]` block to the continuation directive — the one shape the snapshot stagnation check cannot see (an agent advancing TaskFlow clears the streak while the todo list rots). Recovery mode keeps its own, stronger todo guidance and gets no nudge.
- **Blocked-only directive**: when every remaining TaskFlow step is `blocked` and no todo is still actionable, the gate sends `[SYSTEM DIRECTIVE: TASKFLOW BLOCKED]` instead of the continuation prompt — "continue working on the next pending task" cannot advance blocked work. It tells the model not to mark the step done and names the three decisions: replan (`taskflow(action='replan')`), cancel the branch/steps or the flow (`taskflow(action='update_steps')` / `taskflow(action='cancel')`), or inject the missing result (`taskflow(action='resume')`). A ready/dispatched sibling or a pending todo keeps the normal continuation.

### DynamicReminderMiddleware

**Module:** `agent/middlewares/reminder_catalog/` (`core.py` = the catalogue, `sources.py` = the registered live views, `dynamic.py` = the hook) · **Class:** `DynamicReminderMiddleware(AgentMiddleware)`
**Hooks:** `abefore_model` (async; the sync twin is a best-effort fallback)

Registered immediately AFTER `TaskIntentMiddleware` (whose per-turn dedup needs the user message still last when it runs). On the turn's FIRST model call it injects the LIVE views as `<system-reminder source="…">` HumanMessages: plan mode, the working directory, the todo list, the active-work pointer, the TaskFlow board, continuity context, the knowledge index. The system prompt itself now carries only stable content (persona + memory + skills index) — a prompt whose first tokens change per turn invalidates the provider's prefix cache for everything after it, and a prompt only rebuilt on a config change / compaction showed a STALE todo list in between.

- **The catalogue decides**: each source declares a builder, a per-source cap, a priority, `cooldown_turns` (the boulder: at most once per 5 turns; the TaskFlow board shortens to `taskflow_reminder_cooldown_when_ready` while a failed spawn or a decision-blocked step is outstanding, and keeps 5 otherwise) and `only_if_changed` (an identical payload is not repeated). The total is bounded by `REMINDER_CATALOG["total_budget_chars"]` (30 000) — over budget the lowest priority is dropped WHOLE, never truncated mid-thought. The throttle advances only for sources actually injected.
- **The tag contract** lives in `pub/func/message/system_reminder.py` (provenance `reminder_catalog`, `internal=True`, the source id as `origin`); nested tags inside a payload are escaped (todo text is user-influenced). The human-message scanners skip reminders through `is_system_reminder`: turn splitting, HITL's headless-turn check, the summarizer's labels.
- **After a compaction** the catalogue is reset, so the next turn re-derives every source from live state — the layer never depends on the older reminders surviving the compression.
- Fail-open throughout: a broken builder or an unreadable register costs a reminder, never a turn (the chain has no per-session switches).

### HeartbeatStaleness

**Module:** `agent/middlewares/heartbeat_staleness/core.py` · **Class:** `HeartbeatStaleness(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent`, `after_agent` / `aafter_agent`, `wrap_model_call` / `awrap_model_call`, `wrap_tool_call` / `awrap_tool_call`

Watchdog for stuck turns. Registered in **both** the main agent and the worker agents (an earlier version of this document claimed worker-only — that was wrong).

- `before_agent` resets the state keys and starts a background timer via `timer_call_register.register(..., execute_now=True)` (1-minute cadence).
- `wrap_model_call` increments `heartbeat_iter` — but first raises `HeartbeatTimeoutError` if a previous check already killed the turn. `wrap_tool_call` sets `heartbeat_tool` while a tool runs and clears it afterwards.
- `skip_heartbeat` bypass: a tool whose metadata sets `skip_heartbeat: true`, or whose `skip_heartbeat_actions` contains the current call's `action` (for grouped tools such as `taskflow(action="wait_all")`), sets `heartbeat_skip` instead of `heartbeat_tool`; while the flag is up the timer callback skips the progress check — the unchanged `(iter, tool)` pair during that wait is not a stall. The flag clears in the after-tool hook and resets in `before_agent`.
- The timer callback compares `(heartbeat_iter, heartbeat_tool)` against `_last_heartbeat_iter` / `_last_heartbeat_tool`. Progress resets the stale counter; no progress increments it. After `stale_cycles_idle = 7` checks while idle, or `stale_cycles_in_tool = 20` checks while stuck inside one tool, `heartbeat_killed = True` — the next model / tool call raises `HeartbeatTimeoutError` instead of proceeding.
- `after_agent` stops the timer.
- State keys: `heartbeat_iter`, `heartbeat_tool`, `heartbeat_stale`, `heartbeat_killed`, `heartbeat_skip`, plus `_last_heartbeat_iter` / `_last_heartbeat_tool`.
- **Tool hard timeout:** `awrap_tool_call` wraps non-`skip_heartbeat` tools with a `stale_cycles_in_tool × heartbeat_interval_minutes` timeout. On expiry it abandons (does not cancel) the tool task, clears `heartbeat_tool` / `heartbeat_skip` / `heartbeat_killed` / `heartbeat_stale`, and returns an error `ToolMessage` so the agent continues; `skip_heartbeat` tools bypass it, and outer cancellation still cancels the tool task.
- **Process loop watchdog:** `loop_watchdog.py` runs a daemon thread (started by `server/__main__.py` startup handler) that probes the main event loop every 30 s and hard-exits with `os._exit(75)` after 3 consecutive misses so a supervisor can restart the process.

### HumanInTheLoop

**Module:** `agent/middlewares/humanInTheLoop/core.py` · **Class:** `HumanInTheLoop(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent`, `after_model` / `aafter_model`, `wrap_tool_call` / `awrap_tool_call`

Registered in the main agent as `HumanInTheLoop(HITLConfig())` — all defaults, i.e. mode `ApprovalMode.SMART`. Intercepts tool calls after each model response and, where policy requires it, suspends the graph with the LangGraph-native `interrupt()` so the frontend can render an approval dialog. Denied calls are replaced with an error `ToolMessage` (`BLOCKED_MESSAGE`); the `GraphInterrupt` is re-raised, never swallowed. When every tool call in a pass is blocked/denied (no revised call left), the return also sets `jump_to: "model"` (`@hook_config(can_jump_to=["model"])`) so the model receives the refusal `ToolMessage`s and gets a recovery call instead of the graph ending. Command hardline/dangerous detection delegates to `agent/security/command_interception` (argv-aware; hardline applies in every scope at the tool layer; suspicious constructs return `PROMPT_USER`, which SMART approval cannot auto-approve).

Per-call pipeline in `after_model`:

1. Hard-line / dangerous command detection (`detection.py`: `detect_hardline_command`, `detect_dangerous_command`, backed by `HARDLINE_PATTERNS` / `DANGEROUS_PATTERNS`) via `ApprovalPipeline.check_command` (`approval.py`).
2. Smart approval (`ApprovalMode.SMART`, optional `smart_approval_llm`) — auto-approves clearly safe calls.
3. `interrupt()` — decision timeout 60 s by default.
4. Memory-tool writes go through `WriteApprovalGate` when `write_approval_memory=True`; tools listed in `interrupted_tools` always interrupt with decisions `approve` / `edit` / `reject` (`edit` rewrites the tool-call args/name). Independently, the external-path gateway raises its own interrupt with decisions `approve` / `approve_dir` / `yolo` / `reject` (see [wiki/sandbox/isolation/README.md](../../wiki/sandbox/isolation/README.md#5-external-file-path-gate-file-tools)).
5. `wrap_tool_call` rejects execution for calls whose approval was denied or timed out (the per-turn flag is reset in `before_agent`).

Sub-gates (`gates.py` / `approval.py`): `ApprovalPipeline`, `WriteApprovalGate`, `InterruptManager`, `MCPElicitationConsent`, `KanbanTriage`, `PairingStore`, `SlashConfirm`. State is namespaced under `hitl:` keys in `state_register_mem`.

`HITLConfig` defaults:

| Parameter                   | Default                            | Meaning                                   |
| --------------------------- | ---------------------------------- | ----------------------------------------- |
| `mode`                      | `ApprovalMode.SMART`               | `SMART` / `MANUAL` / `OFF`                |
| `timeout`                   | `60`                               | Interrupt decision timeout                |
| `deny_rules`                | `[]`                               | Explicit deny patterns                    |
| `yolo_mode`                 | `False`                            | Skip all approvals                        |
| `write_approval_memory`     | `False`                            | Gate memory-tool writes                   |
| `write_approval_skills`     | `False`                            | Gate skill writes                         |
| `clarify_timeout`           | `3600`                             | Clarification-question timeout            |
| `kanban_recurrence_limit`   | `3` (`BLOCK_RECURRENCE_LIMIT`)     | Repeated-block limit before kanban triage |
| `mcp_reload_confirm`        | `True`                             | Confirm MCP server reloads                |
| `destructive_slash_confirm` | `True`                             | Confirm destructive slash commands        |
| `smart_approval_llm`        | `None`                             | LLM used for smart auto-approval          |
| `interrupted_tools`         | `{}`                               | Tools that always raise `interrupt()`     |
| `description_prefix`        | `"Action requires human approval"` | Approval-dialog title prefix              |

Tool-approval decisions are also persisted through `ToolApprovalStore` (`approval_store.py`) into `SRC_DIR/data/approvals.json`: an operator-scoped JSON store updated with a byte-revision CAS, so an approved `interrupted_tools` call is not re-prompted after a restart. When no operator is in scope (or the turn is a headless system injection), approval-requiring gates auto-deny instead of interrupting.

▶️ Full details: [humanInTheLoop/README.md](humanInTheLoop/README.md) · [中文](humanInTheLoop/README.zh.md) · [한국어](humanInTheLoop/README.ko.md) · [日本語](humanInTheLoop/README.ja.md)

### MessagePersistenceMiddleware

**Module:** `agent/middlewares/message_persistence/core.py` · **Class:** `MessagePersistenceMiddleware(AgentMiddleware)`
**Hooks:** `after_model` / `aafter_model`, `wrap_tool_call` / `awrap_tool_call`

Registered in the main agent **right after `HumanInTheLoop`**; because `after_model` nodes chain in reverse registration order, it is the FIRST hook to execute after `model` — the AI message is persisted before HITL strips denied tool calls or raises `GraphInterrupt`, and no other hook exception can skip the flush. In the tool-call wrap chain (first registered = outermost) it sits inside HITL/ContextEviction and just outside `TerminalGate`, so it sees the real tool result while HITL short-circuits bypass it. (Both chains register it: the child binding sits at position 16, before `TerminalGate`, and deleting a child session removes its persisted rows.)

**Latency — when each message type reaches the `messages` table:**

| Message                                                                            | Persisted at                                                                                                              |
| ---------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Human                                                                              | the turn's first model boundary                                                                                           |
| AI (including its `tool_calls`)                                                    | the model boundary right after the model produced it                                                                      |
| Tool result                                                                        | **the moment the tool handler returns** (`wrap_tool_call` / `awrap_tool_call`), no longer waiting for the next model call |
| HITL denial (`status="error"` ToolMessage from the `HumanInTheLoop` short-circuit) | the next model boundary — HITL wraps this middleware from the outside, so its short-circuit never calls the inner layer   |

**Tool-return flush:** the wrap hook runs `handler(request)` first, then extracts the response's `ToolMessage`s — the handler may hand back a bare `ToolMessage`, a list mixing `ToolMessage` / `Command`, or a `Command` carrying messages in `update["messages"]` (`_iter_tool_messages` walks all of them) — and persists them before returning the response **untouched**. A response without a `ToolMessage` (pure navigation `Command`) writes nothing.

The shared batch pipeline (both hooks):

1. Resolve `session_id` with `require_session_id`; a missing/blank id (or a non-dict tool-call state) skips silently, never raises.
2. Collect candidates: `_is_persistable` keeps `human` / `ai` / `tool` only, skips messages carrying the in-process `_db_persisted` marker and `lc_source == "summarization"` artifacts.
3. Filter the persistent watermark: `filter_persisted_message_ids` drops candidates whose lookup keys are already tombstoned in `persisted_message_ids`. The lookup checks **both** the LangGraph message `id` (stable across checkpoint serialization) and the `sha1:` content fingerprint — a tool result persisted on return has no id yet (the graph reducer assigns it afterwards), so a later boundary or a post-restart replay matches it on the fingerprint instead of re-persisting it.
4. Prepare the batch: `_reconcile_denials_for_persistence` re-attaches HITL-denied tool calls onto the preceding `AIMessage` (the denial stays paired), `_dedup_tool_results` drops empty and duplicate-id tool results.
5. `await add_messages(...)` (async path) / `add_messages_sync(...)` (sync path) writes the batch; then `mark_message_ids_persisted` tombstones every candidate handed to the writer (including deduplicated copies, so they cannot resurface).
6. Debug log with the written count and the source (`message persistence: wrote N messages at model boundary|tool return for <session>`).

**Idempotent through one shared watermark.** A tool result written on return is seen again at every later boundary, and an AI message written at a boundary is seen again at the next one; graph state accumulates, but the watermark keeps each message to a single row — across process restarts too (message ids and content fingerprints survive checkpoint serialization). A writer error is logged and NOT tombstoned, so the same batch is retried at the next boundary (fail-open — persistence never breaks the turn or the tool result).

> The compression path no longer persists anything: its `compaction_persistence.py` module and the `_persist_discarded_messages_sync` / `_apersist_discarded_messages` call sites were removed. A compact only compacts and schedules the compression-time background reviews (see the Summarization section).

### ContextEvictionMiddleware

**Module:** `agent/middlewares/context_eviction/core.py` · **Class:** `ContextEvictionMiddleware(AgentMiddleware)`
**Hooks:** `wrap_tool_call` / `awrap_tool_call` (P0-2/P2-4) and `before_model` / `abefore_model` + `wrap_model_call` / `awrap_model_call` (P1-9)

Registered in the main agent **immediately after `ToolGuardrails`** and therefore OUTER relative to `PathGuard` / `HumanInTheLoop` / `MessagePersistenceMiddleware` in the wrap chain (first registered = outermost). `MessagePersistenceMiddleware` stays innermost, which produces the key split for tool results: the inner layer flushes the **raw** result to MesMemory the moment the handler returns, and only then does this layer swap in the preview. Graph state — hence the checkpointer and the context sent to the model — only ever holds the preview; the big payload never enters the prefix. Registered in the worker pipeline with the SAME configuration: the evicted file lands in the CHILD's own `SESSIONS_DIR/<session_id>/evicted/`, which the session may read back without HITL. Human-message eviction matches only `origin="user"`: the initial child task message carries it (subject to the size threshold), continuation/drift messages do not.

**Untrusted tool results are fenced.** After eviction, a result from an attacker-facing tool (the merged `web` tool, `message_search`, and any `mcp_` tool) is wrapped in an `<untrusted_tool_result source="…" id="…">` block whose advisory states the content is data, not instructions. Any closing tag inside the payload is rewritten to `</untrusted-tool-result>` before wrapping, so it cannot end the block early, and only this model view is fenced — the raw text the inner boundary persisted is untouched. Switch and wording live in `config/features/agent_side/untrusted_output.py`.
The same pass masks credentials in results from tools that leak them for a living (`terminal`, `python_repl`, the untrusted set, `mcp_*`) — **evict → redact → fence**, in that order; file tools stay verbatim so a read-then-write round trip cannot corrupt a config. Switch: `REDACTION["tool_output_enabled"]`.

The same middleware owns the **human-message** path (P1-9) with the opposite three-state split; see [Human-message eviction](#human-message-eviction-p1-9) below.

**Tool-result reduction paths**

| Result                                                                                               | Action                                                                                                                         |
| ---------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| generic tool, text > `evict_threshold_chars` (20 000 chars)                                          | full text written to `SESSIONS_DIR/<session_id>/evicted/<tool_call_id>_<md5[:8]>.txt`; content replaced by a head/tail preview |
| `read_file` (P2-4)                                                                                   | file already on disk — content sliced to the first 4 000 chars + recovery notice, **no file written**                          |
| `write_file` / `patch_file` / `search_files` / `list_files` / `memory` / `skill_view` / `skill_list` | never evicted (`excluded_tools`); `read_file` is listed there too but is routed through the slice path above                   |

**Preview format** (`pub/func/message/eviction.py::build_preview`, `preview_head_lines=5`, `preview_tail_lines=5`):

```text
[evicted to: <path>]
--- head (5 lines) ---
<first 5 lines>
...
--- tail (5 lines) ---
<last 5 lines>
[full content: N chars, evicted at <ts>]

Use read_file(file_path='<path>', offset=0, limit=100) to read the full content in chunks.]
```

(`offset=0` is clamped to 1 by `read_file`'s `max(1, …)`, so the pointer is always valid.) The replacement is built with `model_copy`, so the message `id`, `status`, `name`, and `additional_kwargs` survive; multimodal non-text blocks are preserved and only the text portion is replaced.

**The three stores**

| Where                                        | What it holds                                                        |
| -------------------------------------------- | -------------------------------------------------------------------- |
| graph state / checkpointer / next model call | the preview only                                                     |
| MesMemory (`messages` table)                 | the full text, written by the inner persistence flush at tool return |
| `SESSIONS_DIR/<session_id>/evicted/`         | a byte-identical copy (`load_evicted()` / `read_file` retrieves it)  |

**Watermark safety.** `model_copy` also carries the inner flush's in-process `_db_persisted` marker, so the next model boundary skips the preview. When the raw write succeeded, the replacement's watermark key is additionally tombstoned — that covers a restart where the marker is lost and the preview's content fingerprint no longer matches the raw one. Either way no second row is written for the same logical message; when the raw write failed, nothing is tombstoned and the boundary retries with the preview content.

**Path safety & lifecycle.** `session_id` is validated as a single safe path segment (`config/path.py::is_safe_session_segment`); an empty / `.` / `..` / separator-containing id skips eviction without touching disk. `clear_session()` rmtree's the whole `SESSIONS_DIR/<session_id>/` folder, so eviction files are deleted together with the session. An already-previewed message is never evicted twice (idempotent marker check).

**Complementarity with the compression-time read_file clip** (`pub/func/message/target_truncation.py::_truncate_read_file_content`): this middleware covers tool execution, the compression path covers context pressure (head 30 % + tail 30 % of `max_tool_output_tokens = 500`, i.e. ~2 000 ASCII characters, with a parser-derived 1-based continuation offset). A later compression pass that re-clips an execution-sliced payload cannot parse the truncated JSON, so it deterministically falls back to its "re-read from the start" notice; the execution-time slice helper is itself idempotent. The two notices therefore never conflict — they are staged reductions of the same message.

#### Human-message eviction (P1-9)

A user can paste a huge plain-text payload (logs, documents, transcripts, code) that `MultimodalProcessor` does not govern — it only processes media attachments. DeepAgents' `FilesystemMiddleware` has a dedicated mechanism for this (`human_message_token_limit_before_evict`); this middleware ports it with a Sherry-specific split.

**Trigger (`before_model` / `abefore_model`).** Gate: `human_evict_enabled` AND the **last** message is a `HumanMessage` AND it carries no `lc_evicted_to` AND its extracted text length is **greater than** `human_evict_threshold_chars` (200 000 chars ≈ DeepAgents' 50 000-token default at 4 chars/token). Only the last message is ever checked, so a past user turn is never revisited. Because the `before_agent` chain (MultimodalProcessor) always runs before the model loop, tagging sees the final text with media hints already merged; the middleware's `before_model` node runs in list order before `ToolCallNormalize` / `SubagentCompletionDrainMiddleware`.

**Tagging + offload.** The full text is written to `SESSIONS_DIR/<session_id>/evicted/human-<msg_id|timestamp>.md` (via `evict_human_message`, `pub/func/message/eviction.py`), then the hook returns a partial state update `{"messages": [tagged]}` where `tagged = msg.model_copy(update={"additional_kwargs": {..., "lc_evicted_to": str(path)}})` — **content and id unchanged**, so the standard `add_messages` reducer replaces the message by id in place. No `REMOVE_ALL_MESSAGES` sentinel, no list rewrite, no prefix-cache invalidation from the state side. When `session_id` is unsafe (empty / `.` / `..` / separator) the hook skips without touching disk. The write happens before the tag, so a failed write never produces a dangling pointer; a payload whose 5+5-line preview would not be smaller than the original falls back to the char-budgeted preview (same chooser as the tool path, so a newline-free paste is offloaded too).

**Model view (`wrap_model_call` / `awrap_model_call`).** Every `HumanMessage` carrying `lc_evicted_to` is replaced in the **request only** by a preview built from the state text (`build_human_preview`): the eviction path, head/tail 5 lines each, and a `read_file(file_path=..., offset=0, limit=100)` recovery notice. `_build_evicted_content` keeps non-text blocks (images / audio / video) verbatim and replaces only the text block. The request is rebuilt with `request.override(messages=...)` — the same idiom Summarization uses — so the state is never mutated. If the eviction file is missing (session dir pruned, disk issue), the middleware **self-heals** by rewriting it from the state text; the write is refused unless the target is the session's own `evicted/` directory.

**The three stores — the opposite split from tool results**

| Where                                | Tool results (P0-2) | Human messages (P1-9)                                   |
| ------------------------------------ | ------------------- | ------------------------------------------------------- |
| graph state / checkpointer           | the preview only    | the **full text** + the `lc_evicted_to` tag             |
| MesMemory (`messages` table)         | the full text       | the **full text** (the tag does not filter persistence) |
| next model call (request view)       | the preview         | the preview (path + `read_file` hint)                   |
| `SESSIONS_DIR/<session_id>/evicted/` | byte-identical copy | byte-identical copy                                     |

Why the difference: the human message is persisted at the turn's first `after_model` boundary, so state must keep the full text for MesMemory to archive it (otherwise `message_search` and compression would only ever see the preview); the tool result is already flushed by the inner persistence layer at tool return, so state can hold the preview. The human message id never changes, so the persistence watermark is untouched and no second row is written. HITL and tool pairing have no interaction with `HumanMessage`s; the P1-2 overflow tail clip only stubs `ToolMessage`s, and `_filter_summary_messages` only drops `lc_source='summarization'` artifacts, compress-excluded reminders and role-switch control messages — neither destroys the tag or the pointer.

**Config** (`config/features/agent_side/tool_result_eviction.py`): `enabled=True`, `evict_threshold_chars=20_000`, `preview_head_lines=5`, `preview_tail_lines=5`, `eviction_subdir="evicted"`, `excluded_tools` (the 8 names above), `human_evict_enabled=True`, `human_evict_threshold_chars=200_000`, `human_preview_head_lines=5`, `human_preview_tail_lines=5`.

### LLMRetryMiddleware

**Module:** `agent/middlewares/llm_retry/core.py` · **Class:** `LLMRetryMiddleware(AgentMiddleware)` (plus `LLMRetryConfig`, `FallbackCandidate`, `ContentFilterError`)
**Hooks:** `wrap_model_call` / `awrap_model_call` only

Registered in the main agent **between `HumanInTheLoop` and `Summarization`**: inner relative to `MaxTokensBoostMiddleware` (it only sees genuine truncations that survived the boost re-calls) and outer relative to Summarization (the retry loop wraps the T4/T5 overflow-recovery ring from the outside). Not registered in the worker pipeline. When the state carries no `session_id`, the middleware is a passthrough.

Each handler call runs through a classify → act loop built on `pub/func/message/llm_error_classifier.py` — the `FailoverReason` enum (19 reasons), the `ClassifiedError` verdict (`retryable` / `should_compress` / `should_fallback` flags), and the 8-step priority pipeline `classify_api_error` — and backs off via `pub/func/retry_utils.py::jittered_backoff`.

**Retry semantics by `FailoverReason`**

| Class                                            | Reasons                                                                                                                                             | Action                                                                                                                                                                                      |
| ------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Retry with jittered backoff (`retryable=True`)   | `auth`, `rate_limit`, `overloaded`, `server_error`, `timeout`, `image_too_large`, `invalid_response`, `unknown`                                     | Up to `max_retries` re-calls; delay = `base_delay × 2^(attempt−1)` capped at `max_delay`, ±`jitter`, clamped to `[0.1, max_delay]`                                                          |
| Compress-delegate (`should_compress=True`)       | `context_overflow`, `payload_too_large`                                                                                                             | Re-raise immediately — Summarization's T4/T5 recovery ring owns overflow errors                                                                                                             |
| Multimodal skill fallback (`retryable=True`)     | `multimodal_not_supported`                                                                                                                          | Only during an auto-mode native attempt: cache the media families present as `unsupported`, rewrite the request onto the skill path, reset the retry budget and re-call; otherwise re-raise |
| Fallback (`should_fallback=True`, non-retryable) | `auth_permanent`, `billing`, `upstream_rate_limit`, `ssl_cert_verification`, `model_not_found`, `provider_policy_blocked`, `content_policy_blocked` | Switch to the next fallback candidate; chain exhausted → re-raise                                                                                                                           |
| Hard fail                                        | `format_error`                                                                                                                                      | Re-raise (no retry, no fallback)                                                                                                                                                            |

**Stale-streak circuit breaker (turn-scoped by default; `stale_giveup_scope="session"` is opt-in):** every timeout-classified failure — and every timeout-classified partial-stream-stub retry — increments the session-scoped `llm_stale_streak` in `state_register_mem`; any successful handler call resets it to 0. When the streak reaches `stale_giveup_threshold`, the next model call raises `RuntimeError("Provider unresponsive — aborting to avoid indefinite stall.")` **before** the LLM is invoked, ending a persistent provider stall. The streak resets at each turn start unless the session scope is selected.

**Model fallback chain:** `FallbackCandidate(provider, model_name, model)` entries are built by `models/LLMs/main_llm.py::build_fallback_chain()` from `FALLBACK_LLM_{i}_{PROVIDER,NAME,API_KEY,API_BASE}` env vars (i = 1…, stops at the first missing `NAME`; `PROVIDER` defaults to `openai`; candidates whose client cannot be constructed are skipped with a warning). The 1-based active index is sticky per session in `llm_fallback_index`: at the start of every model call the request is re-bound to the already-activated candidate via `request.override(model=...)`, and on a fallback-classified failure (or a content-filter flag) the next candidate is activated. With no `FALLBACK_LLM_*` configured (the default) the middleware is a plain bounded retry loop.

**Native-attempt attribution follows the serving model:** `MultimodalProcessor` records the env main-model key in `_multimodal_native_model` when an auto-mode native attempt starts. Every time the request is re-bound to a fallback candidate (sticky at call start or on activation), `_refresh_native_model_key` rewrites that key to `{candidate.provider}/{candidate.model_name}` — so a media rejection (or a silent-degradation hit) is cached against the model that actually served the call, and the worse candidate does not poison the env main model's cache entry. Outside an in-flight native attempt the method writes nothing.

**Silent-degradation evaluation:** after a successful handler call the middleware runs `_evaluate_silent_degradation` on the result. It only applies during an auto-mode native attempt; the per-turn flag is cleared either way (a stale flag must never authorize a fallback for a later call in the same turn). When `main_llm_silent_degradation_detection` is enabled and the reply self-reports media blindness (`media_pipeline/degradation.py::detect_media_blindness`), every media family present in the request is cached `"unsupported"` for the serving model — so later turns skip the native probe instead of silently answering without the media.

**Content-filter flag consumption:** the stream layer (`server/service/stream/dispatch.py`) sets `llm_content_filter_blocked` (explicit `finish_reason == "content_filter"`) or `llm_content_filter_terminated` (mid-stream safety cut). The middleware checks both flags after every handler call — on success or on a classified exception — clears them, and either re-binds to the fallback model or raises `ContentFilterError("Model declined to respond (safety refusal).")` when no candidate remains. `content_policy_blocked` never retries.

**Partial-stream stub consumption:** after a mid-stream network cut the stream layer sets `llm_partial_stream_stub` plus `llm_partial_stream_cause` (the preserved `FailoverReason` value, defaulting to `timeout`). The middleware consumes the flag after a successful handler call: the cut result is discarded and the handler is re-called once as a fresh attempt after backoff — never boosted with larger max_tokens. On stream turns (`is_stream_turn` flag) the re-call strips `request.config["callbacks"]` first and restores them in `finally` (the MaxTokensBoost strip → call → restore contract), so the already-streamed tokens are not duplicated. A timeout-classified cause bumps the stale streak. When the retry budget is exhausted, the middleware degrades gracefully and returns the current (partial) result.

**State keys (all in `state_register_mem`):** `llm_stale_streak`, `llm_fallback_index` (owned here); `llm_content_filter_blocked`, `llm_content_filter_terminated`, `llm_partial_stream_stub`, `llm_partial_stream_cause` (written by the stream layer, consumed here); `_multimodal_trying_native`, `_multimodal_native_model` (written by `MultimodalProcessor`, consumed here for the skill fallback).

### Summarization

**Module:** `agent/middlewares/summarization/core.py` · **Class:** `Summarization(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent` (counter reset), `wrap_model_call` / `awrap_model_call`

One of the innermost middleware layers — only `InvalidToolCallRepairMiddleware` (and `ExecutionAdvisorGate` when enabled) sits closer to the LLM. A from-scratch `AgentMiddleware` (**not** LangChain's `SummarizationMiddleware`): when the trigger fires, it compacts history with a budget-based cutoff — non-LLM strategies first, auxiliary-LLM summarization only when text degradation is safe. The `keep` parameter is accepted but unused; tail retention is budget-based: `clamp(context_window × 0.25, 2 000, 15 000)` tokens (`PRESERVE_RATIO` / `MIN_PRESERVE_TOKENS` / `MAX_PRESERVE_TOKENS`).

- **Lifecycle & routing:** the middleware now spans five trigger points (T1–T5) — T1 preflight (`before_agent` / `abefore_agent`), T2 pre-call dispatch (`wrap_model_call` / `awrap_model_call`), T3 post-response re-check on real (reported) tokens, and the T4 (413 Payload Too Large) / T5 (context overflow) error-recovery ring — and every trigger runs the four-route overflow decision (truncate / compact / both / pass), delegated to `pub/func/message/overflow_router.py`, `pub/func/message/tool_result_ttl.py`, `pub/func/message/tool_args_truncate.py` (tool-call args truncation), and `pub/func/message/llm_error_classifier.py`. State lives in session-scoped `summarization_*` keys (13 total, 11 reset per turn). Full docs: see the link row below.
- **Trigger semantics**: a clause is `("messages", N)` or `("tokens", N)`; a list of clauses is an **OR** — any clause firing starts compression. Main agent: `[("tokens", resolve_compression_threshold(main_llm_max_tokens, max_output_tokens, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])]`. Worker: `[("messages", 40), ("tokens", _compression_threshold_for_children(main_llm_max_tokens))]`. `COMPRESSION_TRIGGER_RATIO = 0.80` is only the unset-cap fallback.
- **Cutoff safety:** `_determine_cutoff` picks the cut point, then `_adjust_for_orphan_pairs` walks it backwards until no `ToolMessage` is separated from its `AIMessage` tool-call; when the last user turn accounts for ≥ 50 % of the estimated tokens (`LAST_TURN_RATIO_THRESHOLD = 0.5`), the last turn itself is compressed (the `self._compress_last_turn` flag) instead of being summarized away.
- **Anti-thrashing:** at most `MAX_TOTAL_COMPRESSION_ATTEMPTS = 5` compressions **per session** (not per turn); after `INEFFECTIVE_THRESHOLD = 2` consecutive ineffective attempts (effectiveness = message-count reduction or token reduction ≥ `MIN_EFFECTIVENESS_PCT = 0.05`) the LLM step is disabled (`summarization_skip_llm`) and only non-LLM strategies run. Counters live in `state_register_mem` under session-level `summarization_*` keys (compression count, ineffective streak, last tokens, last strategy, skip flag, recovery state, …).
- **Compression-time media offload:** before the discarded prefix is summarized, `offload_inline_media` (`summarization/media_offload.py`) rewrites its inline media (`data:` URLs, bare `base64` fields, raw bytes) to `SESSIONS_DIR/<session_id>/media/{sha256[:16]}{ext}` (content-hash deduplicated; the subdirectory is removed wholesale by `clear_session`) and replaces each block with an `[evicted to: <path>]` text pointer — the marker `_collect_evicted_refs` scans, so the path lands in `SummaryDoc.evicted_refs` and survives on the summary chain. Only the range being summarized is rewritten; the preserved tail keeps its media blocks untouched. Every failure is fail-open: an undecodable / unwritable block becomes `<media error="failed_to_offload" />`.
- **Truncation:** existing summary messages (identified by `additional_kwargs["lc_source"] == "summarization"`) longer than `SUMMARY_TOTAL_MAX_TOKENS = 4 000` tokens are re-truncated, keeping head 30 % / tail 30 % (`CONTENT_HEAD_RATIO` / `CONTENT_TAIL_RATIO`) with an omission marker.
- **Output:** the replacement messages are a `HumanMessage` / `AIMessage` **pair** — a neutral `"What did we do so far?"` followed by an `AIMessage` carrying `additional_kwargs={"lc_source": "summarization"}` — so the model never sees two consecutive same-role messages and no post-hoc pairing repair is needed.
- **Structured summary:** the auxiliary call goes through `with_structured_output(SummaryDoc, method="json_mode")` (`summarization/summary_doc.py`); the Markdown is code-rendered from the document and the capped document itself is stored on the AIMessage as `additional_kwargs["summary_doc"]` (the chained re-summarization feeds it back as `<prior-summary-json>`). Parse failures degrade to `json_repair`, then to the legacy free-form path; item caps are array slices (`completed[-5:]`, `key_decisions[-5:]`, `active_plan_notes[-20:]`, `evicted_refs[-20:]`), not a Markdown re-parse.
- `need_update_system_prompt=True` (main agent only): after a compression the system prompt is rebuilt — `build_system_prompt()` after reloading the memory store — and written back to both state registers under `system_prompt`. Both delivery paths (directly after compaction, and the anti-thrash gate path) skip the injection when the request already carries a `SystemMessage` with identical content — no `override`, no new `SystemMessage` — keeping the model-visible prefix byte-identical.
- **No persistence anymore:** the compression path writes nothing to MesMemory. Message persistence runs at every model boundary in `MessagePersistenceMiddleware`; the former `compaction_persistence.py` flush of the discarded prefix and its `_persist_discarded_messages_sync` / `_apersist_discarded_messages` call sites were removed.
- **Compression-time memory review:** `schedule_memory_review` (`summarization/background_reviews.py`) dispatches the MEMORY review on every compression, handed the messages about to be DISCARDED — the facts worth keeping are in those. In the default `cache_warm` mode `_execute_memory_review` sends that slice VERBATIM on the model configuration the turn just ran on (`_build_session_model`: the session's model override and thinking variant, or the env default), with the session's own system prompt and tool face. The compaction cut is a PREFIX cut, so `[tools][system prompt][discarded messages][review instruction]` reproduces the request prefix the main model just served — the provider answers from its prefix cache, so the review reads the real discarded text while paying cache-read prices for it and only the instruction is fresh input. `BACKGROUND_REVIEW_CONFIG["memory_review_mode"] = "digest"` folds the slice first (`digest_history`: recent 24 verbatim, older ones one truncated line each) for a provider that caches poorly or a small-window review model. Both guards hold, because the review runs exactly when the context is at its fullest: it is handed only the discarded slice — never the whole conversation — and it never blocks the turn. It runs as a fire-and-forget task under the BACKGROUND_REVIEW lane; while a review lock is held the compression skips dispatch entirely. Skill review is NOT on this path (it forks on plan completion — see below).

**Background-review sub-agents** (`agent/fork.py`): light forks built by ONE `build_fork_agent` (the same `create_agent` call for every review) and run under the BACKGROUND_REVIEW lane by `fork_agent`. Two passes exist, on two different triggers, two different models and two different tool barriers:

- `_MEMORY_REVIEW_PROMPT` (memory review): fired by the compression pipeline, on the MAIN model configuration rebuilt from the turn's own (`_build_session_model` — the cache-warm seam above), with the session's full tool face; its middleware carries `[ForkToolGate(), ToolCallNormalize(), ToolGuardrails(), IterationBudget(90)]`, and `ForkToolGate` rejects any tool whose metadata lacks `background_review: true`, so the review may only EXECUTE the tagged set (`memory`, `question`, plan mode). The face is full for prefix-cache parity while the gate is the execution barrier. The skills toolset is deliberately NOT tagged — skill extraction can never happen here.
- `_SKILL_REVIEW_PROMPT` (skill review): fired by the plan-COMPLETION hook (`PlanContinuationEnforcer.aafter_agent` → `maybe_trigger_skill_review`), on the AUXILIARY model (a light fork on `build_auxiliary_llm(temperature=0)`), with no conversation. Its tool face is bound to `skill_list` / `skill_view` / `skill_manage` only; knowledge and memory are absent. It snapshots `skills/auto`, runs the review, and the runtime judge (`skill_review.judge_skill_update`) checks grounded/reusable/trigger/quality. A rejected attempt restores the snapshot and retries with feedback; exhaustion records a failure marker without advancing the success fingerprint. It writes no knowledge or FACTS; `handoff-tree.json` remains the raw audit file.
- **Skill-review dedup:** `_detect_todo_all_complete` fires when every todo is `completed`/`cancelled` and the plan's **snapshot fingerprint** (`_plan_snapshot_hash`: id + content + status + plan_ref) differs from the one stored under `skill_review_snapshot_hash` after the last SUCCESSFUL pass — so an in-place edit of a completed todo re-extracts, an unchanged plan does not, and a failed pass retries on the next completion turn. Gates in front of it: the `BACKGROUND_REVIEW_CONFIG["skill_review_enabled"]` master switch, the `skill_review_lock`, and a running event loop.
- **Post-compression todo update:** when `compression_todo_update_enabled` (default on) is set and a compaction actually discards messages, the async path fire-and-forgets a dedicated background-review agent (`_COMPRESSION_TODO_PROMPT`) whose graph runs under a derived session key (`<id>::compression-todo`, so `IterationBudget` / `ToolGuardrails` state can never touch the main session) and whose tool set is exactly one metadata-marked `todo` shim (`todo_update: True`, admitted by `ForkToolGate(allowed_metadata_key="todo_update")`) bound to the main session. It reconciles the session todo list with the discarded slice — marking actually-finished items `completed` / `cancelled`, adding evidenced new work as `pending`, writing the COMPLETE list back via `todo`. It never blocks or fails compression; a per-session `compression_todo_update_lock` prevents overlapping runs and the sync path only schedules when an event loop is already running.

▶️ Full details: [wiki/summarization/README.md](../../wiki/summarization/README.md) · [中文](../../wiki/summarization/README.zh.md) · [한국어](../../wiki/summarization/README.ko.md) · [日本語](../../wiki/summarization/README.ja.md)

### MaxTokensBoostMiddleware

**Module:** `agent/middlewares/max_tokens_boost/core.py` · **Class:** `MaxTokensBoostMiddleware(AgentMiddleware)`
**Hooks:** `wrap_model_call` / `awrap_model_call`

Recovers from **tool-call truncation**: when a model call returns with
`finish_reason == "length"` (OpenAI) / `stop_reason == "max_tokens"` (Anthropic)
AND the response carries tool calls, the tool-call JSON was cut off. The
middleware re-calls the handler inside `wrap_model_call` / `awrap_model_call`
with a boosted `max_tokens = base × 2^attempt` (capped at 32768; max 3 retries)
so the model can emit the complete tool-call payload. The boost base resolves
through three layers — first positive value wins:

1. the call's own `request.model_settings["max_tokens"]` — the actual current
   limit, so the boost never restarts from a lower default when the call was
   configured higher;
2. the `MAIN_LLM_OUTPUT_MAX_TOKEN` environment variable (default 8192);
3. the hardcoded 8192 default.

The truncated intermediate result is discarded — the agent
loop only sees the final result, so nothing truncated reaches the checkpointer
and the IterationBudget is charged once per outer model call.

- **Text-only truncation** (no tool calls) is NOT handled here — the
  service-layer `StreamTurn` outer loop owns it (continuation HumanMessage).
- **Streaming re-calls strip callbacks**: the truncated first-call tokens
  already streamed to the client; before each re-call the middleware removes
  `request.config["callbacks"]` so no duplicate output is produced, and
  restores the original callbacks in `finally` (even on exception). The
  streaming/non-streaming decision reads the `is_stream_turn` flag that
  `StreamTurn.run()` sets per session — children (ainvoke) never carry it and
  always take the non-streaming path.
- `_extract_ai_message` handles both bare `AIMessage` results and
  `ModelRequest`-shaped response objects carrying `.messages`.
- **Thinking-budget interaction:** when `MAIN_LLM_ENABLE_THINKING=true`,
  `models/LLMs/main_llm.py::apply_thinking_budget` pre-inflates the request's
  `max_tokens` to `OUTPUT_MAX_TOKEN + thinking budget` (sharing the
  `MAIN_LLM_OUTPUT_MAX_TOKEN` env / 8192 default with this middleware), so the
  layer-1 boost base already starts above the thinking-inflated output cap.
- **Service-layer diagnostics:** on a stream failure,
  `server/service/stream/diag.py` counts chunks/bytes and time-to-first-chunk
  and appends the summary to the re-raised exception — complementary
  observability to the middleware-level recovery above.

### InvalidToolCallRepairMiddleware

**Module:** `agent/middlewares/invalid_tool_call_repair/core.py` · **Class:** `InvalidToolCallRepairMiddleware(AgentMiddleware)`
**Hooks:** `wrap_model_call` / `awrap_model_call`

Salvages **tool calls whose arguments failed to parse as JSON**. `langchain_core`'s
`default_tool_parser` files such a call into `AIMessage.invalid_tool_calls` (the raw
string as `args`, `error=None`) and leaves `tool_calls` empty — and the agent loop
routes on `tool_calls` only, so a message whose ONLY call is invalid looks like a
call-less final answer and **the turn ends silently** (an eval run (20261017_003529):
the model's `terminal` call had an unquoted shell command, the turn ended after 14.7 s
with zero edits, and the model's own text said it would continue).

Registered LAST in `_build_middlewares` — the innermost `wrap_model_call` layer,
closest to the raw model call — so the graph state, the checkpointer and
`MessagePersistenceMiddleware` all see the REPAIRED message; every outer retry
(LLMRetry / Summarization T4-T5) re-enters this layer and the repair is idempotent.

- **Repair (syntax-only, `repair.py`)**: a trailing unquoted string value
  (`{"commands": cd /repo && git log}`) is re-quoted **byte for byte**; trailing
  commas are dropped string-aware; ambiguous shapes (an unquoted middle value, a
  JSON-token start such as `{` / `[` / `true`, key-like tokens inside the swallowed
  value) are refused. The repaired call keeps its original `id`/`name` and joins
  `tool_calls`, so the `tool_start` frame the client already received pairs with the
  execution result and the tool card settles. Truncation-shaped misses
  (`finish_reason` in `length` / `max_tokens`) are left to
  `MaxTokensBoostMiddleware` — the boosted re-call, not a quote fix, is the right
  recovery there.
- **Resend (bounded)**: when repair fails and no valid call remains — the only shape
  where the turn would end — the model is re-called with a corrective
  `HumanMessage` appended to the REQUEST only (`request.override`, never state,
  never persistence), bounded by `INVALID_TOOL_CALL["resend_max_retries"]` (2;
  0 disables). The streaming callbacks are stripped for the retry exactly like
  `MaxTokensBoostMiddleware` does, so the recovered tokens are not streamed twice.
- **Never bypasses a gate**: repaired calls go through the full `wrap_tool_call`
  chain (ToolGuardrails / PathGuard / HITL / sandbox) like any other call.
- **Always-on, in both chains**: a member of `scaffolding._MAIN_REQUIRED` (the
  required middleware set in `scaffolding`) and of
  `scaffolding._SUBAGENT_REQUIRED` (children carry it as the innermost wrap layer
  too). Unrepairable entries are logged (WARNING, the raw-args preview capped by
  `INVALID_TOOL_CALL["log_args_chars"]`) and recorded as an `invalid_tool_call`
  trajectory event.

### ThinkingControlMiddleware

**Module:** `agent/middlewares/thinking_control/core.py` · **Class:** `ThinkingControlMiddleware(AgentMiddleware)`
**Hooks:** `wrap_model_call` / `awrap_model_call`

Per-session thinking control. The client's toolbar control (`PUT
/sessions/thinking`) persists a per-session flag in the state registers; on
every model call this middleware reads the flag (mem-only — no blocking I/O on
the event loop) and, when the user made an explicit choice, swaps
`request.model` for the matching client variant built by
`build_main_llm(thinking=..., thinking_level=...)`:

- boolean flag → thinking on/off variant; an unset flag passes the request
  through untouched (the `MAIN_LLM_ENABLE_THINKING` env default applies);
- any of the **seven level tokens** (`off` / `minimal` / `low` / `medium` /
  `high` / `xhigh` / `max`, the shared `EXTENDED_THINKING_LEVELS` enum) → an
  explicit level. Levels are DECLARATIVE now: `models/LLMs/reasoning_payload.py`
  resolves a per-model map (pi-style `thinkingLevelMap` + `thinkingFormat`) and
  **clamps** the request onto the nearest level the model accepts (the client's
  picker is driven by `GET /sessions/thinking`'s `levels` list, so an
  unsupported level is never offered), instead of sending it and learning from
  a 400. `thinking_control_mode()` still reports `"levels"` for the glm-5
  series and `"on_off"` otherwise.
  A session may also carry a **custom wire mapping** (`PUT /sessions/thinking/custom`:
  `{wire_field, wire_format, level_map, thinking_budgets?}`) — the escape hatch for a
  provider no built-in format covers. It overrides the declarative map entirely
  (the engine writes the level's value at the dotted `wire_field`, or reuses a
  named format's shape), is validated at the API boundary (lowercase dotted path,
  alphanumeric values, at least one level, budgets positive and under the context
  window), parks/promotes like every other per-session control, and rides into the
  model-call variant AND the memory review's cache-warm rebuild. Anthropic gets an
  adaptive branch (`thinking.type: "adaptive"` + `output_config.effort` for the
  4.5+/4.6 models, the legacy token budget otherwise), Bedrock splits Claude
  (`additional_model_request_fields`) from GPT (`reasoning_effort`), and the
  thinking headroom scales per level through `REASONING_BUDGET["thinking_budgets"]`
  (a plain ON keeps the family default).

Disable ladder: gateways whose server default is thinking ON need an explicit
disable payload, but ALWAYS-THINK models (glm-5 series, verified live
2026-09: glm-5.3-flash rejects `disabled` with error code 1210
"该模型始终思考，不支持关闭思考") cannot turn thinking off. On that rejection
the off request is retried once with the minimum thinking level (`low`) and
the learned capability is cached for the process, so later off calls skip the
failed rung. Variant builds fail open (env-default model) and variants are
cached per state on the calling loop.

The write path (`server/service/session/settings.py`) rejects changes
while the session has a turn in progress (`detect_state` signals plus live
input-queue rows, under the queue's per-session lock) so a running turn never
switches model variants mid-flight.

### OutputRepetitionGuard & RepetitionGuardWrapper

**Module:** `agent/middlewares/output_repetition_guard/core.py` · **Class:** `OutputRepetitionGuard(AgentMiddleware)`
**Hooks:** `before_agent` / `abefore_agent`, `wrap_model_call` / `awrap_model_call`

Post-hoc output-repetition detector with `WARN → HALT` escalation. Exported from `agent.middlewares.output_repetition_guard.core` and re-exported by `agent/middlewares/__init__.py`; registered in **both** the main agent (per-call interception, complementing the wrapper below) and the worker pipeline.

For the main agent the same detection runs through **`RepetitionGuardWrapper`** (`agent/wrapper/repetition_guard.py`), which wraps the compiled graph and intercepts at stream level (plus an `ainvoke` post-hoc backstop), reusing the same state keys and defaults. Both registrations pass `phantom_stream_guard=True`.

**Detection layers**

- **Cross-call repetition** — MD5 of the last `_TAIL_CHARS = 500` characters of visible output, compared against a rolling history (`_MAX_HISTORY = 30`). At `warn_after = 2` identical outputs → WARN (`AIMessage` nudge); at `max_identical_outputs = 3` → HALT with a terminal `AIMessage` and a sticky halted flag.
- **Internal repetition** — within a single output:
  - duplicate sentence/line ratio > `internal_repeat_ratio = 0.6` (with ≥ `internal_min_lines = 6` segments);
  - a character run of ≥ `char_run_min = 8` identical non-whitespace characters;
  - a short phrase (2–10 characters) repeated ≥ 5 times.

  Internal warnings fire once per label per session.

- Contents shorter than `_MIN_CONTENT_LENGTH = 20` characters are skipped; model responses that contain tool calls are skipped entirely (they are re-checked after the tool loop).
- **Reasoning is tracked separately** (`reasoning_content` / `reasoning` / `reasoning_text` in `additional_kwargs`, plus inline `<think>` / `<thinking>` / `<reasoning>` blocks, which are extracted and stripped from the visible content).

**Stream-layer cutting** is owned by `RepetitionGuardWrapper` (`agent/wrapper/repetition_guard.py`), which intercepts the graph's `astream` and reuses this module's internal-repetition detector, the same per-session internal-warn dedupe gate, and the shared `_STREAM_WARNING` text.

**Worker cleanup:** `SESSION_STATE_KEYS` (six keys) are deleted from `state_register_mem` when the child session finishes.

### ContextLimitGuardWrapper

**Module:** `agent/wrapper/context_limit.py` · **Class:** `ContextLimitGuardWrapper`

A graph wrapper (like `RepetitionGuardWrapper`), **not** a middleware. `agent/core.py` applies the default wrapper chain from the pluggable registry (`agent/wrapper/registry.py::apply_graph_wrappers`, innermost first), so the compiled graph becomes `ContextLimitGuardWrapper(RepetitionGuardWrapper(graph))` — ContextLimit sits **outside** the repetition guard and sees stream chunks before repetition filtering. It closes the middlewares' streaming blind spot: middlewares never see mid-stream chunks, and a post-response overflow signal cannot retroactively compact the context.

**Defense 1 — model-call boundary force-compress:** real `usage_metadata` input/output tokens are captured from the `messages` chunks; at each model-call boundary (`updates` mode) and at stream end, both the current call (`input_tokens` alone) and the predictive view (`input + output`, since the output becomes the next call's input) are checked against `COMPRESSION_TRIGGER_RATIO` (80 %) of the context window. At/over the threshold, Summarization's force-recovery key (`summarization_force_recovery`) is set in `state_register_mem` so the next pre-call check compresses instead of being skipped by the cooldown / attempt-cap anti-thrash gates.

**Defense 2 — mid-stream output budget:** accumulated model text is estimated with the tokenizer-free, CJK-aware `estimate_text_tokens` helper (CJK characters `// 2`, other characters `// 4` — pure-ASCII text degenerates to the legacy `len // 4`) and checked every `check_interval = 20` chunks; once the estimate exceeds `output_cut_ratio = 0.20` of the window, further text chunks stop being forwarded to the client (tool-call chunks still pass) and a one-time truncation marker (`"[System notice: the response exceeded the mid-stream output budget and was truncated.]"`) is emitted instead. The graph still accumulates the full `AIMessage` — the truncated tail is exactly what the next compression pass removes.

`ainvoke` delegates untouched (Summarization's T1–T3 triggers already cover the non-streaming path); unknown attributes delegate to the inner graph. Constructor: `(inner, context_window, output_cut_ratio=0.20, check_interval=20)` — `context_window` is `MAIN_LLM_MAX_TOKEN`, the same source Summarization's trigger uses.

---

## Shared State System

All cross-call middleware state is session-scoped and lives in two registers plus a timer registry:

| Register                                    | Backing                               | Notes                                                                                                |
| ------------------------------------------- | ------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `state_register_mem` (`StateRegisterMeM`)   | In-memory dict                        | Volatile; an `_initialized` guard resets it once per process start                                   |
| `state_register_db` (`StateRegisterDB`)     | SQLite (`src/data/state_register.db`) | Survives restarts; `clear_session` is not supported (returns `False`); exposes `get_all_session_ids` |
| `timer_call_register` (`TimerCallRegister`) | Asyncio timers                        | `register(session_id, name, callback, args, minutes 1–60, execute_now=False)`                        |

Common interface (`runtime/session/state_register.py`): `set_state`, `get_state`, `get_all_states`, `delete_state`, `clear_session`, `has_session`, `has_key`, `update_states`.

### Namespace Convention

| Key(s)                                                                                                                                      | Owner                                                                                               | Register |
| ------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- | -------- |
| `system_prompt`                                                                                                                             | system_prompt_injection / Summarization                                                             | mem + db |
| `skill_review_fired`                                                                                                               | plan-completion trigger (PlanContinuationEnforcer → `summarization/background_reviews.py`)                      | db       |
| `skill_review_snapshot_hash`                                                                                                                  | plan-completion trigger — fingerprint of the last extracted plan (id + content + status + plan_ref) | db       |
| `background_review_memory_lock`, `skill_review_lock`                                                                                    | background-review forks (compression memory review / plan-completion extraction)                                | mem      |
| `iteration_budget`, `iteration_budget_used`                                                                                                 | IterationBudget                                                                                     | mem      |
| `step_output_schema` | spawn lifecycle (write/clear per run) → StructuredOutputInjectMiddleware (read) | mem + db |
| `tool_guardrail_state`                                                                                                                      | ToolGuardrails                                                                                      | mem      |
| `summarization_*` keys (compression counters, ineffective streak, last tokens/strategy, skip-LLM flag, recovery state, last user question)  | Summarization                                                                                       | mem      |
| `heartbeat_iter`, `heartbeat_tool`, `heartbeat_stale`, `heartbeat_killed`, `heartbeat_skip`, `_last_heartbeat_iter`, `_last_heartbeat_tool` | HeartbeatStaleness                                                                                  | mem      |
| OutputRepetitionGuard keys (`SESSION_STATE_KEYS`, six)                                                                                      | OutputRepetitionGuard / RepetitionGuardWrapper                                                      | mem      |
| `llm_stale_streak`, `llm_fallback_index`                                                                                                    | LLMRetryMiddleware                                                                                  | mem      |
| `_multimodal_trying_native`, `_multimodal_native_model`                                                                                     | MultimodalProcessor (written) → LLMRetryMiddleware (consumed)                                       | mem      |
| `llm_content_filter_blocked`, `llm_content_filter_terminated`                                                                               | stream layer (written) → LLMRetryMiddleware (consumed)                                              | mem      |
| `llm_partial_stream_stub`, `llm_partial_stream_cause`                                                                                       | stream layer (written) → LLMRetryMiddleware (consumed)                                              | mem      |
| `summarization_force_recovery`                                                                                                              | ContextLimitGuardWrapper (written) → Summarization (consumed)                                       | mem      |
| `hitl:`-prefixed keys (`_STATE_PREFIX = "hitl"`)                                                                                            | HumanInTheLoop                                                                                      | mem      |

---

## Configuration

### Environment & Config Knobs

| Knob                                                | Where                              | Effect                                                                                                                                                                                                                                   |
| --------------------------------------------------- | ---------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `MAIN_LLM_MAX_TOKEN`                                | `.env` → `models/LLMs/main_llm.py` | Main-agent Summarization trigger = 80 % of this value; also passed as `main_llm_context_window` and as `ContextLimitGuardWrapper.context_window`. Must be >= 200000 (200K): the token guard blocks startup and graph building below this |
| `MAIN_LLM_OUTPUT_MAX_TOKEN`                         | `.env` → `models/LLMs/main_llm.py` | Output-token budget (default 8192): layer 2 of MaxTokensBoost's boost base, and the base that thinking-budget inflation adds to                                                                                                          |
| `FALLBACK_LLM_{i}_{PROVIDER,NAME,API_KEY,API_BASE}` | `.env` → `build_fallback_chain()`  | Model fallback chain candidates for `LLMRetryMiddleware` (i = 1…, stops at the first missing `NAME`)                                                                                                                                     |

### Feature Config (`config/features/agent_side/`)

Middleware tuning lives in per-object TypedDict modules — the env only supplies the two LLM budgets above. Knobs consumed by this layer:

| Module                    | Knobs                                                                                                                                                                                                                             |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `iteration_budget.py`     | `main_agent_max_iterations=210`, `executor_max_iterations=150`, `explore_max_iterations=120`, `default_max_iterations=120`                                                                                                               |
| `media_pipeline.py`       | `main_llm_native_multimodal="auto"` (`"true"` / `"false"` / `"auto"`; any other value takes the fail-safe skill path), `main_llm_silent_degradation_detection=True`, `max_media_bytes=20 MiB`, `multimodal_temp_retention_days=7` |
| `summarization.py`        | `compression_trigger_ratio=0.80` plus the preserve/attempt/cooldown/threshold constants read by `Summarization` and `summarization/background_reviews.py`                                                                                     |
| `tool_result_eviction.py` | `enabled=True`, `evict_threshold_chars=20 000`, preview head/tail 5, `human_evict_enabled=True`, `human_evict_threshold_chars=200 000`                                                                                            |
| `tool_guardrails.py`      | the pathology thresholds and recovery defaults listed in the ToolGuardrails section                                                                                                                                          |
| `heartbeat_staleness.py`  | `heartbeat_interval_minutes=1`, `stale_cycles_idle=7`, `stale_cycles_in_tool=20`                                                                                                                                                  |
| `repetition_guard.py`     | `max_identical_outputs=3`, `warn_after=2`, `internal_repeat_ratio=0.6`, `internal_min_lines=6`, `char_run_min=8`, `tail_chars=500`, `max_history=30`                                                                              |
| `max_tokens_boost.py`     | `base_max_tokens` (`MAIN_LLM_OUTPUT_MAX_TOKEN`, default 8192), `default_max_tokens=8192`, `max_cap=32 768`, `max_retries=3`                                                                                                       |
| `llm_retry.py`            | `max_retries=10`, `base_delay=2.0`, `max_delay=60.0`, `jitter=0.3`, `stale_giveup_threshold=5`                                                                                                                                     |
| `context_guard.py`        | `output_cut_ratio=0.20`, `check_interval=20`                                                                                                                                                                                      |
| `subagent_infra.py`       | `completion_coalesce_enabled=True` (same-flow completion coalescing; default on)                                                                                                                                                   |

> **Related but separate:** per-tool timeouts are module constants bound to the feature registry (`TOOLS_TIMEOUTS` in `config/features/agent_side/tools_timeouts.py`) — `WEB_SEARCH_TIMEOUT = 15` (`agent/tools/web/web_search.py`), `TERMINAL_TIMEOUT = 120` (`agent/tools/terminal/_internal/constants.py`), `PYTHON_REPL_TIMEOUT = 120` (`agent/tools/python_repl.py`; it follows the terminal's default and the child process is killed on expiry). `TOOL_CALL_TIMEOUT_MINUTES` (default 5) is a `sherry.jsonc` setting plumbed through `config/sherry_settings.py` and exposed by the config service, but **no tool-execution path consumes it** — it is not an active timeout knob. The summarization pipeline reads its constants from `config/features/agent_side/summarization.py`.

### Example Builder Configuration (abridged)

Not every registered middleware is shown here — see [Middleware Chain](#middleware-chain) for the full main-agent list.

```python
from langchain.agents import create_agent
from agent.middlewares import (
    system_prompt_injection,
    MultimodalProcessor,
    IterationBudget,
    ToolGuardrails,
    ToolCallNormalize,
    HeartbeatStaleness,
    HumanInTheLoop,
    HITLConfig,
    Summarization,
)

agent = create_agent(
    model=main_llm,
    tools=tools,
    middleware=[
        system_prompt_injection,  # @dynamic_prompt: system prompt injection
        MultimodalProcessor(),  # multimodal input normalization
        IterationBudget(210),  # per-turn call budget
        ToolGuardrails(),  # failure-pathology detection
        ToolCallNormalize(),  # tool_use/tool_result repair
        PathGuard(),  # path-argument screening
        HeartbeatStaleness(),  # stuck-turn watchdog
        HumanInTheLoop(HITLConfig()),  # approval gates
        Summarization(  # context compaction (inner, above InvalidToolCallRepair)
            need_update_system_prompt=True,
            model=auxiliary_llm,
            main_llm_context_window=main_llm_max_tokens,
            trigger=[("tokens", int(main_llm_max_tokens * COMPRESSION_TRIGGER_RATIO))],
        ),
    ],
)
```

### Per-Middleware Parameters

| Middleware                 | Parameter                         | Default                                                                                       | Registered value                                    |
| -------------------------- | --------------------------------- | --------------------------------------------------------------------------------------------- | --------------------------------------------------- |
| `IterationBudget`          | `max_iterations`, `floor`          | `120`, `1`                                                                                   | `210` (main, floor `210`) / `150` (executor, floor `120`) / `120` (worker, floor `120`) |
| `Summarization`            | `need_update_system_prompt`       | `False`                                                                                       | `True` (main)                                       |
| `Summarization`            | `model`                           | required                                                                                      | `auxiliary_llm`                                     |
| `Summarization`            | `main_llm_context_window`         | required                                                                                      | `main_llm_max_tokens`                               |
| `Summarization`            | `trigger`                         | required                                                                                      | see [Middleware Chain](#middleware-chain)           |
| `Summarization`            | `keep`                            | required                                                                                      | `("messages", 10)` (accepted but unused)            |
| `ToolGuardrails`           | `config: ToolCallGuardrailConfig` | defaults above                                                                                | defaults                                            |
| `HumanInTheLoop`           | `config: HITLConfig`              | defaults above                                                                                | defaults                                            |
| `HeartbeatStaleness`       | (defaults)                        | interval 1 min, idle 7 / in-tool 20                                                           | defaults                                            |
| `OutputRepetitionGuard`    | (defaults)                        | 3 / 2 / 0.6 / 6 / 8                                                                           | defaults                                            |
| `MaxTokensBoostMiddleware` | (env)                             | base: request `max_tokens` → `MAIN_LLM_OUTPUT_MAX_TOKEN` (8192) → 8192, cap 32768, 3 retries  | defaults                                            |
| `LLMRetryMiddleware`       | `config: LLMRetryConfig`          | `max_retries=10`, `base_delay=2.0`, `max_delay=60.0`, `jitter=0.3`, `stale_giveup_threshold=5` | defaults (+ `fallback_chain` from `FALLBACK_LLM_*`) |

---

## Lifecycle & Data Flow

### Single Turn (Detailed)

```
user turn arrives
│
├─ before_agent (list order)
│   MultimodalProcessor → IterationBudget → ToolGuardrails → OutputRepetitionGuard
│   → HeartbeatStaleness → HumanInTheLoop → Summarization
│   · MultimodalProcessor  persist media, then keep the native blocks or attach skill hints (config / capability cache)
│   · IterationBudget  reset budget counters
│   · ToolGuardrails  reset per-turn guard state
│   · OutputRepetitionGuard  reset per-turn repetition state
│   · HeartbeatStaleness  reset keys + start 1-min heartbeat timer
│   · HumanInTheLoop  reset per-turn interrupt flags
│   · Summarization  reset compression counters
│
├─ loop: model call
│   ├─ before_model
│   │   · ContextEvictionMiddleware  tag the trailing oversized HumanMessage (P1-9)
│   │   · ToolCallNormalize  sanitize_tool_use_result_pairing + RemoveMessage rewrite
│   │   · SubagentCompletionDrainMiddleware  drain queued completion carriers
│   │   · TaskIntentMiddleware  task-intent / plan-active steering (first call of the turn)
│   ├─ wrap_model_call (outermost → innermost)
│   │   · system_prompt_injection  inject system prompt (decorator calls request.override)
│   │   · MultimodalProcessor  auto mode only: replace unsupported media blocks with text placeholders (request copy)
│   │   · IterationBudget  consume 1; terminal AIMessage when exhausted
│   │   · ContextEvictionMiddleware  replace evicted human messages with previews (P1-9)
│   │   · OutputRepetitionGuard  per-call repetition interception
│   │   · MaxTokensBoostMiddleware  re-call on truncated tool calls
│   │   · HeartbeatStaleness  raise HeartbeatTimeoutError if killed; else heartbeat_iter += 1
│   │   · LLMRetryMiddleware  breaker check; classified retry w/ backoff; fallback /
│   │                        content-filter / partial-stream-stub flag consumption
│   │   · Summarization  maybe compact history (non-LLM strategies + auxiliary LLM), anti-thrash counters
│   ├─ LLM responds
│   └─ after_model (reverse list order; persistence runs first)
│       · MessagePersistenceMiddleware  flush new human/ai/tool messages to MesMemory (watermark write-once)
│       · HumanInTheLoop  policy checks; interrupt() where required; block → error ToolMessage
│
├─ loop: tool calls (per call)
│   └─ wrap_tool_call
│       · ToolGuardrails  pre-check block/halt → run → evaluate → warn/block/halt
│       · ContextEvictionMiddleware  replace the raw result with the evicted/sliced view
│       · PathGuard  reject traversal / hard-denied path args before the tool runs
│       · HeartbeatStaleness  raise if killed; set heartbeat_tool, clear after return
│       · HumanInTheLoop  reject calls with denied/timed-out approval
│       · MessagePersistenceMiddleware  flush the returned ToolMessage(s) to MesMemory
│         (innermost wrap layer; HITL denials bypass it and persist at the next boundary)
│
└─ after_agent (reverse order)
    HeartbeatStaleness → MultimodalProcessor → PlanContinuationEnforcer
    · HeartbeatStaleness  stop heartbeat timer
    · MultimodalProcessor  clean mutil_temp (> 7 days / non-numeric stems)
    · PlanContinuationEnforcer  fire-and-forget a continuation prompt if todos remain
    · (system_prompt_injection overrides no lifecycle hooks; message persistence
       runs in its own after_model hook and the memory-review / skill-review
       background reviews fire inside Summarization's compact path instead.)
```

---

## Writing a Custom Middleware

Subclass `AgentMiddleware` and override only the hooks you need (signatures from the installed `langchain 1.3.9` — state hooks receive `(state, runtime)`, wrap hooks receive `(request, handler)`):

```python
from langchain.agents.middleware import AgentMiddleware


class MyMiddleware(AgentMiddleware):
    """Runs once per turn, before and after the whole loop."""

    def before_agent(self, state, runtime):
        # return a state update dict, or None
        return None

    def after_agent(self, state, runtime):
        return None

    def wrap_model_call(self, request, handler):
        # inspect/modify `request`, then delegate to `handler(request)`
        return handler(request)

    def wrap_tool_call(self, request, handler):
        return handler(request)
```

Async variants follow the `a` prefix convention: `abefore_agent`, `aafter_agent`, `awrap_model_call`, `awrap_tool_call`, etc. Keep wrap hooks cheap and side-effect-light — they run on **every** model/tool call, and in this codebase the first registered middleware is the outermost wrap layer.

---

## Appendix

### File Layout

```
agent/middlewares/
├── __init__.py                  # public exports
├── base.py                      # require_session_id / args_hash helpers
├── llm_capability_cache.py      # process-level native multimodal capability cache
├── context_eviction/            # ContextEvictionMiddleware (P0-2/P2-4 + P1-9)
│   ├── __init__.py              # exports ContextEvictionMiddleware
│   └── core.py                  # ContextEvictionMiddleware
├── system_prompt/               # @dynamic_prompt system-prompt injection
│   ├── __init__.py              # exports system_prompt_injection only
│   └── core.py                  # system_prompt_injection + _get_and_reload_system_prompt
├── heartbeat_staleness/         # HeartbeatStaleness
│   ├── __init__.py              # exports HeartbeatStaleness
│   ├── core.py                  # HeartbeatStaleness
│   └── loop_watchdog.py         # process loop-liveness watchdog
├── humanInTheLoop/              # HumanInTheLoop + HITLConfig (has its own README)
│   ├── __init__.py              # exports HumanInTheLoop, HITLConfig
│   ├── types.py                 # enums + config dataclass (_STATE_PREFIX = "hitl")
│   ├── detection.py             # hard-line / dangerous command patterns
│   ├── approval.py              # ApprovalPipeline
│   ├── approval_scope.py        # operator-scope resolution for persistent approvals
│   ├── approval_store.py        # ToolApprovalStore (SRC_DIR/data/approvals.json, CAS)
│   ├── gates.py                 # WriteApprovalGate, InterruptManager, MCPElicitationConsent,
│   │                            # KanbanTriage, PairingStore, SlashConfirm
│   ├── strategies.py            # ToolApprovalHandler branches + ApprovalHandlerRegistry
│   └── core.py                  # HumanInTheLoop
├── iteration_budget/            # IterationBudget
│   ├── __init__.py              # exports IterationBudget
│   └── core.py                  # IterationBudget
├── llm_retry/                   # LLMRetryMiddleware (+ LLMRetryConfig, FallbackCandidate, ContentFilterError)
│   ├── __init__.py              # exports LLMRetryMiddleware
│   └── core.py                  # LLMRetryMiddleware, LLMRetryConfig, FallbackCandidate,
│                                # ContentFilterError
├── max_tokens_boost/            # MaxTokensBoostMiddleware (tool-call truncation re-call)
│   ├── __init__.py              # exports MaxTokensBoostMiddleware
│   └── core.py                  # MaxTokensBoostMiddleware
├── media_pipeline/              # MultimodalProcessor
│   ├── __init__.py              # exports MultimodalProcessor
│   ├── core.py                  # MultimodalProcessor
│   ├── degradation.py           # silent-degradation detector (self-reported blindness)
│   ├── fallback.py              # skill-path fallback (media hints + request rewrite)
│   ├── media_handlers.py        # per-media-type strategies + MediaPaths (+ size cap)
│   ├── scrub.py                 # per-request unsupported-media block scrub
│   └── mixins.py                # BeforeAgentHooksMixin / AfterAgentHooksMixin (shared)
├── message_persistence/         # MessagePersistenceMiddleware
│   ├── __init__.py              # exports MessagePersistenceMiddleware
│   ├── core.py                  # MessagePersistenceMiddleware (after_model / aafter_model)
│   └── prepare.py               # persistence batch filters + HITL denial re-pairing
├── output_repetition_guard/     # OutputRepetitionGuard
│   ├── __init__.py              # exports OutputRepetitionGuard
│   ├── core.py                  # OutputRepetitionGuard (re-exported by __init__.py)
│   ├── repetition_detectors.py  # pure repetition-detection primitives
│   └── repetition_state.py      # session-scoped repetition state helpers
├── path_guard/                  # PathGuard (path-argument screening for tool calls)
│   ├── __init__.py              # exports PathGuard only
│   └── core.py                  # PathGuard
├── structured_output_inject/    # StructuredOutputInjectMiddleware
│   ├── __init__.py              # exports StructuredOutputInjectMiddleware
│   └── core.py                  # StructuredOutputInjectMiddleware
├── subagent_completion_drain/   # SubagentCompletionDrainMiddleware
│   ├── __init__.py              # exports SubagentCompletionDrainMiddleware
│   └── core.py                  # SubagentCompletionDrainMiddleware
├── summarization/               # Summarization
│   ├── __init__.py              # exports Summarization
│   ├── core.py                  # Summarization
│   ├── compression.py           # compression application: cutoff + non-LLM strategy pipeline (under-lock)
│   ├── overflow.py              # T1–T5 overflow routing + provider-error recovery ring
│   ├── summary_generation.py    # LLM summary prompt/chain/fallback + recovery-context extraction
│   ├── thrash.py                # anti-thrash counters, cooldown bookkeeping, degradation monitor
│   ├── state_aliases.py         # short aliases for the summarization state keys (StateKey values)
│   ├── summarization_components.py # shared Summarization helpers (_FORCE_RECOVERY_KEY etc.)
│   ├── compaction_lock.py       # SQLite compaction lock (TTL, fail-open)
│   ├── media_offload.py         # compression-time inline-media offload
│   ├── background_reviews.py    # re-export facade for the split review modules
│   ├── _common.py               # shared text/rendering helpers
│   ├── background_scaffold.py   # shared review-agent scaffolding
│   ├── memory_review.py         # compression-time memory review + consolidation
│   ├── session_end_salvage.py   # session-end memory salvage
│   ├── handoff_tree.py          # handoff aggregation + plan context
│   ├── skill_review_runner.py   # plan-completion skill review
│   ├── ptc_compile.py           # PTC replay-script compilation
│   └── compression_todo.py      # post-compression todo reconciliation
│   ├── plan_context.py          # active-plan detection for the skill review
│   └── summary_doc.py           # SummaryDoc schema + deterministic Markdown renderer
├── task_intent/                 # TaskIntentMiddleware
│   ├── __init__.py              # exports TaskIntentMiddleware
│   └── core.py                  # TaskIntentMiddleware
├── reminder_catalog/            # DynamicReminderMiddleware (+ the reminder sources)
│   ├── __init__.py              # exports + registers the default sources
│   ├── core.py                  # the catalogue: register / resolve_injections / budgets
│   ├── dynamic.py               # the before_model hook
│   └── sources.py               # the live views it can inject
├── todo_continuation/           # PlanContinuationEnforcer
│   ├── __init__.py              # exports PlanContinuationEnforcer
│   └── core.py                  # PlanContinuationEnforcer
├── tool_call_normalize/         # ToolCallNormalize
│   ├── __init__.py              # exports ToolCallNormalize
│   └── core.py                  # ToolCallNormalize
├── tool_guardrails/             # ToolGuardrails
│   ├── __init__.py              # exports ToolGuardrails
│   └── core.py                  # ToolGuardrails
└── README.md                    # this file (+ .zh / .ja / .ko variants)

agent/wrapper/registry.py             # ordered, pluggable graph-wrapper chain
agent/wrapper/repetition_guard.py     # RepetitionGuardWrapper (lives outside this package)
agent/wrapper/context_limit.py        # ContextLimitGuardWrapper (lives outside this package)
```

### Exports (`__init__.py`)

```python
from agent.middlewares import (
    Summarization,
    LLMRetryMiddleware,
    LLMRetryConfig,
    FallbackCandidate,
    ContentFilterError,
    OutputRepetitionGuard,
    MaxTokensBoostMiddleware,
    ToolGuardrails,
    ContextEvictionMiddleware,
    IterationBudget,
    system_prompt_injection,
    ToolCallNormalize,
    PathGuard,
    HeartbeatStaleness,
    MultimodalProcessor,
    HumanInTheLoop,
    HITLConfig,
    MessagePersistenceMiddleware,
    llm_capability_cache,  # module: process-level native multimodal capability cache
)
# Shared helpers are exported as well: BeforeAgentHooksMixin,
# AfterAgentHooksMixin, require_session_id, args_hash.
# SubagentCompletionDrainMiddleware / TaskIntentMiddleware / PlanContinuationEnforcer
# are imported from their submodules by agent/core.py — the package does not re-export them.
```
