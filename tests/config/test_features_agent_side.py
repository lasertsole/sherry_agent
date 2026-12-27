"""TDD contract tests for the agent-side feature config registry.

The registry (``config/features/agent_side/``) is the single source of truth
for agent-side feature tuneables; feature modules bind aliases to these fields.
These tests lock (a) every instance exposes exactly its TypedDict's keys,
(b) the frozen default values captured from the source modules, (c) the
env-aware ``_build_*`` helpers, and (d) collection field types.
"""

import pytest

from config.features.agent_side import (
    COMPLETION_JUDGE,
    CONTEXT_GUARD,
    EXECUTION_ADVISOR,
    EVIDENCE_LEDGER,
    HEARTBEAT_STALENESS,
    HITL_DEFAULTS,
    IMAGE_GEN,
    ITERATION_BUDGET,
    LLM_CLIENT_DEFAULTS,
    LLM_RETRY,
    MAX_TOKENS_BOOST,
    MEDIA_PIPELINE,
    MEMORY_TOOL,
    MODEL_BACKEND,
    BACKGROUND_REVIEW_CONFIG,
    REASONING_BUDGET,
    REPETITION_GUARD,
    SUBAGENT_INFRA,
    SUBAGENT_ISOLATION,
    SubagentIsolationConfig,
    SUMMARIZATION,
    TASKFLOW_INFRA,
    TODOLIST_INFRA,
    TOOLS_TIMEOUTS,
    TOKEN_ESTIMATION,
    TOOL_GUARDRAILS,
    TOOL_RESULT_EVICTION,
    CompletionJudgeConfig,
    ContextGuardConfig,
    ExecutionAdvisorConfig,
    EvidenceLedgerConfig,
    HeartbeatStalenessConfig,
    HitlDefaultsConfig,
    ImageGenConfig,
    IterationBudgetConfig,
    LlmClientDefaultsConfig,
    LlmRetryConfig,
    MaxTokensBoostConfig,
    MediaPipelineConfig,
    MemoryToolConfig,
    ModelBackendConfig,
    BackgroundReviewConfig,
    LDW,
    LdwConfig,
    PTC,
    PtcConfig,
    ReasoningBudgetConfig,
    RepetitionGuardConfig,
    SubagentInfraConfig,
    SummarizationConfig,
    TaskFlowInfraConfig,
    TodoListInfraConfig,
    ToolsTimeoutsConfig,
    TokenEstimationConfig,
    ToolGuardrailsConfig,
    ToolResultEvictionConfig,
)
from config.features.agent_side.max_tokens_boost import _build_max_tokens_boost
from config.features.agent_side.model_backend import _build_model_backend
from config.features.agent_side.reasoning_budget import _build_reasoning_budget

pytestmark = [pytest.mark.unit]

INSTANCE_TYPED_DICT_PAIRS = [
    (SUMMARIZATION, SummarizationConfig),
    (TOKEN_ESTIMATION, TokenEstimationConfig),
    (TOOL_GUARDRAILS, ToolGuardrailsConfig),
    (ITERATION_BUDGET, IterationBudgetConfig),
    (EXECUTION_ADVISOR, ExecutionAdvisorConfig),
    (HEARTBEAT_STALENESS, HeartbeatStalenessConfig),
    (REPETITION_GUARD, RepetitionGuardConfig),
    (LLM_RETRY, LlmRetryConfig),
    (MAX_TOKENS_BOOST, MaxTokensBoostConfig),
    (SUBAGENT_INFRA, SubagentInfraConfig),
    (SUBAGENT_ISOLATION, SubagentIsolationConfig),
    (TASKFLOW_INFRA, TaskFlowInfraConfig),
    (TODOLIST_INFRA, TodoListInfraConfig),
    (TOOLS_TIMEOUTS, ToolsTimeoutsConfig),
    (HITL_DEFAULTS, HitlDefaultsConfig),
    (MEDIA_PIPELINE, MediaPipelineConfig),
    (IMAGE_GEN, ImageGenConfig),
    (BACKGROUND_REVIEW_CONFIG, BackgroundReviewConfig),
    (MEMORY_TOOL, MemoryToolConfig),
    (CONTEXT_GUARD, ContextGuardConfig),
    (LLM_CLIENT_DEFAULTS, LlmClientDefaultsConfig),
    (REASONING_BUDGET, ReasoningBudgetConfig),
    (MODEL_BACKEND, ModelBackendConfig),
    (TOOL_RESULT_EVICTION, ToolResultEvictionConfig),
    (EVIDENCE_LEDGER, EvidenceLedgerConfig),
    (COMPLETION_JUDGE, CompletionJudgeConfig),
    (PTC, PtcConfig),
    (LDW, LdwConfig),
]

