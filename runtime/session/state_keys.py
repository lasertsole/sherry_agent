"""Single source of truth for session state-register keys.

Values are frozen contracts: they are persisted verbatim in
``state_register.db`` (``states.key``) and read back by string, so every member
value MUST equal the literal used before this module existed. ``StateKey`` is a
``StrEnum`` (a ``str`` subclass whose hash and equality match plain strings), so
string comparisons, SQL bindings, JSON round-trips and dict lookups against
pre-existing literals keep working unchanged.
"""

from enum import StrEnum
from typing import Any


class StateKey(StrEnum):
    SYSTEM_PROMPT = "system_prompt"

    ITERATION_BUDGET = "iteration_budget"
    ITERATION_BUDGET_USED = "iteration_budget_used"
    # Continuation-turn flag: goal-loop CONTINUE/DRIFTED and steer set it before
    # invoking the child so before_agent keeps the accumulated per-turn counter
    # and any boosted cap instead of resetting them. Consumed (cleared) by
    # IterationBudget.before_agent.
    CONTINUATION_TURN = "continuation_turn"
    # Goal-loop continuation boost bookkeeping: slots actually used and the
    # cumulative addition already applied to the per-turn cap.
    CONTINUATION_BOOST_COUNT = "continuation_boost_count"
    CONTINUATION_BOOST_TOTAL = "continuation_boost_total"
    #: Current subagent runtime mode (EXECUTOR / EXPLORE) for the role gate.
    FUNCTIONAL_ROLE = "functional_role"

    # Session-level token budget (client UI → /sessions/budget). The cap is
    # optional (absent/0 = unlimited); USED/COST accumulate across turns and
    # are never reset by the per-turn iteration budget. The pending twin parks
    # a mid-turn cap change exactly like the other per-session controls.
    TOKEN_BUDGET_CAP = "token_budget_cap"
    TOKEN_BUDGET_CAP_PENDING = "token_budget_cap_pending"
    TOKEN_BUDGET_USED = "token_budget_used"
    TOKEN_BUDGET_COST = "token_budget_cost"
    TOKEN_BUDGET_LIMITED = "token_budget_limited"
    # Runtime-trace breakdown, accumulated per session (main AND each child)
    # for the evals report. TOKEN_BUDGET_USED above is deliberately the
    # input+output TOTAL (budget caps depend on that contract) and TOKEN_BUDGET_COST
    # is rolled up to the root parent for children; these four keys are a
    # separate, non-enforcing breakdown so a report can attribute tokens to the
    # agent that actually spent them. Absent = 0; never read by a cap.
    TOKEN_BUDGET_INPUT_USED = "token_budget_input_used"
    TOKEN_BUDGET_OUTPUT_USED = "token_budget_output_used"
    TOKEN_BUDGET_CACHE_READ = "token_budget_cache_read"
    TOKEN_BUDGET_CACHE_WRITE = "token_budget_cache_write"

    # Optional SESSION-level USD hard cap, layered on top of the token cap.
    # COST (already accumulated above) drives this cap, so a runaway turn on an
    # expensive model is fenced even while its token count is still low. The
    # same park/promote twin and exhausted latch as the token cap: absent/0 =
    # no USD cap; PENDING parks a mid-turn change; LIMITED fires once.
    TOKEN_BUDGET_USD_CAP = "token_budget_usd_cap"
    TOKEN_BUDGET_USD_CAP_PENDING = "token_budget_usd_cap_pending"
    TOKEN_BUDGET_USD_LIMITED = "token_budget_usd_limited"

    # Per-TURN token budget, counted across the main agent AND every descendant
    # subagent. TURN_CAP is optional (absent/0 = unlimited); TURN_ID is minted at
    # before_agent; TURN_USED/MAIN_USED/CHILD_USED/COST reset each turn.
    # TOKEN_BUDGET_PARENT is written on a CHILD session (the root parent's id +
    # the turn id it was spawned in) so its model calls are attributed to the
    # parent's current turn and session counters.
    TOKEN_BUDGET_TURN_CAP = "token_budget_turn_cap"
    TOKEN_BUDGET_TURN_CAP_PENDING = "token_budget_turn_cap_pending"
    TOKEN_BUDGET_TURN_ID = "token_budget_turn_id"
    TOKEN_BUDGET_TURN_USED = "token_budget_turn_used"
    TOKEN_BUDGET_TURN_MAIN_USED = "token_budget_turn_main_used"
    TOKEN_BUDGET_TURN_CHILD_USED = "token_budget_turn_child_used"
    TOKEN_BUDGET_TURN_COST = "token_budget_turn_cost"
    TOKEN_BUDGET_TURN_LIMITED = "token_budget_turn_limited"
    TOKEN_BUDGET_PARENT = "token_budget_parent"

    TOOL_GUARDRAIL_STATE = "tool_guardrail_state"
    IS_STREAM_TURN = "is_stream_turn"

    # The resumable breakpoint of an interrupted PURE-TEXT turn (user Stop or
    # heartbeat timeout, no dangling tool calls): the marker id, the partial
    # answer and enough identity to validate it before a continuation runs.
    # ``{}``/absent = nothing to continue. Dual-written (mem + DB) so a restart
    # keeps the breakpoint. A new turn clears it (one breakpoint, one resume).
    RESUMABLE_BREAKPOINT = "resumable_breakpoint"

    LLM_STALE_STREAK = "llm_stale_streak"
    LLM_FALLBACK_INDEX = "llm_fallback_index"
    # Per-turn fallback-switch counter, reset by LLMRetryMiddleware.before_agent.
    LLM_FALLBACK_SWITCHES = "llm_fallback_switches"
    # Cumulative PHYSICAL model calls in one turn, across every nested retry
    # layer. Reset by LLMRetryMiddleware.before_agent.
    LLM_TURN_PHYSICAL_CALLS = "llm_turn_physical_calls"
    LLM_CONTENT_FILTER_BLOCKED = "llm_content_filter_blocked"
    LLM_CONTENT_FILTER_TERMINATED = "llm_content_filter_terminated"
    LLM_PARTIAL_STREAM_STUB = "llm_partial_stream_stub"
    LLM_PARTIAL_STREAM_CAUSE = "llm_partial_stream_cause"

    # Per-session thinking/reasoning toggle (client UI → /sessions/thinking).
    # bool when the user made an explicit choice; absent = env default.
    LLM_THINKING_ENABLED = "llm_thinking_enabled"
    # Choice made while a turn was running: parked here so the in-flight turn
    # keeps its variant, then promoted to the live key when the turn ends.
    LLM_THINKING_ENABLED_PENDING = "llm_thinking_enabled_pending"

    # Per-session CUSTOM thinking wire mapping (the advanced panel): overrides
    # the declarative per-model map so any provider can be adapted without a
    # code change. ``{wire_field, wire_format, level_map, thinking_budgets}``;
    # absent = the built-in maps apply.
    CUSTOM_THINKING_MAPPING = "custom_thinking_mapping"
    # Choice made mid-turn: parked so the running turn keeps its wire mapping;
    # promoted at the turn boundary (the same park/promote twin as thinking).
    CUSTOM_THINKING_MAPPING_PENDING = "custom_thinking_mapping_pending"

    # Per-session main-model override (client UI → /sessions/model): the
    # profile descriptor {id, label, provider, model, base_url, api_key} the
    # session runs on, or absent = follow the env-configured main LLM. The
    # agent-side middleware reads it on every model call, so a change applies
    # from the next turn (writes land here directly when the session is idle).
    LLM_MAIN_MODEL = "llm_main_model"
    # Model choice made mid-turn: parked (same semantics as the thinking twin).
    LLM_MAIN_MODEL_PENDING = "llm_main_model_pending"

    # Per-session AGENT CONFIG (the preset Agent-models/Skills tabs → PUT
    # /sessions/agent_config): one JSON payload
    # ``{"subagent_models": {"<role>": {profile}|null}, "skills": [...]|null}``.
    # A role without a profile follows its ``model_tier``; ``skills: null`` = every
    # skill in the prompt index. The built-in tool set and the middleware chain are
    # not configurable, so the payload carries neither (older values are dropped).
    AGENT_CONFIG = "agent_config"
    # Choice made mid-turn: parked so the running turn keeps the config it
    # started with; promoted at the turn boundary (same twin pattern).
    AGENT_CONFIG_PENDING = "agent_config_pending"

    # Eval-only switch (SHERRY_EVAL_SLIM_PROMPT): drop the skills index and the
    # ``## Skill References`` block from the cached system prompt. Written once
    # at external-bench session binding; read by prompt_builder fail-open.
    WORKSPACE_SKIP_SKILLS = "skip_skills_in_prompt"

    # Per-session EXTRACTION overrides (Preset Roles → Advanced): experience learning and
    # the two iteration ceilings. Only explicitly overridden fields are stored;
    # absent = inherit the global sherry.jsonc ``extraction`` value. Flow replay
    # compilation is GLOBAL-ONLY and never stored here (a session payload naming
    # it is rejected by the API). Read by the skill-review / PTC / LDW gates and
    # by IterationBudget.
    EXTRACTION = "extraction_overrides"
    # Choice made mid-turn: parked so the in-flight turn keeps the values it
    # started with; promoted at the turn boundary (same twin pattern).
    EXTRACTION_PENDING = "extraction_overrides_pending"

    # Per-session web-search backend (client UI → /sessions/search_backend):
    # "tavily" | "searxng", absent = the global default (availability-aware).
    # Read per call by the web search handler, so a change applies immediately.
    SEARCH_BACKEND = "search_backend"
    # Choice made while a turn was running: the same park/promote pair the
    # thinking and model controls use.
    SEARCH_BACKEND_PENDING = "search_backend_pending"

    # Per-session project directory (client UI -> /sessions/project): the
    # absolute, validated working root every tool resolves paths against.
    # Absent = no explicit binding -> SHERRY_PROJECT_DIR / sherry.jsonc
    # project_dir / ROOT_DIR (see config.path.resolve_default_project_dir).
    # Deliberately NOT named "workspace_dir": WORKSPACE_DIR is the persona
    # directory (config/path.py), and the two must not be confused.
    PROJECT_DIR = "project_dir"
    # Worktree session registry (fork verification sandboxes): the source root,
    # the base sha a worktree was cut from, and the worktree dir itself. Read by
    # the worktree-drift reminder to warn a stale fork/subagent.
    WORKTREE_SOURCE = "worktree_source"
    WORKTREE_BASE_SHA = "worktree_base_sha"
    WORKTREE_DIR = "worktree_dir"
    # Directory choice made mid-turn: parked so the in-flight turn keeps reading
    # the old root; promoted at the turn boundary (same twin pattern as LLM_*).
    PROJECT_DIR_PENDING = "project_dir_pending"
    # The root the AGENT was last told about: compared against the live binding
    # at send time, so exactly one notice message names the final root after any
    # number of switches (and a switch back to the old root sends none).
    PROJECT_DIR_ANNOUNCED = "project_dir_announced"
    # The shadow-checkpoint token the agent was last told about, as ONE token
    # (``checkpoint@<short-hash>``): a turn whose project directory resolves to
    # a different token gets one workspace-change notice before its human
    # message. Same send-time comparison, same coalescing and same silent
    # first-turn baseline as the directory above.
    GIT_HEAD_ANNOUNCED = "git_head_announced"

    MULTIMODAL_TRYING_NATIVE = "_multimodal_trying_native"
    MULTIMODAL_NATIVE_MODEL = "_multimodal_native_model"

    HEARTBEAT_ITER = "heartbeat_iter"
    HEARTBEAT_TOOL = "heartbeat_tool"
    HEARTBEAT_STALE = "heartbeat_stale"
    HEARTBEAT_KILLED = "heartbeat_killed"
    HEARTBEAT_SKIP = "heartbeat_skip"
    HEARTBEAT_LAST_ITER = "_last_heartbeat_iter"
    HEARTBEAT_LAST_TOOL = "_last_heartbeat_tool"

    OUTPUT_REPETITION_HISTORY = "output_repetition_history"
    OUTPUT_REPETITION_WARN_COUNT = "output_repetition_warn_count"
    OUTPUT_REPETITION_INTERNAL_WARNED = "output_repetition_internal_warned"
    OUTPUT_REPETITION_HALTED = "output_repetition_halted"
    OUTPUT_REPETITION_REASONING_HISTORY = "output_repetition_reasoning_history"
    OUTPUT_REPETITION_REASONING_WARNED = "output_repetition_reasoning_warned"

    SUMMARIZATION_DEGRADATION_NO_TEXT = "summarization_degradation_no_text"
    SUMMARIZATION_RECOVERY_ATTEMPTS = "summarization_recovery_attempts"
    SUMMARIZATION_PREVIOUS_FILE_OPS = "summarization_previous_file_ops"
    SUMMARIZATION_COOLDOWN_ROUNDS = "summarization_cooldown_rounds"
    SUMMARIZATION_TURN_ATTEMPTS = "summarization_turn_attempts"
    SUMMARIZATION_OVERFLOW_RETRIES = "summarization_overflow_retries"
    SUMMARIZATION_COMPRESSION_COUNT = "summarization_compression_count"
    SUMMARIZATION_COMPRESSION_INEFFECTIVE = "summarization_compression_ineffective"
    SUMMARIZATION_COMPRESSION_LAST_TOKENS = "summarization_compression_last_tokens"
    SUMMARIZATION_LAST_STRATEGY = "summarization_last_strategy"
    SUMMARIZATION_SKIP_LLM = "summarization_skip_llm"
    SUMMARIZATION_FORCE_RECOVERY = "summarization_force_recovery"
    SUMMARIZATION_COMPACT_REQUESTED = "summarization_compact_requested"
    SUMMARIZATION_LAST_ASSISTANT_COMPLETED_AT = "summarization_last_assistant_completed_at"

    SKILL_REVIEW_LOCK = "skill_review_lock"
    SKILL_REVIEW_FIRED = "skill_review_fired"
    # The todo-snapshot fingerprint (id + content + status + plan_ref, hashed) at
    # the last SUCCESSFUL skill review. Plan completion alone cannot dedupe:
    # the once-per-cycle fired flag misses a plan whose completed todos were
    # edited in place, so a changed fingerprint triggers the re-extraction.
    SKILL_REVIEW_SNAPSHOT_HASH = "skill_review_snapshot_hash"
    #: The plan-completion skill-review pass exhausted its judge/retry budget
    #: for this snapshot. Kept separately from the success hash so a later turn
    #: can retry after the cooldown without pretending the plan was extracted.
    SKILL_REVIEW_FAILED_HASH = "skill_review_failed_hash"
    SKILL_REVIEW_FAILED_AT = "skill_review_failed_at"
    #: Terminal outcome of the last skill-review pass, for eval telemetry:
    #: no_plan_context / cooldown / skipped_non_generalizable / produced /
    #: no_op / failed. Never a gate; only an observation.
    SKILL_REVIEW_OUTCOME = "skill_review_outcome"
    #: Pending one-shot notice for the NEXT user turn of this session:
    #: ``{"names": ["<skill>", ...], "at": <epoch>}``. Written when a skill-review
    #: pass produces/updates skills (the cached system prompt cannot carry the
    #: new index entry); the reminder catalogue pops it into a transient
    #: ``<system-reminder>``.
    SKILL_REVIEW_NOTICE = "skill_review_notice"
    BACKGROUND_REVIEW_MEMORY_LOCK = "background_review_memory_lock"
    COMPRESSION_TODO_UPDATE_LOCK = "compression_todo_update_lock"
    PLAN_REF = "plan_ref"
    #: Plan-Then-Execute plan mode: needs_planning / planning / ready /
    #: needs_replan (``config/features/agent_side/plan_mode.py``).
    PLAN_STATUS = "plan_status"
    #: sha256(plan)[:16] of the submitted plan — the approval binds to it.
    PLAN_REVISION = "plan_revision"
    #: Reject-with-feedback rounds spent on the current plan (mutation budget).
    PLAN_MUTATION_COUNT = "plan_mutation_count"
    #: The approved (or pending) plan file under the session's plans dir.
    PLAN_FILE_PATH = "plan_file_path"
    #: System-owned compact intent record parsed from the approved plan's
    #: Goal / Scope / accept: items. Bound to PLAN_REVISION; rides the todo
    #: reminder into the model context and is checked by the verify gate.
    #: The model cannot write it (todo has no metadata field).
    PLAN_INTENT_ANCHOR = "plan_intent_anchor"

    HITL_PERMANENT = "hitl:permanent"
    HITL_SESSION_APPROVED = "hitl:session_approved"
    HITL_SESSION_YOLO = "hitl:session_yolo"
    #: Strict access mode: every command / file change asks (mutually exclusive
    #: with :attr:`HITL_SESSION_YOLO`).
    HITL_SESSION_CONFIRM_ALL = "hitl:session_confirm_all"
    HITL_TURN_INTERRUPTED = "hitl:turn_interrupted"
    #: Tools a human already confirmed once in this session (first-call gate).
    HITL_CONFIRMED_TOOLS = "hitl:confirmed_tools"
    #: High-risk keyword approvals for THIS session: a list of
    #: ``{"keyword", "tool", "args_hash"}`` entries. The HITL approval handler
    #: appends one after a human approves; a re-spawned TaskFlow step receives
    #: its own entry from ``approval_context``.
    KEYWORD_APPROVALS = "hitl:keyword_approvals"
    #: The session whose keyword approvals a child shares with its parent (the
    #: ROOT main session). Absent on a main session.
    APPROVAL_SCOPE_PARENT = "hitl:approval_scope_parent"

    EXTERNAL_PATH_YOLO = "external_path_yolo"
    EXTERNAL_PATH_ALLOWLIST = "external_path_allowlist"

    ANSWERING = "answering"
    #: Tool currently streaming inside a turn (stream_dispatch writes it per
    #: tool_start/tool_end so the content filter and the cancellation path can
    #: name what is running).
    CURRENT_TOOL_NAME = "current_tool_name"
    #: Id of that tool's call (pair of CURRENT_TOOL_NAME).
    CURRENT_TOOL_ID = "current_tool_id"
    REQUESTER_SESSION_KEY = "requester_session_key"
    CALLER_SCOPE = "caller_scope"
    #: Expert whose private skill tree a session is bound to. Stamped on expert
    #: children at spawn time (and on sessions created from an expert) so the
    #: skill tools can resolve builtin + that expert's private skills.
    EXPERT_ID = "expert_id"
    #: Per-expert runtime overrides (iteration budget / token / context window)
    #: frozen on the child session at spawn time.
    EXPERT_CONFIG_OVERRIDE = "expert_config_override"
    #: TaskFlow context stamped on a step's child session at spawn time. The
    #: evidence recorder reads FLOW_ID to stamp rows, so a flow's finish gate can
    #: query `WHERE flow_id = ?` instead of reconstructing the session set.
    FLOW_ID = "flow_id"
    STEP_ID = "step_id"
    #: The current step's business output_schema for the child model-call
    #: response_format injection middleware (None = no business schema).
    STEP_OUTPUT_SCHEMA = "step_output_schema"
    #: Current run's exact task HumanMessage snapshot for compression recovery.
    #: Dual-written mem + DB; cleared on child release (run_id-guarded).
    SUBAGENT_CURRENT_TASK = "subagent_current_task"
    #: Transient model-facing warning produced by a full todo replacement that
    #: dropped a flow root and auto-cancelled the orphaned flow(s).
    TODO_REFERENCE_WARNING = "todo_reference_warning"

    # Expert-team mode (opt-in): a session bound to a team carries its host's
    # coordination persona here so build_system_prompt can append a stable
    # "## Expert Team Host" block. Absent = Mode 1 (no block, zero behaviour
    # change). TEAM_ID holds the team name for introspection; both are
    # dual-written mem + DB and survive restarts.
    TEAM_ID = "team_id"
    TEAM_HOST_PROMPT = "team_host_prompt"

    #: Tenant that owns this session's knowledge-base roots. Bound lazily from
    #: ``SHERRY_TENANT``; ``default`` keeps the legacy single-tenant layout.
    TENANT_ID = "tenant_id"


