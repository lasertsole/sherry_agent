"""Core entry point for sub-agent spawning — orchestrates validation, registration, and async execution.

Pipeline overview:
    1. Input validation (task, agent_id, depth, concurrency, runtime isolation, cwd)
    2. Ownership & capability resolution
    3. Model & thinking plan selection
    4. Origin routing
    5. Attachment materialization
    6. Registry registration (with terminal-gen tracking for orphan detection)
    7. System prompt & context assembly
    8. Background task launch via ``_execute_subagent_with_lane`` (SUBAGENT lane queue)
    9. Hook dispatch (spawned / progress / ended)

This module is the STABLE FACADE: it keeps :func:`spawn_subagent_direct` /
:func:`_spawn_subagent` and re-exports the pieces the split moved out (see
:mod:`.validation`, :mod:`.isolation`, :mod:`.child_agent_factory`,
:mod:`.ptc_prefill`, :mod:`.handoff`, :mod:`.lifecycle`) so existing imports keep
working. The execution entry points here also resolve the collaborators from
THIS module's globals, so a monkeypatched ``spawn.core._build_child_agent`` (or
``_execute_subagent``) still redirects a run exactly as it did before the split.
"""

import asyncio
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from config.features import LANE_SYSTEM as LANE_SYSTEM
from ..config import get_config
from ..types.capability import SubagentSessionRole as SubagentSessionRole
from ..types.functional_role import FunctionalRole as FunctionalRole
from ..types.registry import (
    ExecutionStatus as ExecutionStatus,
    RunOutcome as RunOutcome,
    RunOutcomeStatus as RunOutcomeStatus,
    SubagentRunRecord as SubagentRunRecord,
)
from ..roles import RoleDefinition as RoleDefinition
from ..roles import load_role_definition
from ..registry import register_run as register_run
from ..registry import get_run as get_run
from ..registry import mark_run_running as mark_run_running
from runtime.session.project_dir import current_project_dir
from ..registry.reconciliation import resolve_run_orphan_reason
from ..capabilities import resolve_subagent_capabilities
from ..output_caps import resolve_child_max_output_tokens, resolve_subagent_output_caps
from ..hooks.progress import fire_ended_hook as fire_ended_hook
from ..hooks.progress import fire_progress_hook as fire_progress_hook
from .depth import (
    get_subagent_depth as get_subagent_depth,
    validate_spawn_depth as validate_spawn_depth,
    validate_concurrent_children as validate_concurrent_children,
)
from .target_policy import validate_target_policy as validate_target_policy
from .plan import (
    resolve_model_and_thinking_plan,
    resolve_role_model_profile,
    resolve_run_timeout_for_requester,
)
from .text_helpers import normalize_subagent_task_name
from .request import SpawnRequest
from .system_prompt import SubagentPromptContext, build_subagent_system_prompt_from_context
from .text_helpers import build_subagent_initial_user_message
from .inherited_tool_policy import apply_tool_policy as apply_tool_policy
from .attachments import materialize_subagent_attachments
from .ownership import resolve_spawn_ownership
from .text_helpers import resolve_spawn_accepted_note
from .runtime_isolation import (
    resolve_runtime_isolation,
    validate_runtime_isolation,
    validate_cwd_restriction,
)
from .origin_routing import resolve_requester_origin_for_child
from .gateway_dispatch import resolve_least_privilege_scopes
from ..structured_output import build_structured_output_prompt
from ..hooks.progress import fire_spawned_hook
from .handoff import (
    _HANDOFF_FIELDS as _HANDOFF_FIELDS,
    _HANDOFF_JSON_BLOCK as _HANDOFF_JSON_BLOCK,
    _normalise_handoff as _normalise_handoff,
    _extract_handoff_json as _extract_handoff_json,
    _extract_result_text as _extract_result_text,
)
from .validation import (
    _VALID_AGENT_ID as _VALID_AGENT_ID,
    _SPAWN_CONTROL_TOOLS as _SPAWN_CONTROL_TOOLS,
    SpawnResult,
    _validate_spawn_request,
    _resolve_functional_role,
    _check_role_containment,
    _resolve_child_tool_policy,
    validate_writable_dirs,
    external_writable_dirs,
)
from .isolation import (
    _ISOLATION_PROMPT_NOTE,
    _is_inside_isolated_worktree as _is_inside_isolated_worktree,
    _create_isolated_child_workspace,
)
from .child_agent_factory import (
    _STRUCTURED_OUTPUT_REJECTION_MARKERS as _STRUCTURED_OUTPUT_REJECTION_MARKERS,
    _is_structured_output_rejection as _is_structured_output_rejection,
    _effective_child_deny as _effective_child_deny,
    _bind_child_run_context as _bind_child_run_context,
    _effective_child_summary_tokens as _effective_child_summary_tokens,
    _compression_threshold_for_children as _compression_threshold_for_children,
    _build_child_middlewares as _build_child_middlewares,
    _assert_child_token_floor as _assert_child_token_floor,
    _assemble_child_tools as _assemble_child_tools,
    _select_child_llm as _select_child_llm,
    _child_model_identity as _child_model_identity,
    _build_child_agent as _build_child_agent,
)
from . import ptc_prefill as _ptc_prefill_mod
from .ptc_prefill import (
    _ptc_preview as _ptc_preview,
    _render_ptc_progress as _render_ptc_progress,
    _ptc_tools_map,
)
from . import lifecycle as _lifecycle
from .lifecycle import (
    ExecutionSeams,
    default_seams as default_seams,
    _load_warned_runs as _load_warned_runs,
    _is_run_killed as _is_run_killed,
    _fail_run_load_timeout as _fail_run_load_timeout,
    _notify_load_warning as _notify_load_warning,
    _wait_for_load_gate as _wait_for_load_gate,
    _RunWallClock as _RunWallClock,
    _reset_child_attempt as _reset_child_attempt,
    release_child_session_state as release_child_session_state,
    _release_child_resources as _release_child_resources,
    _finalize_child_run as _finalize_child_run,
    _run_goal_loop as _run_goal_loop,
    _first_turn_self_evident as _first_turn_self_evident,
    _rollback_spawn,
)