_PAIR_IDS = [typed_dict.__name__ for _, typed_dict in INSTANCE_TYPED_DICT_PAIRS]


@pytest.mark.parametrize(
    ("instance", "typed_dict"),
    INSTANCE_TYPED_DICT_PAIRS,
    ids=_PAIR_IDS,
)
def test_instance_keys_match_typed_dict_annotations(instance, typed_dict):
    assert set(instance.keys()) == set(typed_dict.__annotations__.keys())


# Spot defaults: at least three per dict, taken verbatim from the source files.
SPOT_DEFAULTS = [
    (SUMMARIZATION, "compression_trigger_ratio", 0.80),
    (SUMMARIZATION, "preemptive_truncate_max_chars", 2000),
    (SUMMARIZATION, "protected_tools", frozenset({"memory", "skill_view", "skill_list"})),
    (SUMMARIZATION, "compression_todo_update_enabled", True),
    # P1-2 overflow tail clip (no-LLM fast recovery before the route dispatch).
    (SUMMARIZATION, "overflow_clip_enabled", True),
    (SUMMARIZATION, "overflow_clip_max_remove", 10),
    (SUMMARIZATION, "overflow_clip_min_keep", 5),
    (TOKEN_ESTIMATION, "chars_per_token", 4),
    (TOKEN_ESTIMATION, "chars_per_token_cjk", 2),
    (TOKEN_ESTIMATION, "tokens_per_image_block", 85),
    (TOKEN_ESTIMATION, "tokens_per_audio_block", 256),
    (TOKEN_ESTIMATION, "tokens_per_video_block", 1024),
    (TOKEN_ESTIMATION, "tokens_per_unknown_block", 85),
    (TOOL_GUARDRAILS, "warnings_enabled", True),
    (TOOL_GUARDRAILS, "hard_stop_enabled", False),
    (TOOL_GUARDRAILS, "exact_failure_block_after", 5),
    (TOOL_GUARDRAILS, "recovery_max_violations", 1),
    (TOOL_GUARDRAILS, "result_repetition_warn_after", 3),
    (TOOL_GUARDRAILS, "result_repetition_block_after", 6),
    (ITERATION_BUDGET, "default_max_iterations", 120),
    (ITERATION_BUDGET, "main_agent_max_iterations", 210),
    (ITERATION_BUDGET, "explore_max_iterations", 120),
    (ITERATION_BUDGET, "executor_max_iterations", 150),
    (EXECUTION_ADVISOR, "enabled", True),
    (EXECUTION_ADVISOR, "plan_nudge_after", 5),
    (EXECUTION_ADVISOR, "todo_count_escalate_after", 7),
    (EXECUTION_ADVISOR, "warn_after", 7),
    (EXECUTION_ADVISOR, "block_after", 12),
    (HEARTBEAT_STALENESS, "heartbeat_interval_minutes", 1),
    (HEARTBEAT_STALENESS, "stale_cycles_idle", 7),
    (HEARTBEAT_STALENESS, "stale_cycles_in_tool", 20),
    (REPETITION_GUARD, "min_content_length", 20),
    (REPETITION_GUARD, "internal_repeat_ratio", 0.6),
    (REPETITION_GUARD, "char_run_min", 8),
    (REPETITION_GUARD, "max_history", 30),
    (LLM_RETRY, "max_retries", 10),
    (LLM_RETRY, "base_delay", 2.0),
    (LLM_RETRY, "backoff_factor", 2.0),
    (LLM_RETRY, "max_delay", 60.0),
    (LLM_RETRY, "jitter_mode", "full"),
    (LLM_RETRY, "respect_retry_after", True),
    (LLM_RETRY, "empty_completion_retries", 1),
    (LLM_RETRY, "max_fallback_switches", 1),
    (LLM_RETRY, "stale_giveup_scope", "turn"),
    (LLM_RETRY, "stale_giveup_threshold", 5),
    (MAX_TOKENS_BOOST, "default_max_tokens", 8192),
    (MAX_TOKENS_BOOST, "max_cap", 32_768),
    (MAX_TOKENS_BOOST, "max_retries", 3),
    (SUBAGENT_ISOLATION, "branch_prefix", "sherry/"),
    (SUBAGENT_ISOLATION, "include_copy", [".omo"]),
    (SUBAGENT_INFRA, "registry_store_busy_timeout_ms", 5000),
    (SUBAGENT_INFRA, "registry_init_wait_timeout_s", 10.0),
    (SUBAGENT_INFRA, "delivery_compaction_retry_delays_ms", [1000, 2000, 4000, 8000]),
    (SUBAGENT_INFRA, "steer_abort_settle_timeout", 5.0),
    (SUBAGENT_INFRA, "continuation_boost_ratio", 0.25),
    (SUBAGENT_INFRA, "continuation_boost_max_rounds", 3),
    (SUBAGENT_INFRA, "continuation_boost_cap_multiplier", 1.5),
    (SUBAGENT_INFRA, "continuation_boost_threshold", 0.50),
    (SUBAGENT_INFRA, "continuation_repeat_threshold", 0.80),
    (SUBAGENT_INFRA, "continuation_repeat_min_chars", 200),
    (TASKFLOW_INFRA, "busy_timeout_ms", 5000),
    (TASKFLOW_INFRA, "persist_max_attempts", 3),
    (TASKFLOW_INFRA, "wait_all_min_poll_interval_seconds", 0.05),
    (TASKFLOW_INFRA, "wait_all_default_timeout_seconds", 300.0),
    (TASKFLOW_INFRA, "max_steps_per_flow", 20),
    (TASKFLOW_INFRA, "max_flows_per_session", 20),
    (TASKFLOW_INFRA, "max_parallel_dispatch", 4),
    (TODOLIST_INFRA, "store_busy_timeout_ms", 5000),
    (TODOLIST_INFRA, "stagnation_max_stagnation", 3),
    (TODOLIST_INFRA, "stagnation_base_cooldown_s", 2.0),
    (TODOLIST_INFRA, "stagnation_max_cooldown_s", 60.0),
    (TODOLIST_INFRA, "stagnation_failure_reset_window_s", 300),
    (TODOLIST_INFRA, "max_continuation_turns", 15),
    (TOOLS_TIMEOUTS, "web_fetch_timeout_seconds", 30),
    (TOOLS_TIMEOUTS, "web_fetch_local_timeout_seconds", 10),
    (TOOLS_TIMEOUTS, "web_fetch_max_bytes", 10_485_760),
    (TOOLS_TIMEOUTS, "web_fetch_max_output_chars", 50_000),
    (TOOLS_TIMEOUTS, "session_messages_token_budget", 4000),
    (TOOLS_TIMEOUTS, "session_messages_per_message_token_budget", 500),
    (TOOLS_TIMEOUTS, "web_search_timeout_seconds", 15),
    (TOOLS_TIMEOUTS, "terminal_timeout_seconds", 120),
    (TOOLS_TIMEOUTS, "fd_write_threshold_bytes", 100_000),
    (TOOLS_TIMEOUTS, "python_repl_timeout_seconds", 120),
    (TOOLS_TIMEOUTS, "ptc_timeout_seconds", 120),
    (TOOLS_TIMEOUTS, "message_search_max_session_chars", 100_000),
    (TOOLS_TIMEOUTS, "skill_manage_max_skill_file_bytes", 1_048_576),
    (TOOLS_TIMEOUTS, "file_tools_search_max_matches", 10_000),
    (TOOLS_TIMEOUTS, "file_tools_search_time_budget_s", 5.0),
    (TOOLS_TIMEOUTS, "file_tools_search_prune_dirs", ["proc", "sys", "dev"]),
    # auto_edit never asks for a file change; the ask-once reminder is opt-in
    # (the confirm_all mode gates every change regardless of this flag).
    (HITL_DEFAULTS, "first_call_confirmation_enabled", False),
    (BACKGROUND_REVIEW_CONFIG, "skill_review_enabled", True),
    (BACKGROUND_REVIEW_CONFIG, "session_end_review_enabled", True),
    (BACKGROUND_REVIEW_CONFIG, "session_end_review_timeout_s", 120),
    (MEMORY_TOOL, "memory_char_limit", 2_200),
    (MEMORY_TOOL, "user_char_limit", 1_375),
    (MEMORY_TOOL, "facts_char_limit", 1_375),
    (MEMORY_TOOL, "max_unused_days", 90),
    (MEMORY_TOOL, "semantic_recall_enabled", False),
    (MEMORY_TOOL, "semantic_recall_top_k", 5),
    (MEMORY_TOOL, "semantic_recall_char_budget", 4_000),
    (MEDIA_PIPELINE, "multimodal_temp_retention_days", 7),
    (MEDIA_PIPELINE, "main_llm_native_multimodal", "auto"),
    (MEDIA_PIPELINE, "main_llm_silent_degradation_detection", True),
    (MEDIA_PIPELINE, "max_media_bytes", 20 * 1024 * 1024),
    (CONTEXT_GUARD, "output_cut_ratio", 0.20),
    (CONTEXT_GUARD, "check_interval", 20),
    (LLM_CLIENT_DEFAULTS, "main_max_retries", 0),
    (LLM_CLIENT_DEFAULTS, "main_timeout", 120),
    (LLM_CLIENT_DEFAULTS, "main_stream_chunk_timeout", 60),
    (LLM_CLIENT_DEFAULTS, "aux_timeout", 120),
    (LLM_CLIENT_DEFAULTS, "aux_remote_max_tokens", 121072),
    (LLM_CLIENT_DEFAULTS, "local_n_gpu_layers", -1),
    (LLM_CLIENT_DEFAULTS, "ittt_remote_temperature", 0.8),
    (LLM_CLIENT_DEFAULTS, "ittt_remote_timeout", 120),
    (LLM_CLIENT_DEFAULTS, "vttt_remote_timeout", 120),
    (REASONING_BUDGET, "anthropic_default_thinking_budget", 2000),
    (TOOL_RESULT_EVICTION, "enabled", True),
    (TOOL_RESULT_EVICTION, "evict_threshold_chars", 20_000),
    (TOOL_RESULT_EVICTION, "preview_head_lines", 5),
    (TOOL_RESULT_EVICTION, "preview_tail_lines", 5),
    (TOOL_RESULT_EVICTION, "eviction_subdir", "evicted"),
    (TOOL_RESULT_EVICTION, "human_evict_enabled", True),
    (TOOL_RESULT_EVICTION, "human_evict_threshold_chars", 200_000),
    (TOOL_RESULT_EVICTION, "human_preview_head_lines", 5),
    (TOOL_RESULT_EVICTION, "human_preview_tail_lines", 5),
    (
        TOOL_RESULT_EVICTION,
        "excluded_tools",
        frozenset(
            {
                "read_file",
                "write_file",
                "patch_file",
                "search_files",
                "list_files",
                "memory",
                "skill_view",
                "skill_list",
            }
        ),
    ),
    (
        EVIDENCE_LEDGER,
        "verify_commands",
        {
            "test": ["pytest", "jest", "vitest", "cargo test", "go test", "npm test"],
            "lint": ["ruff", "eslint", "flake8", "pylint", "clippy"],
            "build": ["cargo build", "npm run build", "make", "cmake"],
            "typecheck": ["basedpyright", "mypy", "tsc", "pyright"],
            "format": ["ruff format", "prettier", "black"],
        },
    ),
    (COMPLETION_JUDGE, "enabled", True),
    (COMPLETION_JUDGE, "goal_max_turns", 5),
    (COMPLETION_JUDGE, "fact_check", True),
    (COMPLETION_JUDGE, "max_retries", 2),
    (COMPLETION_JUDGE, "max_result_chars", 8000),
    (COMPLETION_JUDGE, "on_judge_error", "block"),
    (PTC, "ptc_timeout_seconds", 120),
    (PTC, "ptc_max_tool_calls", 50),
    (PTC, "ptc_max_stdout_bytes", 50_000),
    (PTC, "ptc_max_stderr_bytes", 10_000),
    (
        PTC,
        "ptc_allowed_tools",
        ["read_file", "write_file", "patch_file", "terminal", "search_files", "web"],
    ),
    (PTC, "ptc_prefill_enabled", False),
    (PTC, "ptc_script_max_bytes", 20_480),
    (PTC, "ptc_compile_max_attempts", 2),
    (LDW, "min_replays", 3),
    (LDW, "script_max_bytes", 65_536),
    (LDW, "journal_path", "data/workflow_runs.db"),
    (IMAGE_GEN, "max_n", 10),
    (IMAGE_GEN, "default_size", "1024x1024"),
    (IMAGE_GEN, "default_quality", ""),
    (IMAGE_GEN, "timeout_s", 120.0),
]