def hitl_tool_approved_key(tool_name: str) -> str:
    """Return the HITL per-tool approval key for *tool_name*."""
    return f"hitl:tool_approved:{tool_name}"


class TypedState:
    """Typed facade over the in-memory session state register.

    Middlewares pass a :class:`StateKey` (or a builder-produced key string)
    instead of a bare literal. The register's public API, its stored key values
    and its lifetime are unchanged; ``state_register_mem`` is resolved lazily so
    importing this module stays side-effect-free.
    """

    @staticmethod
    def set(session_id: str, key: StateKey | str, value: Any) -> bool:
        from runtime.session.state_register import state_register_mem

        return state_register_mem.set_state(session_id, key, value)

    @staticmethod
    def get(session_id: str, key: StateKey | str, default: Any = None) -> Any:
        from runtime.session.state_register import state_register_mem

        return state_register_mem.get_state(session_id, key, default)

    @staticmethod
    def delete(session_id: str, key: StateKey | str) -> bool:
        from runtime.session.state_register import state_register_mem

        return state_register_mem.delete_state(session_id, key)

    @staticmethod
    def has_key(session_id: str, key: StateKey | str) -> bool:
        from runtime.session.state_register import state_register_mem

        return state_register_mem.has_key(session_id, key)

    @staticmethod
    def update(session_id: str, states: dict[str, Any]) -> bool:
        from runtime.session.state_register import state_register_mem

        return state_register_mem.update_states(session_id, states)

    @staticmethod
    def clear(session_id: str) -> bool:
        from runtime.session.state_register import state_register_mem

        return state_register_mem.clear_session(session_id)