def _execution_seams() -> ExecutionSeams:
    """The execution loop's collaborators, resolved from THIS module's globals.

    The tests drive the facade (they monkeypatch ``_build_child_agent``,
    ``_execute_subagent``, ``_finalize_child_run`` … here), so the bundle has to
    be rebuilt per call instead of bound once at import time.
    """
    return ExecutionSeams(
        execute_subagent=_execute_subagent,
        build_child_agent=_build_child_agent,
        try_ptc_prefill=_try_ptc_prefill,
        bind_child_run_context=_bind_child_run_context,
        run_goal_loop=_run_goal_loop,
        release_child_resources=_release_child_resources,
        finalize_child_run=_finalize_child_run,
    )


async def _execute_subagent_with_lane(
    run: SubagentRunRecord,
    system_prompt: str,
    user_message: str,
    tools: list | None,
    timeout_seconds: float,
    model_override: str | None = None,
    model_tier: str | None = None,
    model_profile: dict[str, str] | None = None,
    extra_tools: list[str] | None = None,
    output_schema: dict | None = None,
    goal_max_turns: int = 5,
) -> None:
    """Facade for :func:`lifecycle._execute_subagent_with_lane` (see there)."""
    await _lifecycle._execute_subagent_with_lane(
        run=run,
        system_prompt=system_prompt,
        user_message=user_message,
        tools=tools,
        timeout_seconds=timeout_seconds,
        model_override=model_override,
        model_tier=model_tier,
        model_profile=model_profile,
        extra_tools=extra_tools,
        output_schema=output_schema,
        goal_max_turns=goal_max_turns,
        seams=_execution_seams(),
    )


async def _execute_subagent(
    run: SubagentRunRecord,
    system_prompt: str,
    user_message: str,
    tools: list | None,
    timeout_seconds: float,
    model_override: str | None = None,
    model_tier: str | None = None,
    model_profile: dict[str, str] | None = None,
    extra_tools: list[str] | None = None,
    output_schema: dict | None = None,
    *,
    goal_max_turns: int = 5,
) -> None:
    """Facade for :func:`lifecycle._execute_subagent` (see there)."""
    await _lifecycle._execute_subagent(
        run,
        system_prompt=system_prompt,
        user_message=user_message,
        tools=tools,
        timeout_seconds=timeout_seconds,
        model_override=model_override,
        model_tier=model_tier,
        model_profile=model_profile,
        extra_tools=extra_tools,
        output_schema=output_schema,
        goal_max_turns=goal_max_turns,
        seams=_execution_seams(),
    )


async def _execute_subagent_scoped(
    run: SubagentRunRecord,
    system_prompt: str,
    user_message: str,
    tools: list | None,
    timeout_seconds: float,
    model_override: str | None = None,
    model_tier: str | None = None,
    model_profile: dict[str, str] | None = None,
    extra_tools: list[str] | None = None,
    output_schema: dict | None = None,
    *,
    goal_max_turns: int = 5,
) -> None:
    """Facade for :func:`lifecycle._execute_subagent_scoped` (see there)."""
    await _lifecycle._execute_subagent_scoped(
        run,
        system_prompt=system_prompt,
        user_message=user_message,
        tools=tools,
        timeout_seconds=timeout_seconds,
        model_override=model_override,
        model_tier=model_tier,
        model_profile=model_profile,
        extra_tools=extra_tools,
        output_schema=output_schema,
        goal_max_turns=goal_max_turns,
        seams=_execution_seams(),
    )


