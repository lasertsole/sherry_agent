"""Unit tests for ``runtime.session.state_keys`` — the typed key single source.

The persisted ``states.key`` column stores the literal string, so a drifted
:class:`StateKey` value would make previously written state unreadable. These
tests freeze every member's value and pin the ``str`` compatibility contract.
"""

import pytest

from runtime.session.state_keys import StateKey, TypedState, hitl_tool_approved_key
from runtime.session.state_register import StateRegisterMeM

pytestmark = [pytest.mark.unit]


# Frozen snapshot of the pre-StrEnum literals. Every value MUST match exactly.
EXPECTED_VALUES: dict[str, str] = {
    "SYSTEM_PROMPT": "system_prompt",
    "ITERATION_BUDGET": "iteration_budget",
    "ITERATION_BUDGET_USED": "iteration_budget_used",
    "CONTINUATION_TURN": "continuation_turn",
    "CONTINUATION_BOOST_COUNT": "continuation_boost_count",
    "CONTINUATION_BOOST_TOTAL": "continuation_boost_total",
    "FUNCTIONAL_ROLE": "functional_role",
    "TOKEN_BUDGET_CAP": "token_budget_cap",
    "TOKEN_BUDGET_CAP_PENDING": "token_budget_cap_pending",
    "TOKEN_BUDGET_USED": "token_budget_used",
    "TOKEN_BUDGET_INPUT_USED": "token_budget_input_used",
    "TOKEN_BUDGET_OUTPUT_USED": "token_budget_output_used",
    "TOKEN_BUDGET_CACHE_READ": "token_budget_cache_read",
    "TOKEN_BUDGET_CACHE_WRITE": "token_budget_cache_write",
    "TOKEN_BUDGET_COST": "token_budget_cost",
    "TOKEN_BUDGET_LIMITED": "token_budget_limited",
    "TOKEN_BUDGET_USD_CAP": "token_budget_usd_cap",
    "TOKEN_BUDGET_USD_CAP_PENDING": "token_budget_usd_cap_pending",
    "TOKEN_BUDGET_USD_LIMITED": "token_budget_usd_limited",
    "TOKEN_BUDGET_TURN_CAP": "token_budget_turn_cap",
    "TOKEN_BUDGET_TURN_CAP_PENDING": "token_budget_turn_cap_pending",
    "TOKEN_BUDGET_TURN_ID": "token_budget_turn_id",
    "TOKEN_BUDGET_TURN_USED": "token_budget_turn_used",
    "TOKEN_BUDGET_TURN_MAIN_USED": "token_budget_turn_main_used",
    "TOKEN_BUDGET_TURN_CHILD_USED": "token_budget_turn_child_used",
    "TOKEN_BUDGET_TURN_COST": "token_budget_turn_cost",
    "TOKEN_BUDGET_TURN_LIMITED": "token_budget_turn_limited",
    "TOKEN_BUDGET_PARENT": "token_budget_parent",
    "TOOL_GUARDRAIL_STATE": "tool_guardrail_state",
    "IS_STREAM_TURN": "is_stream_turn",
    "RESUMABLE_BREAKPOINT": "resumable_breakpoint",
    "LLM_STALE_STREAK": "llm_stale_streak",
    "LLM_FALLBACK_INDEX": "llm_fallback_index",
    "LLM_FALLBACK_SWITCHES": "llm_fallback_switches",
    "LLM_TURN_PHYSICAL_CALLS": "llm_turn_physical_calls",
    "LLM_CONTENT_FILTER_BLOCKED": "llm_content_filter_blocked",
    "LLM_CONTENT_FILTER_TERMINATED": "llm_content_filter_terminated",
    "LLM_PARTIAL_STREAM_STUB": "llm_partial_stream_stub",
    "LLM_PARTIAL_STREAM_CAUSE": "llm_partial_stream_cause",
    "LLM_THINKING_ENABLED": "llm_thinking_enabled",
    "CUSTOM_THINKING_MAPPING": "custom_thinking_mapping",
    "CUSTOM_THINKING_MAPPING_PENDING": "custom_thinking_mapping_pending",
    "LLM_MAIN_MODEL": "llm_main_model",
    "LLM_MAIN_MODEL_PENDING": "llm_main_model_pending",
    "PROJECT_DIR": "project_dir",
    "WORKTREE_SOURCE": "worktree_source",
    "WORKTREE_BASE_SHA": "worktree_base_sha",
    "WORKTREE_DIR": "worktree_dir",
    "PROJECT_DIR_PENDING": "project_dir_pending",
    "PROJECT_DIR_ANNOUNCED": "project_dir_announced",
    "GIT_HEAD_ANNOUNCED": "git_head_announced",
    "LLM_THINKING_ENABLED_PENDING": "llm_thinking_enabled_pending",
    "AGENT_CONFIG": "agent_config",
    "AGENT_CONFIG_PENDING": "agent_config_pending",
    "WORKSPACE_SKIP_SKILLS": "skip_skills_in_prompt",
    "EXTRACTION": "extraction_overrides",
    "EXTRACTION_PENDING": "extraction_overrides_pending",
    "SEARCH_BACKEND": "search_backend",
    "SEARCH_BACKEND_PENDING": "search_backend_pending",
    "MULTIMODAL_TRYING_NATIVE": "_multimodal_trying_native",
    "MULTIMODAL_NATIVE_MODEL": "_multimodal_native_model",
    "HEARTBEAT_ITER": "heartbeat_iter",
    "HEARTBEAT_TOOL": "heartbeat_tool",
    "HEARTBEAT_STALE": "heartbeat_stale",
    "HEARTBEAT_KILLED": "heartbeat_killed",
    "HEARTBEAT_SKIP": "heartbeat_skip",
    "HEARTBEAT_LAST_ITER": "_last_heartbeat_iter",
    "HEARTBEAT_LAST_TOOL": "_last_heartbeat_tool",
    "OUTPUT_REPETITION_HISTORY": "output_repetition_history",
    "OUTPUT_REPETITION_WARN_COUNT": "output_repetition_warn_count",
    "OUTPUT_REPETITION_INTERNAL_WARNED": "output_repetition_internal_warned",
    "OUTPUT_REPETITION_HALTED": "output_repetition_halted",
    "OUTPUT_REPETITION_REASONING_HISTORY": "output_repetition_reasoning_history",
    "OUTPUT_REPETITION_REASONING_WARNED": "output_repetition_reasoning_warned",
    "SUMMARIZATION_DEGRADATION_NO_TEXT": "summarization_degradation_no_text",
    "SUMMARIZATION_RECOVERY_ATTEMPTS": "summarization_recovery_attempts",
    "SUMMARIZATION_PREVIOUS_FILE_OPS": "summarization_previous_file_ops",
    "SUMMARIZATION_COOLDOWN_ROUNDS": "summarization_cooldown_rounds",
    "SUMMARIZATION_TURN_ATTEMPTS": "summarization_turn_attempts",
    "SUMMARIZATION_OVERFLOW_RETRIES": "summarization_overflow_retries",
    "SUMMARIZATION_COMPRESSION_COUNT": "summarization_compression_count",
    "SUMMARIZATION_COMPRESSION_INEFFECTIVE": "summarization_compression_ineffective",
    "SUMMARIZATION_COMPRESSION_LAST_TOKENS": "summarization_compression_last_tokens",
    "SUMMARIZATION_LAST_STRATEGY": "summarization_last_strategy",
    "SUMMARIZATION_SKIP_LLM": "summarization_skip_llm",
    "SUMMARIZATION_FORCE_RECOVERY": "summarization_force_recovery",
    "SUMMARIZATION_COMPACT_REQUESTED": "summarization_compact_requested",
    "SUMMARIZATION_LAST_ASSISTANT_COMPLETED_AT": "summarization_last_assistant_completed_at",
    "SKILL_REVIEW_LOCK": "skill_review_lock",
    "SKILL_REVIEW_FIRED": "skill_review_fired",
    "SKILL_REVIEW_SNAPSHOT_HASH": "skill_review_snapshot_hash",
    "SKILL_REVIEW_FAILED_HASH": "skill_review_failed_hash",
    "SKILL_REVIEW_FAILED_AT": "skill_review_failed_at",
    "SKILL_REVIEW_OUTCOME": "skill_review_outcome",
    "SKILL_REVIEW_NOTICE": "skill_review_notice",
    "BACKGROUND_REVIEW_MEMORY_LOCK": "background_review_memory_lock",
    "COMPRESSION_TODO_UPDATE_LOCK": "compression_todo_update_lock",
    "PLAN_REF": "plan_ref",
    "HITL_PERMANENT": "hitl:permanent",
    "HITL_SESSION_APPROVED": "hitl:session_approved",
    "HITL_SESSION_YOLO": "hitl:session_yolo",
    "HITL_SESSION_CONFIRM_ALL": "hitl:session_confirm_all",
    "HITL_CONFIRMED_TOOLS": "hitl:confirmed_tools",
    "HITL_TURN_INTERRUPTED": "hitl:turn_interrupted",
    "KEYWORD_APPROVALS": "hitl:keyword_approvals",
    "APPROVAL_SCOPE_PARENT": "hitl:approval_scope_parent",
    "EXTERNAL_PATH_YOLO": "external_path_yolo",
    "EXTERNAL_PATH_ALLOWLIST": "external_path_allowlist",
    "ANSWERING": "answering",
    #: Written by stream_dispatch per tool_start/tool_end (named in the
    #: content-filter and cancellation paths).
    "CURRENT_TOOL_NAME": "current_tool_name",
    "CURRENT_TOOL_ID": "current_tool_id",
    "REQUESTER_SESSION_KEY": "requester_session_key",
    "CALLER_SCOPE": "caller_scope",
    "FLOW_ID": "flow_id",
    "STEP_ID": "step_id",
    "STEP_OUTPUT_SCHEMA": "step_output_schema",
    "SUBAGENT_CURRENT_TASK": "subagent_current_task",
    "TODO_REFERENCE_WARNING": "todo_reference_warning",
    # Expert-team mode (opt-in session binding).
    "TEAM_ID": "team_id",
    "TEAM_HOST_PROMPT": "team_host_prompt",
    # Explicit tenant identity for session-scoped knowledge bases.
    "TENANT_ID": "tenant_id",
    "PLAN_STATUS": "plan_status",
    "PLAN_REVISION": "plan_revision",
    "PLAN_MUTATION_COUNT": "plan_mutation_count",
    "PLAN_FILE_PATH": "plan_file_path",
    "PLAN_INTENT_ANCHOR": "plan_intent_anchor",
    # Expert-private skills and runtime overrides (spawn + from-expert session).
    "EXPERT_ID": "expert_id",
    "EXPERT_CONFIG_OVERRIDE": "expert_config_override",
}