_SPOT_IDS = [f"{key}={expected!r}" for _, key, expected in SPOT_DEFAULTS]


@pytest.mark.parametrize(
    ("instance", "key", "expected"),
    SPOT_DEFAULTS,
    ids=_SPOT_IDS,
)
def test_spot_defaults(instance, key, expected):
    assert instance[key] == expected


def test_max_tokens_boost_builder_reads_env_override():
    built = _build_max_tokens_boost({"MAIN_LLM_OUTPUT_MAX_TOKEN": "16384"})
    assert built["base_max_tokens"] == 16384
    assert built["default_max_tokens"] == 8192
    assert built["max_cap"] == 32_768
    assert built["max_retries"] == 3


def test_max_tokens_boost_builder_falls_back_to_default():
    built = _build_max_tokens_boost({"UNRELATED": "1"})
    assert built["base_max_tokens"] == 8192


def test_reasoning_budget_builder_reads_env_override():
    built = _build_reasoning_budget({"MAIN_LLM_THINKING_BUDGET": "2048"})
    assert built["non_anthropic_default_thinking_budget"] == 2048
    assert built["anthropic_default_thinking_budget"] == 2000


def test_reasoning_budget_builder_falls_back_to_default():
    built = _build_reasoning_budget({"UNRELATED": "1"})
    assert built["non_anthropic_default_thinking_budget"] == 4096