async def _try_ptc_prefill(
    run: SubagentRunRecord,
    tools: list | None,
    effective_deny: list[str],
    output_schema: dict | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Facade for :func:`ptc_prefill._try_ptc_prefill` (see there).

    The tool-map builder is resolved from THIS module's globals, so a
    monkeypatched ``spawn.core._ptc_tools_map`` still feeds the replay path.
    """
    return await _ptc_prefill_mod._try_ptc_prefill(
        run, tools, effective_deny, output_schema, tools_map_builder=_ptc_tools_map
    )


async def _materialize_child_attachments(
    attachments: list[dict] | None,
    cwd: str | None,
    config: Any,
) -> tuple[str | None, str | None, str, SpawnResult | None]:
    """Phase 7: materialize attachments into the child workspace.

    Returns ``(attachments_dir, attachments_root_dir, prompt_suffix, refusal)``.
    """
    if not attachments or not config.attachments_enabled:
        return None, None, "", None
    workspace = Path(cwd) if cwd else None
    mat_result = await materialize_subagent_attachments(
        attachments,
        child_workspace=workspace,
        max_files=config.attachments_max_files,
        max_file_bytes=config.attachments_max_file_bytes,
        max_total_bytes=config.attachments_max_total_bytes,
    )
    if mat_result.status == "error":
        return None, None, "", SpawnResult(status="error", error=mat_result.error)
    if mat_result.status == "ok" and mat_result.abs_dir:
        return mat_result.abs_dir, mat_result.root_dir, mat_result.system_prompt_suffix, None
    return None, None, "", None


def _assemble_child_prompts(
    run: SubagentRunRecord,
    *,
    task: str,
    role: SubagentSessionRole,
    functional_role: FunctionalRole,
    role_def: RoleDefinition | None,
    child_depth: int,
    max_depth: int,
    child_session_key: str,
    controller_session_key: str,
    requester_display_key: str,
    attachment_prompt_suffix: str,
    isolated: bool,
    output_schema: dict | None,
    persona_prompt: str | None = None,
    environment: dict | None = None,
    expert_id: str | None = None,
    available_skills: str = "",
) -> tuple[str, str]:
    """Phase 10: the child's system prompt and initial user message."""
    system_prompt = build_subagent_system_prompt_from_context(
        SubagentPromptContext(
            role=role,
            task=task,
            functional_role=functional_role,
            role_description=role_def.description if role_def else "",
            role_prompt_body=role_def.prompt_body if role_def else "",
            requester_label=requester_display_key,
            depth=child_depth,
            max_depth=max_depth,
            child_session_key=child_session_key,
            requester_session_key=controller_session_key,
            can_spawn=role == SubagentSessionRole.ORCHESTRATOR,
            environment=environment,
            expert_id=expert_id,
            available_skills=available_skills,
        )
    )

    # An expert persona rides BEHIND the role prompt (the registry-defined
    # domain identity for expert-panel / meeting participants).
    if persona_prompt:
        system_prompt = f"{system_prompt}\n\n## Expert Persona\n\n{persona_prompt.strip()}"

    # A child is told its frozen write scope up front. The directive is derived
    # from the run record (not from a model-supplied argument), so the prompt
    # and the enforcement layer cannot drift apart.
    from .system_prompt import writable_dirs_directive

    writable_directive = writable_dirs_directive(run.writable_dirs)
    if writable_directive:
        system_prompt = f"{system_prompt}\n{writable_directive}"

    # Append attachment-aware and isolation suffixes to the system prompt.
    if attachment_prompt_suffix:
        system_prompt = f"{system_prompt}\n{attachment_prompt_suffix}"

    if isolated:
        system_prompt = f"{system_prompt}\n{_ISOLATION_PROMPT_NOTE}"

    user_message = build_subagent_initial_user_message(
        task,
        depth=child_depth,
        max_depth=max_depth,
    )
    # The runtime mode is delivered as a separate role-switch HumanMessage
    # assembled by lifecycle, keeping the task message free of control tags.
    # The per-step JSON schema rides with the task in the HumanMessage rather
    # than the system prompt: chained steps on one reused child session can have
    # different output_schema values, and mutating the system prompt per step
    # would invalidate the cached prefix. The request-level response_format
    # still enforces the schema at generation time.
    if output_schema:
        schema_prompt = build_structured_output_prompt(output_schema).strip()
        if schema_prompt:
            user_message = f"{user_message}\n\n{schema_prompt}"
    return system_prompt, user_message


def _stamp_taskflow_context(
    child_session_key: str, flow_id: str | None, step_id: str | None
) -> None:
    """Stamp a TaskFlow step child with the flow/step it is executing."""
    if not flow_id:
        return
    from runtime import StateKey, state_register_mem

    state_register_mem.set_state(child_session_key, StateKey.FLOW_ID, flow_id)
    if step_id:
        state_register_mem.set_state(child_session_key, StateKey.STEP_ID, step_id)


def _clamp_expert_windows(
    expert_id: str | None,
    max_output_tokens: int | None,
    context_window: int | None,
) -> tuple[int | None, int | None]:
    """Clamp an expert's window overrides to the main agent's caps.

    A spawn must never hand a child a window larger than its parent's. The
    expert override is runtime configuration, so clamp (with a warning) rather
    than refuse the spawn — the child still runs, inside the main budget.
    """
    if not expert_id:
        return max_output_tokens, context_window
    from config.features import main_window_caps

    main_context, main_output = main_window_caps()
    if context_window is not None and main_context is not None and context_window > main_context:
        logger.warning(
            "Expert {} context_window={} exceeds main agent's={}; clamping to main",
            expert_id,
            context_window,
            main_context,
        )
        context_window = main_context
    if (
        max_output_tokens is not None
        and main_output is not None
        and max_output_tokens > main_output
    ):
        logger.warning(
            "Expert {} max_output={} exceeds main agent's={}; clamping to main",
            expert_id,
            max_output_tokens,
            main_output,
        )
        max_output_tokens = main_output
    return max_output_tokens, context_window


def _resolve_requester_team_id(requester_session_key: str) -> str | None:
    """Return the requester session's bound team, resolved mem -> DB (fail-open: None).

    Identity is advisory: a spawn must never fail because team lookup did. The
    read mirrors ``server.service.session.team_binding.get_team_binding`` (mem
    first, DB fallback) but stays local to the agent layer (no server import).
    """
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        from ..registry.session_keys import normalize_session_key

        bare = normalize_session_key(requester_session_key)
        value = state_register_mem.get_state(bare, StateKey.TEAM_ID, None)
        if not isinstance(value, str) or not value:
            value = state_register_db.get_state(bare, StateKey.TEAM_ID, None)
        return value if isinstance(value, str) and value else None
    except Exception:  # noqa: BLE001 - identity is advisory, never blocks a spawn
        return None


def _stamp_expert_context(
    child_session_key: str,
    expert_id: str | None,
    *,
    iteration_budget: int | None = None,
    max_output_tokens: int | None = None,
    context_window: int | None = None,
) -> None:
    """Bind one child to its expert's private skills and runtime overrides."""
    if not expert_id:
        return
    from runtime import StateKey, state_register_mem

    max_output_tokens, context_window = _clamp_expert_windows(
        expert_id, max_output_tokens, context_window
    )

    state_register_mem.set_state(child_session_key, StateKey.EXPERT_ID, expert_id)
    overrides = {
        key: value
        for key, value in (
            ("iteration_budget", iteration_budget),
            ("max_output_tokens", max_output_tokens),
            ("context_window", context_window),
        )
        if value is not None
    }
    if overrides:
        state_register_mem.set_state(child_session_key, StateKey.EXPERT_CONFIG_OVERRIDE, overrides)


def _expert_available_skills(
    expert_id: str | None,
    functional_role: FunctionalRole,
    skills_whitelist: list[str] | None,
) -> str:
    """Render the builtin + private skill block shown in an expert prompt."""
    if not expert_id:
        return ""
    from skills.loader import get_skills_text

    try:
        # Shared system prompt across modes: do not vary skill visibility by mode.
        return get_skills_text(
            selected_skill_names=list(skills_whitelist) if skills_whitelist else None,
            caller_scope="subagent",
            caller_role=None,
            expert_id=expert_id,
        )
    except Exception as exc:
        logger.warning("expert skill prompt unavailable for {}: {}", expert_id, exc)
        return ""


def _stamp_approval_context(child_session_key: str, approval_context: dict | None) -> None:
    """Give one child the approval a human granted for a high-risk keyword.

    The entry lives in the child's own register (never the parent's), so it
    authorizes THIS spawn only; a later unrelated spawn has to ask again.
    """
    if not isinstance(approval_context, dict):
        return
    keyword = str(approval_context.get("keyword") or "").strip()
    if not keyword:
        return
    from runtime import StateKey, state_register_mem

    state_register_mem.set_state(
        child_session_key,
        StateKey.KEYWORD_APPROVALS,
        [
            {
                "keyword": keyword,
                "tool": str(approval_context.get("tool") or "").strip(),
                "args_hash": str(approval_context.get("args_hash") or "").strip(),
            }
        ],
    )


async def spawn_subagent_direct(
    request: SpawnRequest | None = None,
    **legacy: Any,
) -> SpawnResult:
    """Validate, register, and launch a sub-agent as a background task.

    Accepts a :class:`SpawnRequest`; the historical keyword-argument shape is
    still supported through ``SpawnRequest.from_legacy`` (dozens of call sites
    and tests use it, and a hard cutover would be a compatibility break with no
    functional gain). Passing both forms at once is a caller bug.
    """
    if request is None:
        request = SpawnRequest.from_legacy(**legacy)
    elif legacy:
        raise TypeError(
            "spawn_subagent_direct() accepts a SpawnRequest OR keyword arguments, not both"
        )
    return await _spawn_subagent(request)


async def _confirm_external_writable_dirs(
    external_dirs: list[str], requester_session_key: str
) -> SpawnResult | None:
    """Ask the operator before a MAIN agent grants out-of-project write access.

    Reuses the HITL ``interrupt`` transport. Headless turns (an explicit empty
    operator scope) fail closed: without anyone to answer, external access is
    refused rather than silently granted. A missing transport / malformed reply
    is likewise a refusal. Returns ``None`` on approval, a refusal SpawnResult
    otherwise.
    """
    from agent.middlewares.humanInTheLoop.approval_scope import no_operator_in_scope
    from agent.middlewares.humanInTheLoop.types import (
        ActionRequest,
        HITLRequest,
        ReviewConfig,
        interrupt,
    )

    shown = ", ".join(external_dirs)
    if no_operator_in_scope():
        return SpawnResult(
            status="forbidden",
            error=(
                f"External writable_dirs ({shown}) require operator approval, but this "
                "turn has no operator available. Re-spawn in a user-driven turn or "
                "use directories inside the project."
            ),
        )
    try:
        action_request = ActionRequest(
            name="sessions_spawn",
            args={"writable_dirs": external_dirs},
            description=(f"Allow the subagent to WRITE outside the project in: {shown}?"),
        )
        review_config = ReviewConfig(
            action_name="sessions_spawn",
            allowed_decisions=["approve", "reject"],
        )
        request = HITLRequest(
            action_requests=[action_request],
            review_configs=[review_config],
        )
    except Exception:  # noqa: BLE001 - schema drift must fail closed, not widen
        return SpawnResult(status="error", error=f"Could not build approval request for {shown}")
    try:
        response = interrupt(request)
    except Exception:  # noqa: BLE001 - no transport / cancelled = no approval
        return SpawnResult(
            status="forbidden", error=f"External writable_dirs ({shown}) were not approved"
        )
    decisions = dict(response or {}).get("decisions", [])
    decision_type = ""
    if decisions:
        first = decisions[0]
        decision_type = (
            first.get("type", "") if isinstance(first, dict) else getattr(first, "type", "")
        )
    if decision_type not in {"approve", "approve_dir", "yolo"}:
        return SpawnResult(
            status="forbidden", error=f"User denied external write access to {shown}"
        )
    return None


@dataclass
class _SpawnState:
    """Mutable per-spawn state threaded through the ordered admission phases."""

    request: SpawnRequest
    config: Any
    writable_dirs: list[str] = field(default_factory=list)
    cwd: str | None = None
    child_depth: int = 0
    is_main_agent: bool = True
    project_root: Any = None
    isolation_cfg: Any = None
    normalized_task_name: str | None = None
    ownership: Any = None
    child_session_key: str = ""
    role: Any = None
    isolated_workspace: Any = None
    functional_role: Any = None
    role_def: Any = None
    expert_available_skills: Any = None
    model_plan: Any = None
    role_model_profile: Any = None
    child_origin: Any = None
    child_scopes: Any = None
    attachments_dir: Any = None
    attachments_root_dir: Any = None
    attachment_prompt_suffix: str = ""
    run: Any = None
    extra_tool_names: list[str] = field(default_factory=list)
    timeout_seconds: float = 0.0


async def _admit_spawn(state: _SpawnState) -> SpawnResult | None:
    """Phases 1–3: request validation, writable_dirs gate, runtime isolation."""
    request = state.request
    task = request.task
    agent_id = request.agent_id
    requester_session_key = request.requester_session_key
    cwd = request.cwd
    writable_dirs = list(request.writable_dirs or [])

    # --- Phases 1–2: input validation and the admission gate ---
    config = state.config
    child_depth, refusal = _validate_spawn_request(task, agent_id, requester_session_key, config)
    if refusal is not None:
        logger.warning(
            "spawn refused: reason={} agent={} depth={} requester={}",
            refusal.error,
            agent_id,
            child_depth,
            requester_session_key,
        )
        return refusal

    # --- Phase 2.5: writable_dirs admission gate ---
    # The requester's frozen scope defines what a descendant may narrow. No run
    # record for the requester = main agent (unrestricted, but external dirs
    # need an operator confirmation below).
    from ..registry import get_run_by_child_session_key as _get_requester_run

    requester_run = _get_requester_run(requester_session_key)
    is_main_agent = requester_run is None
    requester_writable_dirs = (
        list(getattr(requester_run, "writable_dirs", None) or []) if requester_run else []
    )
    project_root = cwd or current_project_dir(requester_session_key)
    if not writable_dirs:
        # Default to the requester's frozen scope (or the project root for the
        # main agent) so check_writable_dir is active even when the caller
        # omits an explicit scope. Inheriting the parent scope keeps descendants
        # from widening beyond what the parent was granted.
        writable_dirs = [str(project_root)] if is_main_agent else requester_writable_dirs
    allowed, scope_reason = validate_writable_dirs(
        writable_dirs, requester_writable_dirs, is_main_agent, project_root
    )
    if not allowed:
        logger.warning(
            "spawn refused: writable_dirs ({}) requester={}", scope_reason, requester_session_key
        )
        return SpawnResult(status="forbidden", error=scope_reason)

    # A main agent may name directories outside the project. Only the FIRST
    # layer (main → child) asks the operator; descendants were already confined
    # to an in-scope subset above, so no prompt is needed for them.
    if is_main_agent and writable_dirs:
        external = external_writable_dirs(writable_dirs, project_root)
        if external:
            hitl_refusal = await _confirm_external_writable_dirs(external, requester_session_key)
            if hitl_refusal is not None:
                return hitl_refusal
            from agent.tools.pub_base.path_utils import add_writable_dirs_allowlist

            add_writable_dirs_allowlist(external, requester_session_key)

    # --- Phase 3: Runtime isolation & cwd ---
    isolation_cfg = resolve_runtime_isolation(requester_session_key, agent_id=agent_id, cwd=cwd)
    iso_ok, iso_reason = validate_runtime_isolation(isolation_cfg)
    if not iso_ok:
        logger.warning(
            "spawn refused: runtime isolation ({}) agent={} requester={}",
            iso_reason,
            agent_id,
            requester_session_key,
        )
        return SpawnResult(status="forbidden", error=iso_reason)

    # Inherit the parent's workspace when the caller does not specify one
    if cwd is None:
        from .runtime_isolation import resolve_spawned_workspace_inheritance

        cwd = resolve_spawned_workspace_inheritance(requester_session_key, agent_id)

    # Enforce directory-prefix allowlist from the isolation policy
    if cwd:
        cwd_ok, cwd_reason = validate_cwd_restriction(cwd, isolation_cfg.allowed_cwd_prefixes)
        if not cwd_ok:
            logger.warning(
                "spawn refused: cwd restriction ({}) agent={} cwd={}",
                cwd_reason,
                agent_id,
                cwd,
            )
            return SpawnResult(status="forbidden", error=cwd_reason)

    state.child_depth = child_depth
    state.is_main_agent = is_main_agent
    state.project_root = project_root
    state.writable_dirs = writable_dirs
    state.isolation_cfg = isolation_cfg
    state.cwd = cwd
    state.normalized_task_name = normalize_subagent_task_name(request.task_name)
    return None


async def _resolve_spawn_identity(state: _SpawnState) -> SpawnResult | None:
    """Phases 4–6: ownership, isolation, capability/model/origin resolution."""
    request = state.request
    agent_id = request.agent_id
    requester_session_key = request.requester_session_key
    cwd = state.cwd
    child_depth = state.child_depth

    # --- Phase 4: Ownership & capability resolution ---
    ownership = resolve_spawn_ownership(
        requester_session_key=requester_session_key,
        completion_owner_key=request.completion_owner_key,
    )

    # Build a globally-unique session key for the child (or continue an
    # existing chain session: same checkpoint thread, new run record).
    existing_session_key = (request.existing_session_key or "").strip() or None
    child_session_key = existing_session_key or f"agent:{agent_id}:subagent:{uuid.uuid4()}"
    role, _ = resolve_subagent_capabilities(child_depth)

    # A human-approved high-risk keyword rides into THIS spawn only: the child's
    # guardrails read the approval from its own register, so the next unrelated
    # spawn asks again.
    _stamp_approval_context(child_session_key, request.approval_context)

    # --- Phase 4.1: Workspace isolation (opt-in) ---
    cwd, isolated_workspace, refusal = _create_isolated_child_workspace(
        request.isolation, cwd, child_session_key
    )
    if refusal is not None:
        return refusal

    # --- Phase 4.5: Functional role resolution ---
    # Both runtime modes share the single dual-mode role definition.
    functional_role = _resolve_functional_role(request.functional_role_hint, agent_id)
    role_def: RoleDefinition | None = load_role_definition(functional_role)
    expert_available_skills = _expert_available_skills(
        request.expert_id, functional_role, request.skills_whitelist
    )

    # --- Phase 4.6: capability containment (role allow-list) ---
    # Specialized role → the roles its allow-list permits (its own role; an
    # executor also the read-only researcher / librarian). See
    # _check_role_containment and SPAWN_ALLOWED_CHILD_ROLES.
    # Refused here, before the model plan and the attachment materialization, and
    # the isolated workspace a refusal may have cut is discarded like any other.
    containment_error = _check_role_containment(requester_session_key, functional_role)
    if containment_error is not None:
        logger.warning(
            "spawn refused: capability containment child_role={} requester={}",
            functional_role,
            requester_session_key,
        )
        if isolated_workspace is not None:
            # A refused spawn must not leave its private copy behind: nothing
            # will ever merge it (no run record).
            from ..isolation import discard_isolated_workspace

            discard_isolated_workspace(isolated_workspace.meta_dir)
        return SpawnResult(status="forbidden", error=containment_error)

    # --- Phase 5: Model & thinking plan ---
    model_plan = resolve_model_and_thinking_plan(
        model_override=request.model,
        thinking_override_raw=request.thinking,
        requester_thinking=None,
        target_agent_thinking=None,
        model_tier=role_def.model_tier if role_def else None,
    )

    # The requester session may pin a MODEL per functional role (preset subagent models):
    # a profile descriptor that outranks the role's model_tier. None = tier.
    role_model_profile = resolve_role_model_profile(requester_session_key, functional_role)

    # --- Phase 6: Origin routing ---
    child_origin = resolve_requester_origin_for_child(requester_session_key, agent_id=agent_id)
    child_scopes = resolve_least_privilege_scopes(agent_id, role)

    state.ownership = ownership
    state.child_session_key = child_session_key
    state.role = role
    state.cwd = cwd
    state.isolated_workspace = isolated_workspace
    state.functional_role = functional_role
    state.role_def = role_def
    state.expert_available_skills = expert_available_skills
    state.model_plan = model_plan
    state.role_model_profile = role_model_profile
    state.child_origin = child_origin
    state.child_scopes = child_scopes
    return None


async def _register_spawn_run(state: _SpawnState) -> SpawnResult | None:
    """Phases 7–8.6: attachments, tool policy, run registration and stamps."""
    request = state.request
    requester_session_key = request.requester_session_key
    cwd = state.cwd
    config = state.config
    child_session_key = state.child_session_key
    isolated_workspace = state.isolated_workspace
    ownership = state.ownership
    role_def = state.role_def
    role = state.role
    functional_role = state.functional_role
    model_plan = state.model_plan

    # --- Phase 7: Attachment materialization ---
    (
        attachments_dir,
        attachments_root_dir,
        attachment_prompt_suffix,
        refusal,
    ) = await _materialize_child_attachments(request.attachments, cwd, config)
    if refusal is not None:
        await _rollback_spawn(child_session_key, None, attachments_dir, attachments_root_dir)
        if isolated_workspace is not None:
            # A failed spawn must not leave its copy behind: nothing will
            # ever merge it (no run record), so it is discarded here.
            from ..isolation import discard_isolated_workspace

            discard_isolated_workspace(isolated_workspace.meta_dir)
        return refusal

    # --- Phases 8–8.6: tool policy, then registry registration ---
    tool_allow, tool_deny = _resolve_child_tool_policy(role_def, role, request.extra_tools)
    extra_tool_names: list[str] = list(dict.fromkeys(request.extra_tools or []))

    # A descendant may never outlive its parent's remaining subtree budget.
    # Resolved BEFORE registration so the frozen value is what grandchildren read.
    timeout_seconds = resolve_run_timeout_for_requester(
        requester_session_key, request.run_timeout_seconds
    )
    fork_from_session_key = (request.fork_from_session_key or "").strip() or None

    run = register_run(
        child_session_key=child_session_key,
        requester_session_key=ownership.completion_requester_session_key,
        task=request.task,
        task_name=state.normalized_task_name,
        cleanup=request.cleanup,
        agent_id=request.agent_id,
        thinking=model_plan.thinking_override or request.thinking,
        max_output_tokens=resolve_child_max_output_tokens(
            model_profile=state.role_model_profile,
            model_override=request.model,
            functional_role=functional_role,
            model_tier=model_plan.model_tier,
            role=role,
        ),
        run_timeout_seconds=timeout_seconds,
        depth=state.child_depth,
        label=request.label,
        functional_role=functional_role,
        inherited_tool_allow=tool_allow,
        inherited_tool_deny=tool_deny,
        scopes=state.child_scopes,
        output_schema=request.output_schema,
        step_id=request.step_id,
        flow_id=request.flow_id,
        attachments_dir=attachments_dir,
        attachments_root_dir=attachments_root_dir,
        controller_session_key=ownership.controller_session_key,
        completion_owner_session_key=ownership.completion_requester_session_key,
        spawned_by=requester_session_key,
        spawned_cwd=cwd,
        writable_dirs=state.writable_dirs,
        expects_completion_message=request.expects_completion_message,
        wake_on_descendant_settle=True,  # auto-resume parent when child tree settles
        expert_id=request.expert_id,
        team_id=_resolve_requester_team_id(requester_session_key),
        chain_id=request.chain_id,
        chain_position=request.chain_position,
        fork_from_session_key=fork_from_session_key,
    )

    # TaskFlow context is a read-only marker for this child: the evidence
    # recorder reads it when a terminal/python_repl verification runs, so a
    # flow's finish gate can query by flow_id instead of first reconstructing
    # the session set from its steps. Set AFTER registration (a refused spawn
    # leaves no run and must not leave a stale marker).
    _stamp_taskflow_context(child_session_key, request.flow_id, request.step_id)
    _stamp_expert_context(
        child_session_key,
        request.expert_id,
        iteration_budget=request.iteration_budget,
        max_output_tokens=request.max_output_tokens_override,
        context_window=request.context_window_override,
    )

    caps = resolve_subagent_output_caps(run.max_output_tokens)
    logger.info(
        "Subagent run {}: functional_role={} max_output_tokens={} "
        "result_caps(stored={}B delivery={}c summary={}c judge={}c transcript={}/{}t)",
        run.run_id,
        functional_role,
        run.max_output_tokens,
        caps.stored_bytes,
        caps.delivery_chars,
        caps.summary_chars,
        caps.judge_chars,
        caps.transcript_tokens,
        caps.per_message_tokens,
    )

    # Track the expected terminal generation so orphan detection can notice if the run stalls
    from ..registry.terminal_gen import get_terminal_gen_tracker

    get_terminal_gen_tracker().register_expected(run.run_id, run.generation)

    child_origin = state.child_origin
    if child_origin.channel or child_origin.account_id:
        from ..registry.memory import update as update_run

        origin_data = child_origin.model_dump(exclude_none=True)
        update_run(run.run_id, origin_data=origin_data)

    state.attachments_dir = attachments_dir
    state.attachments_root_dir = attachments_root_dir
    state.attachment_prompt_suffix = attachment_prompt_suffix
    state.extra_tool_names = extra_tool_names
    state.timeout_seconds = timeout_seconds
    state.run = run
    return None


async def _launch_spawn_run(state: _SpawnState) -> SpawnResult:
    """Phases 10–12: prompts, background launch, hook dispatch and result."""
    request = state.request
    requester_session_key = request.requester_session_key
    config = state.config
    ownership = state.ownership
    child_session_key = state.child_session_key
    isolated_workspace = state.isolated_workspace
    role = state.role
    functional_role = state.functional_role
    role_def = state.role_def
    model_plan = state.model_plan
    run = state.run
    child_depth = state.child_depth

    # --- Phase 10: System prompt & context assembly ---
    logger.info(
        "Spawned subagent: run_id={}, child={}, role={}, depth={}, owner={}",
        run.run_id,
        child_session_key,
        role,
        child_depth,
        ownership.completion_requester_display_key,
    )

    system_prompt, user_message = _assemble_child_prompts(
        run,
        task=request.task,
        role=role,
        functional_role=functional_role,
        role_def=role_def,
        child_depth=child_depth,
        max_depth=config.max_spawn_depth,
        child_session_key=child_session_key,
        controller_session_key=ownership.controller_session_key,
        requester_display_key=ownership.completion_requester_display_key,
        attachment_prompt_suffix=state.attachment_prompt_suffix,
        isolated=isolated_workspace is not None,
        output_schema=request.output_schema,
        persona_prompt=request.persona_prompt,
        environment=request.environment,
        expert_id=request.expert_id,
        available_skills=state.expert_available_skills,
    )
    # Warn if the run already looks orphaned at creation time (e.g. parent disconnected)
    orphan_reason = resolve_run_orphan_reason(run)
    if orphan_reason:
        logger.warning("Spawned run {} appears orphaned at creation: {}", run.run_id, orphan_reason)

    # --- Phase 11: Launch background execution ---
    from agent.tools import build_main_tools

    from config.features import COMPLETION_JUDGE

    effective_goal_max_turns = (
        int(request.goal_max_turns)
        if request.goal_max_turns is not None
        else int(COMPLETION_JUDGE["goal_max_turns"])
    )

    bg_task = asyncio.create_task(
        _execute_subagent_with_lane(
            run=run,
            system_prompt=system_prompt,
            user_message=user_message,
            tools=build_main_tools(),
            timeout_seconds=state.timeout_seconds,
            model_override=model_plan.resolved_model,
            model_tier=model_plan.model_tier,
            model_profile=state.role_model_profile,
            extra_tools=state.extra_tool_names,
            output_schema=request.output_schema,
            goal_max_turns=effective_goal_max_turns,
        )
    )

    from ..registry import register_task

    register_task(run.run_id, bg_task)

    # --- Phase 12: Hook dispatch & return ---
    try:
        await fire_spawned_hook(run)
    except Exception as e:
        logger.debug("fire_spawned_hook error for run {}: {}", run.run_id, e)

    accepted_note = resolve_spawn_accepted_note(requester_session_key)
    if isolated_workspace is not None:
        accepted_note = (
            f"{accepted_note} [isolated workspace: the run works in a private copy; "
            "its changes are merged back when it completes]"
        ).strip()

    return SpawnResult(
        status="accepted",
        child_session_key=child_session_key,
        run_id=run.run_id,
        task_name=state.normalized_task_name,
        note=accepted_note,
    )


async def _spawn_subagent(request: SpawnRequest) -> SpawnResult:
    """The orchestration behind :func:`spawn_subagent_direct` (one request in).

    Split into ordered admission phases threaded through :class:`_SpawnState`
    so each phase stays small while preserving the exact original execution
    order, early-refusal points and module-global monkeypatch seams.
    """
    state = _SpawnState(
        request=request,
        config=get_config(),
        writable_dirs=list(request.writable_dirs or []),
        cwd=request.cwd,
    )
    for phase in (_admit_spawn, _resolve_spawn_identity, _register_spawn_run):
        refusal = await phase(state)
        if refusal is not None:
            return refusal
    return await _launch_spawn_run(state)