class TestStateKeyValues:
    def test_no_member_missing_or_extra(self):
        assert {member.name for member in StateKey} == set(EXPECTED_VALUES)

    @pytest.mark.parametrize(("name", "value"), sorted(EXPECTED_VALUES.items()))
    def test_member_value_is_frozen_literal(self, name, value):
        assert StateKey[name].value == value

    def test_str_equality_and_hash_match_plain_literal(self):
        # Persisted state is read back as a plain str; lookups must not miss.
        assert StateKey.SYSTEM_PROMPT == "system_prompt"
        assert hash(StateKey.SYSTEM_PROMPT) == hash("system_prompt")
        container = {"system_prompt": 7}
        assert container.get(StateKey.SYSTEM_PROMPT) == 7
        assert {StateKey.SYSTEM_PROMPT: 8}.get(StateKey("system_prompt")) == 8

    def test_hitl_tool_approved_key(self):
        assert hitl_tool_approved_key("bash") == "hitl:tool_approved:bash"


class TestTypedStateFacade:
    @pytest.fixture
    def mem(self, monkeypatch):
        from runtime.session.core import SessionRegister

        monkeypatch.delitem(SessionRegister._instances, StateRegisterMeM, raising=False)
        return StateRegisterMeM()

    def test_facade_roundtrip(self, mem, monkeypatch):
        import runtime.session.state_register as state_register_mod

        monkeypatch.setattr(state_register_mod, "state_register_mem", mem)
        sid = "facade-session"

        assert TypedState.set(sid, StateKey.SYSTEM_PROMPT, "PROMPT") is True
        assert TypedState.get(sid, StateKey.SYSTEM_PROMPT) == "PROMPT"
        assert TypedState.has_key(sid, StateKey.SYSTEM_PROMPT) is True
        assert TypedState.update(sid, {StateKey.ANSWERING: True}) is True
        assert TypedState.get(sid, StateKey.ANSWERING) is True
        assert TypedState.delete(sid, StateKey.ANSWERING) is True
        assert TypedState.has_key(sid, StateKey.ANSWERING) is False
        mem.clear_session(sid)