def test_model_backend_builder_reads_env_override():
    built = _build_model_backend({"ITTT_MODEL_LOCAL": "1", "VTTT_MODEL_LOCAL": "true"})
    assert built["ittt_model_local"] == 1
    assert built["vttt_model_local"] == 1


def test_model_backend_builder_falls_back_to_remote_default():
    built = _build_model_backend({"UNRELATED": "1"})
    assert built["ittt_model_local"] == 0
    assert built["vttt_model_local"] == 0


def test_python_repl_timeout_matches_terminal_default():
    """python_repl shares the terminal's foreground wall clock (no per-call knob)."""
    assert (
        TOOLS_TIMEOUTS["python_repl_timeout_seconds"] == TOOLS_TIMEOUTS["terminal_timeout_seconds"]
    )
    assert (
        TOOLS_TIMEOUTS["python_repl_timeout_seconds"]
        <= TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]
    )


def test_frozenset_field_type():
    assert isinstance(SUMMARIZATION["protected_tools"], frozenset)
    assert SUMMARIZATION["protected_tools"] == frozenset({"memory", "skill_view", "skill_list"})
    assert isinstance(TOOL_RESULT_EVICTION["excluded_tools"], frozenset)


def test_list_field_types():
    transient = SUBAGENT_INFRA["delivery_transient_retry_delays_ms"]
    compaction = SUBAGENT_INFRA["delivery_compaction_retry_delays_ms"]
    prune_dirs = TOOLS_TIMEOUTS["file_tools_search_prune_dirs"]
    assert isinstance(transient, list)
    assert isinstance(compaction, list)
    assert isinstance(prune_dirs, list)
    assert transient == [5000, 10000, 20000]
    assert compaction == [1000, 2000, 4000, 8000]
    assert prune_dirs == ["proc", "sys", "dev"]


def test_completion_judge_safe_defaults():
    """The CompletionJudge replaces the deleted step judge; its fail-closed
    policy, retry budget and prompt budget keep a judge outage non-terminal."""
    assert COMPLETION_JUDGE["on_judge_error"] in ("block", "pass")
    assert COMPLETION_JUDGE["on_judge_error"] == "block"
    assert COMPLETION_JUDGE["max_retries"] > 0
    assert 0 < COMPLETION_JUDGE["max_result_chars"] <= 100_000
    assert COMPLETION_JUDGE["fact_check"] is True
