"""Shared, monkeypatchable dispatch seam for the taskflow tool family.

The subagent runtime is imported lazily inside ``dispatch_child`` so this
module stays importable without the spawn pipeline (the family's standalone
load contract). Tools MUST call it module-qualified (``_dispatch.dispatch_child``)
so tests can substitute the seam without touching the real pipeline.

``flow_dispatch_lock`` is the process-local serialization point for one flow's
dispatch critical section: the manual ``taskflow_dispatch`` and the resume's
auto-dispatch wave both enter it BEFORE reading the flow, so two dispatchers
cannot both observe a step as ``ready`` and spawn it. The key includes the
running loop id, so tests that create a fresh loop per test never share a lock
across loops; the weak values let an idle flow's lock disappear.
"""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from loguru import logger

_DISPATCH_LOCKS: weakref.WeakValueDictionary[tuple[int, str], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_DISPATCH_LOCKS_GUARD = threading.Lock()


@asynccontextmanager
async def flow_dispatch_lock(flow_id: str) -> AsyncIterator[None]:
    """Serialize dispatch work for ``flow_id`` on the current event loop.

    Process-local by design: a single backend process owns a flow's dispatches,
    and TaskFlow tools are main-only. A multi-process deployment would need a
    DB-backed lease, not a wider in-process lock.
    """
    key = (id(asyncio.get_running_loop()), flow_id)
    with _DISPATCH_LOCKS_GUARD:
        lock = _DISPATCH_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _DISPATCH_LOCKS[key] = lock
    async with lock:
        yield


async def dispatch_child(
    task: str,
    requester_session_key: str,
    label: str | None = None,
    functional_role: str | None = None,
    output_schema: dict | None = None,
    step_model: str | None = None,
    step_timeout_seconds: float | None = None,
    flow_id: str | None = None,
    step_id: str | None = None,
    approval_context: dict | None = None,
    step_persona: str | None = None,
    step_skills_whitelist: list[str] | None = None,
    step_goal_max_turns: int | None = None,
    environment: dict | None = None,
    expected_evidence_chain: list[dict] | None = None,
    allowed_paths: list[str] | None = None,
    prior_handoff: dict | None = None,
    expert_id: str | None = None,
    expert_iteration_budget: int | None = None,
    expert_max_output_tokens: int | None = None,
    expert_context_window: int | None = None,
    fork_from_session_key: str | None = None,
    chain_id: str | None = None,
    chain_position: str | None = None,
    existing_session_key: str | None = None,
) -> str:
    """Dispatch a detached child session and return its child_session_key.

    ``functional_role`` optionally selects a functional specialization
    (executor / explore); ``None`` keeps the
    default spawn path. ``output_schema`` is the step's expectation contract: it
    is handed to the child as a structured-output requirement (validated again on
    resume, Tier 1). ``step_model`` overrides the child model and
    ``step_timeout_seconds`` the child run timeout; both ``None`` = spawn defaults.
    ``flow_id`` / ``step_id`` are the TaskFlow context stamped on the child
    session so its verification evidence is queryable by flow.

    Raises RuntimeError unless the spawn is accepted with a child key.
    """
    from agent.tools.subagent import spawn_subagent_direct

    # Task-level environment: prefer an explicit value, else read the owning
    # flow's environment (WorkMode stage 5). Fail-open — a read error leaves
    # the child without the block but never blocks dispatch.
    source_task = ""
    if flow_id:
        try:
            from agent.tools.taskflow.registry import store_sqlite

            if environment is None:
                environment = store_sqlite.get_flow_environment_sync(flow_id)
            source_task = store_sqlite.get_flow_source_task_sync(flow_id)
        except Exception:  # noqa: BLE001 - best-effort injection
            logger.debug("taskflow flow context read failed for {}", flow_id, exc_info=True)

    # Carry the original user requirements into the child task. The step task
    # was written by the planner from the main agent's short goal and can drop
    # named requirements; the source task's clauses are authoritative.
    source_clauses: list[str] = []
    if source_task:
        from ._source_task import format_hard_constraints, source_task_clauses, split_source_task

        source_core, hard_constraints = split_source_task(source_task)
        source_clauses = source_task_clauses(source_task)
        if task:
            additions: list[str] = []
            if source_core and source_core not in task:
                additions.append(
                    f"## Original User Requirements (authoritative)\n{source_core}"
                    "\n\nIf the step task narrows these requirements (for example to only the "
                    "listed examples), the original requirements above are authoritative: "
                    "preserve the general syntax/type/behavior scope and reuse existing "
                    "repository grammar/type/AST constructs rather than inventing a narrower form."
                )
            missing_constraints = [item for item in hard_constraints if item and item not in task]
            rendered_constraints = format_hard_constraints(missing_constraints)
            if rendered_constraints:
                additions.append("## Hard constraints (authoritative)\n" + rendered_constraints)
            if additions:
                task = f"{task.rstrip()}\n\n" + "\n\n".join(additions)

    # Child tasks get a numbered PASS/FAIL acceptance checklist extracted from
    # the original requirements and the step's own normative sentences, so the
    # self-check is clause-by-clause instead of free-form prose. Fail-open: a
    # bad extraction leaves the task text untouched. The eval-side wrapper
    # checks for the ACCEPTANCE CHECKLIST label and skips its own injection when
    # we have already added one.
    if task:
        try:
            from config.features import TASKFLOW_INFRA

            if TASKFLOW_INFRA.get("reviewer_checklist_enabled", True):
                from agent.tools.taskflow.checklist_extractor import (
                    ACCEPTANCE_CHECKLIST_LABEL,
                    append_edge_case_audit,
                    augment_task_with_checklist,
                    extract_acceptance_checklist,
                )

                if ACCEPTANCE_CHECKLIST_LABEL not in task:
                    step_task = task.split("## Original User Requirements", 1)[0]
                    clauses: list[str] = []
                    seen: set[str] = set()
                    for clause in [*source_clauses, *extract_acceptance_checklist(step_task)]:
                        key = clause.lower()
                        if key not in seen:
                            seen.add(key)
                            clauses.append(clause)
                    task = augment_task_with_checklist(task, clauses)
                else:
                    task = append_edge_case_audit(task)
        except Exception:  # noqa: BLE001 - a bad extraction must not block dispatch
            logger.debug("taskflow acceptance checklist extraction failed", exc_info=True)

    from ._evidence_prepend import prepend_evidence_chain

    task = prepend_evidence_chain(task, expected_evidence_chain, allowed_paths)

    # Continuation: a replacement child inherits the previous child's reusable
    # steps and blocked branches so it does not re-explore a settled run.
    if prior_handoff:
        from agent.tools.subagent.spawn.handoff import build_continuation_task

        task = build_continuation_task(prior_handoff, task)

    spawn_kwargs: dict[str, Any] = dict(
        task=task,
        requester_session_key=requester_session_key,
        label=label,
        expects_completion_message=True,
        functional_role_hint=functional_role,
        output_schema=output_schema,
        model=step_model,
        run_timeout_seconds=step_timeout_seconds,
        flow_id=flow_id,
        step_id=step_id,
        approval_context=approval_context,
        persona_prompt=step_persona,
        skills_whitelist=step_skills_whitelist,
        goal_max_turns=step_goal_max_turns,
        environment=environment,
        writable_dirs=list(allowed_paths) if allowed_paths else None,
        expert_id=expert_id,
        iteration_budget=expert_iteration_budget,
        max_output_tokens_override=expert_max_output_tokens,
        context_window_override=expert_context_window,
    )
    if fork_from_session_key:
        spawn_kwargs["fork_from_session_key"] = fork_from_session_key
    if chain_id:
        spawn_kwargs["chain_id"] = chain_id
    if chain_position:
        spawn_kwargs["chain_position"] = chain_position
    if existing_session_key:
        spawn_kwargs["existing_session_key"] = existing_session_key
    result = await spawn_subagent_direct(**spawn_kwargs)
    if result.status != "accepted" or not result.child_session_key:
        raise RuntimeError(f"status={result.status} error={result.error}")
    return result.child_session_key


async def continue_subagent_session(
    chain_session_key: str,
    task: str,
    requester_session_key: str,
    *,
    chain_id: str | None = None,
    chain_position: str | None = None,
    **kwargs,
) -> str:
    """Start a NEW run on an existing chain child session (same checkpoint)."""
    return await dispatch_child(
        task=task,
        requester_session_key=requester_session_key,
        label=None,
        existing_session_key=chain_session_key,
        chain_id=chain_id,
        chain_position=chain_position,
        **kwargs,
    )


def _chain_session_input_tokens(session_key: str) -> int:
    """Cumulative input tokens this chain session already consumed."""
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        for key in (StateKey.TOKEN_BUDGET_INPUT_USED, StateKey.TOKEN_BUDGET_USED):
            for register in (state_register_mem, state_register_db):
                try:
                    value = register.get_state(session_key, key, None)
                except Exception:
                    value = None
                if value is not None:
                    try:
                        used = int(value)
                    except (TypeError, ValueError):
                        used = 0
                    if used > 0:
                        return used
    except Exception:
        logger.debug("chain token usage read failed", exc_info=True)
    return 0


def _fork_context_window(fork_from_session_key: str) -> int:
    """Effective context window of the fork source session (0 = unknown)."""
    from ._fork_snapshot import resolve_fork_context_window

    return resolve_fork_context_window(fork_from_session_key)


def _fork_max_output(fork_from_session_key: str) -> int | None:
    """Effective output cap of the fork source model (process default fallback)."""
    from ._fork_snapshot import resolve_fork_max_output

    return resolve_fork_max_output(fork_from_session_key)


def _fork_source_for_step(step: dict, steps: list[dict]) -> str | None:
    """The parent child session key a branch-point chain head forks from."""
    deps = [str(dep) for dep in (step.get("depends_on") or []) if str(dep).strip()]
    if len(deps) != 1:
        return None
    by_id = {str(s.get("step_id") or ""): s for s in steps if isinstance(s, dict)}
    dep = by_id.get(deps[0])
    if dep is None:
        return None
    dep_id = str(dep.get("step_id") or "")
    outdegree = sum(
        1
        for candidate in steps
        if isinstance(candidate, dict)
        and dep_id in {str(d) for d in (candidate.get("depends_on") or [])}
    )
    if outdegree <= 1:
        return None
    if str(dep.get("status") or "") != "done":
        return None
    key = str(dep.get("child_session_key") or "").strip()
    return key or None


async def dispatch_taskflow_step(
    *,
    task: str,
    step: dict,
    steps: list[dict],
    state: dict,
    requester_session_key: str,
    flow_id: str,
) -> tuple[str, dict[str, str], list[str]]:
    """Dispatch one TaskFlow step, routing chain continuations/forks.

    Returns ``(child_session_key, chain_session_updates, retired_session_keys)``.
    A flow without chain metadata (legacy/pre-existing) keeps the historical
    ``dispatch_child`` path.
    """
    from ._retry import step_spawn_kwargs

    spawn_kwargs = step_spawn_kwargs(step, flow_id=flow_id)
    from config.features import TASKFLOW_INFRA

    chain_id = str(step.get("chain_id") or "").strip() or None
    position = str(step.get("chain_position") or "").strip() or None
    if not chain_id:
        child_key = await dispatch_child(
            task=task,
            requester_session_key=requester_session_key,
            label=None,
            **spawn_kwargs,
        )
        return child_key, {}, []

    mapping = state.get("chain_session_keys")
    mapping = mapping if isinstance(mapping, dict) else {}
    chain_key = str(mapping.get(chain_id) or "").strip() or None
    fork_from = _fork_source_for_step(step, steps)
    if fork_from:
        # The dispatch lock serializes sibling branch dispatches, so the first
        # branch prepares the shared snapshot and later branches reuse it.
        try:
            from ._fork_snapshot import prepare_fork_snapshot

            await prepare_fork_snapshot(
                fork_from,
                context_window=_fork_context_window(fork_from),
                max_output=_fork_max_output(fork_from),
            )
        except Exception:  # noqa: BLE001 - snapshot preparation is fail-open
            logger.debug(
                "fork snapshot preparation skipped for {}",
                fork_from,
                exc_info=True,
            )
    updates: dict[str, str] = {}
    retired: list[str] = []

    if position != "head" and fork_from is None and chain_key:
        limit = int(TASKFLOW_INFRA.get("chain_max_tokens") or 0)
        tokens = _chain_session_input_tokens(chain_key)
        if limit > 0 and tokens > limit:
            # Rollover: next step starts a fresh session; keep the old key for
            # chain-terminal cleanup.
            child_key = await dispatch_child(
                task=task,
                requester_session_key=requester_session_key,
                label=None,
                chain_id=chain_id,
                chain_position=position,
                **spawn_kwargs,
            )
            updates[chain_id] = child_key
            retired.append(chain_key)
            return child_key, updates, retired
        child_key = await continue_subagent_session(
            chain_session_key=chain_key,
            task=task,
            requester_session_key=requester_session_key,
            chain_id=chain_id,
            chain_position=position,
            **spawn_kwargs,
        )
        updates[chain_id] = child_key
        return child_key, updates, retired

    # Chain head / standalone / fork child: normal new spawn (fork copies the
    # branch parent's checkpoint into the new child thread).
    child_key = await dispatch_child(
        task=task,
        requester_session_key=requester_session_key,
        label=None,
        fork_from_session_key=fork_from,
        chain_id=chain_id,
        chain_position=position,
        **spawn_kwargs,
    )
    if chain_id:
        updates[chain_id] = child_key
    return child_key, updates, retired