class TestMigratedConstantsResolveToFrozenValues:
    def test_repetition_session_keys(self):
        from agent.middlewares.output_repetition_guard.repetition_state import (
            SESSION_STATE_KEYS,
        )

        assert tuple(str(key) for key in SESSION_STATE_KEYS) == (
            "output_repetition_history",
            "output_repetition_warn_count",
            "output_repetition_internal_warned",
            "output_repetition_halted",
            "output_repetition_reasoning_history",
            "output_repetition_reasoning_warned",
        )

    def test_hitl_types_constants(self):
        from agent.middlewares.humanInTheLoop.types import (
            HITL_PERMANENT_KEY,
            HITL_SESSION_APPROVED_KEY,
            HITL_TURN_INTERRUPTED_KEY,
            SESSION_YOLO_KEY,
        )

        assert SESSION_YOLO_KEY == "hitl:session_yolo"
        assert HITL_PERMANENT_KEY == "hitl:permanent"
        assert HITL_SESSION_APPROVED_KEY == "hitl:session_approved"
        assert HITL_TURN_INTERRUPTED_KEY == "hitl:turn_interrupted"

    def test_iteration_budget_constants(self):
        from agent.middlewares.iteration_budget.core import IterationBudget

        assert IterationBudget._BUDGET_KEY == "iteration_budget"
        assert IterationBudget._USED_KEY == "iteration_budget_used"
