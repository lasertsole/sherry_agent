"""taskflow_dispatch: batch-dispatch one or more currently-ready steps.

A step is dispatchable when its status is ``ready``, or when it is ``blocked``
and its dependencies are satisfied (every referenced step is ``done``) — a
blocked step with NO dependencies is decision-blocked (judge / a
``budget_exhausted`` child) and re-dispatching it IS the supported retry, e.g.
after ``update_steps`` rewrote its task.
ALL ids are validated before any spawn, so an invalid request is all-or-nothing:
it returns an ``Error:`` and mutates nothing. Spawns happen CONCURRENTLY through
the shared, monkeypatchable ``_dispatch.dispatch_child`` seam, bounded by
``TASKFLOW_INFRA["max_parallel_dispatch"]``; a partial failure persists every
successful spawn in ONE ``update_flow`` (so a spawned child is never left
unrecorded) and names every failed step id. The flow-level
``child_session_key`` is deliberately NOT touched by this tool - per-step child
keys are authoritative.
"""

import asyncio
import time

from langchain_core.tools import tool
from loguru import logger

from config.features import TASKFLOW_INFRA
from ..config import StepStatus
from ..registry import store_sqlite
from . import _dispatch
from ._retry import (
    is_redispatch,
    normalize_policy,
    step_retry_count,
    with_judge_feedback,
)
from agent.tools.pub_base import SessionId
from ._shared import (
    apply_chain_updates,
    apply_dispatched_steps,
    apply_spawn_failures,
    clear_pause,
    build_task_with_bindings,
    build_task_with_dep_results,
    deps_satisfied,
    is_terminal,
    not_found_error,
    requester_session_key,
    spawn_failure_record,
    step_status,
    terminal_error,
    update_flow_with_conflict_retry,
)


@tool("taskflow_dispatch")
async def taskflow_dispatch(
    flow_id: str,
    step_ids: list[str],
    expected_revision: int | None = None,
    session_id: SessionId = "",
) -> str:
    """Dispatch one or more currently-ready steps of a flow (batch assignment).

    Each step must be ``ready``, or ``blocked`` with its dependencies already
    satisfied OR with no dependencies at all (a decision-blocked step — the
    judge parked it, or its child ended ``budget_exhausted``; re-dispatching it
    is the retry). Every id is validated before anything spawns: an unknown id or a
    step that is already dispatched/done rejects the whole call and changes
    nothing. On success all steps become ``dispatched`` with their own child
    session key; the batch spawns concurrently and when one spawn fails the
    others still complete — the successes are persisted and the failures are
    reported by step id. Pass expected_revision to fail fast on concurrent
    writers.

    A step carrying a retry_policy that was already dispatched once consumes
    one retry from its budget (retry_count is incremented); once the budget is
    exhausted the step is rejected before any spawn.

    The whole read → validate → spawn → persist sequence runs under the
    flow-local dispatch lock, so a concurrent manual dispatch (or a resume's
    auto-dispatch wave) sees the winner's ``dispatched`` status and refuses to
    spawn the same step twice.
    """
    flow_id = (flow_id or "").strip()
    if not flow_id:
        return "Error: flow_id is required"
    return await _dispatch_batch(
        flow_id=flow_id,
        step_ids=step_ids,
        expected_revision=expected_revision,
        session_id=session_id,
    )


async def _dispatch_batch(
    *,
    flow_id: str,
    step_ids: list[str],
    expected_revision: int | None = None,
    session_id: SessionId = "",
    auto: bool = False,
) -> str:
    """Serialize one dispatch batch on the flow-local lock.

    ``auto=True`` is the system's own wave (plan's initial ready set); the
    answer says so, which distinguishes it from a model-named manual batch.
    Both paths take the same lock, validate the same way and persist the same
    records, so an auto wave and a concurrent manual dispatch cannot both spawn
    the same step.
    """
    async with _dispatch.flow_dispatch_lock(flow_id):
        return await _taskflow_dispatch_locked(
            flow_id=flow_id,
            step_ids=step_ids,
            expected_revision=expected_revision,
            session_id=session_id,
            auto=auto,
        )


async def _taskflow_dispatch_locked(
    flow_id: str,
    step_ids: list[str],
    expected_revision: int | None = None,
    session_id: SessionId = "",
    auto: bool = False,
) -> str:
    """Body of the dispatch tool; the caller already holds the flow lock."""
    flow_id = (flow_id or "").strip()
    if not flow_id:
        return "Error: flow_id is required"

    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return not_found_error(flow_id)
    if is_terminal(flow["status"]):
        return terminal_error(flow_id, flow["status"])

    requested = [str(s).strip() for s in (step_ids or [])]
    if not requested:
        return "Error: step_ids is required"

    seen: set[str] = set()
    duplicates: list[str] = []
    for sid in requested:
        if sid in seen:
            duplicates.append(sid)
        else:
            seen.add(sid)
    if duplicates:
        return f"Error: duplicate step_id(s): {', '.join(dict.fromkeys(duplicates))}"

    state = dict(flow["state"])
    steps = list(state.get("steps") or [])
    results = list(state.get("results") or [])
    by_id = {s.get("step_id"): s for s in steps}

    # Validate the WHOLE batch first: any invalid id aborts with no spawn.
    for sid in requested:
        step = by_id.get(sid)
        if step is None:
            return f"Error: unknown step_id '{sid}'"
        status = step_status(step)
        # A blocked step is dispatchable once its dependencies are satisfied OR
        # when it has none (a decision-blocked step: the judge / a
        # budget_exhausted child parked it). The latter is the RETRY path —
        # without it a dep-less blocked step could never be re-dispatched, while
        # the completion contract explicitly allows the agent to retry (after
        # editing the task via update_steps) instead of only replanning.
        dispatchable = status == StepStatus.READY or (
            status == StepStatus.BLOCKED and deps_satisfied(step, steps)
        )
        if not dispatchable:
            if status == StepStatus.BLOCKED:
                # Name what is actually blocking the DAG instead of a bare
                # "status=blocked" the model cannot act on.
                pending = [
                    dep
                    for dep in (step.get("depends_on") or [])
                    if dep not in by_id or step_status(by_id[dep]) != StepStatus.DONE
                ]
                return (
                    f"Error: step_id '{sid}' is not dispatchable (status={status}): "
                    f"waiting on upstream step(s) {', '.join(pending) or '(unknown)'} "
                    "to reach done; wait for auto-resume to advance them (call "
                    "taskflow(action='resume') if a settled child still shows dispatched), "
                    "then retry dispatch"
                )
            return f"Error: step_id '{sid}' is not dispatchable (status={status})"
        policy = normalize_policy(step)
        if policy is not None and is_redispatch(step):
            count = step_retry_count(step)
            if count >= policy["max_retries"]:
                return (
                    f"Error: step_id '{sid}' retry budget exhausted "
                    f"(retry_count={count}, max_retries={policy['max_retries']})"
                )

    revision = (
        int(expected_revision) if expected_revision is not None else flow["expected_revision"]
    )
    requester_key = requester_session_key(session_id)

    dispatched_ids: list[str] = []
    records: list[dict] = []
    failures: list[tuple[str, Exception]] = []

    def _resolve_expert(step: dict) -> None:
        """Merge a named expert's registry config into the step (in place).

        Expert-panel binding: a step carrying ``expert: <name>`` loads the
        definition at dispatch time and applies the spawn overrides the step did
        NOT set itself (step-level values win). The persona and the skill
        whitelist ride step_spawn_kwargs → dispatch_child → SpawnRequest; the
        whitelist also merges into the step's ``skills`` so the SKILL.md
        prepend carries the expert's bound skills. A missing expert is a
        dispatch failure (returned through the normal failure channel).
        """
        expert_name = str(step.get("expert") or "").strip()
        if not expert_name:
            return
        from agent.tools.expert_registry import load_expert

        try:
            expert = load_expert(expert_name)  # ExpertRegistryError → dispatch failure
        except Exception:
            logger.warning(
                "expert resolve failed for step={}: expert={}", step.get("id"), expert_name
            )
            raise
        logger.debug("expert resolved: expert={} step={}", expert_name, step.get("id"))
        # The name IS the expert id: it selects the private skill tree and is
        # stamped onto the child session so every skill tool resolves it.
        step["expert_id"] = expert.name
        if not step.get("persona_prompt"):
            step["persona_prompt"] = expert.persona_prompt
        whitelist = list(expert.skills)
        for skill in step.get("skills_whitelist") or []:
            if skill not in whitelist:
                whitelist.append(skill)
        if whitelist:
            step["skills_whitelist"] = whitelist
            merged = [sk for sk in step.get("skills") or []]
            for skill in whitelist:
                if skill not in merged:
                    merged.append(skill)
            step["skills"] = merged
        if not step.get("step_model") and expert.model:
            step["step_model"] = expert.model
        if not step.get("step_timeout_seconds") and expert.step_timeout_seconds:
            step["step_timeout_seconds"] = expert.step_timeout_seconds
        if step.get("goal_max_turns") is None and expert.goal_max_turns is not None:
            step["goal_max_turns"] = expert.goal_max_turns
        for field_name in ("iteration_budget", "max_output_tokens", "context_window"):
            value = getattr(expert, field_name, None)
            if step.get(field_name) is None and value is not None:
                step[field_name] = value

    chain_updates: dict[str, str] = {}
    retired_keys: list[str] = []

    async def _spawn_one(
        sid: str,
    ) -> tuple[str, str | None, Exception | None, dict[str, str], list[str]]:
        """Spawn one step's child; never raises — a failure is returned."""
        step = by_id[sid]
        try:
            _resolve_expert(step)
        except Exception as exc:
            return sid, None, exc, {}, []
        feedback = str(step.get("judge_feedback") or "").strip()
        task_text = with_judge_feedback(
            build_task_with_bindings(
                build_task_with_dep_results(
                    step, steps, results, flow_id=flow_id, session_id=session_id
                ),
                step,
                steps,
                results,
            ),
            feedback,
        )
        try:
            child_key, updates, retired = await _dispatch.dispatch_taskflow_step(
                task=task_text,
                step=step,
                steps=steps,
                state=state,
                requester_session_key=requester_key,
                flow_id=flow_id,
            )
        except Exception as exc:  # tool boundary: report; the other spawns stand
            return sid, None, exc, {}, []
        return sid, child_key, None, updates, retired

    # The wave spawns CONCURRENTLY, bounded by ``max_parallel_dispatch`` (the
    # SUBAGENT lane queues anything over its own cap as PENDING, so this only
    # decides how many spawn calls are in flight at once). One step failing no
    # longer aborts the rest — every successful child is persisted below and
    # every failure is reported by step id.
    semaphore = asyncio.Semaphore(max(1, int(TASKFLOW_INFRA["max_parallel_dispatch"])))

    async def _bounded(
        sid: str,
    ) -> tuple[str, str | None, Exception | None, dict[str, str], list[str]]:
        async with semaphore:
            return await _spawn_one(sid)

    spawned = await asyncio.gather(*(_bounded(sid) for sid in requested))

    failed_records: list[dict] = []
    for sid, child_key, exc, updates, retired in spawned:
        chain_updates.update(updates)
        for key in retired:
            if key not in retired_keys:
                retired_keys.append(key)
        if exc is not None or child_key is None:
            error = exc or RuntimeError("dispatch returned no child key")
            failures.append((sid, error))
            # Persisted so the board can tell "waiting for the automatic wave"
            # from "this step's spawn failed and needs a manual retry".
            failed_records.append(
                spawn_failure_record(sid, f"{type(error).__name__}: {error}", time.time())
            )
            continue
        step = by_id[sid]
        feedback = str(step.get("judge_feedback") or "").strip()
        if feedback:
            step.pop("judge_feedback", None)
        policy = normalize_policy(step)
        if policy is not None:
            count = step_retry_count(step)
            step["retry_count"] = count + 1 if is_redispatch(step) else count
        step["status"] = str(StepStatus.DISPATCHED)
        step["child_session_key"] = child_key
        step["dispatched_at"] = time.time()
        records.append(step)
        dispatched_ids.append(sid)

    if not records:
        failed_ids = [sid for sid, _ in failures]
        first = failures[0][1]
        persist_error = await _persist_spawn_failures(
            flow_id, revision, flow, failed_records, session_id
        )
        suffix = f"; marker_write_failed={persist_error}" if persist_error else ""
        return (
            f"Error: dispatch failed for step_id(s) {failed_ids} "
            f"({type(first).__name__}: {first}); dispatched={dispatched_ids}{suffix}"
        )

    def build_state(fresh_flow: dict, _attempt: int) -> dict:
        fresh_state = dict(fresh_flow["state"])
        fresh_steps = list(fresh_state.get("steps") or [])
        fresh_state["steps"] = apply_spawn_failures(
            apply_dispatched_steps(fresh_steps, records), failed_records
        )
        apply_chain_updates(fresh_state, chain_updates, retired_keys)
        clear_pause(fresh_state)  # an explicit dispatch resolves a paused flow
        return fresh_state

    updated, error = await update_flow_with_conflict_retry(
        flow_id,
        revision,
        flow,
        build_state,
        child_keys=[str(record.get("child_session_key") or "") for record in records],
        session_id=session_id,
    )
    if updated is None:
        assert error is not None
        return error

    if failures:
        failed_text = "; ".join(f"{sid} ({type(exc).__name__}: {exc})" for sid, exc in failures)
        return f"Error: dispatch failed for step_id(s) {failed_text}; dispatched={dispatched_ids}"

    prefix = "TaskFlow steps auto-dispatched" if auto else "TaskFlow steps dispatched"
    return (
        f"{prefix}: flow_id={flow_id}, step_ids={dispatched_ids}, "
        f"revision={updated['expected_revision']}"
    )


async def _persist_spawn_failures(
    flow_id: str,
    revision: int,
    flow: dict,
    failed_records: list[dict],
    session_id: SessionId,
) -> str | None:
    """Persist failed-spawn markers when NOTHING in the batch spawned.

    With no successful spawn there is no live child key to protect, so this is
    a best-effort write: losing it costs only the board marker (the tool answer
    already names the failed step ids), never a running child.
    """

    def build_state(fresh_flow: dict, _attempt: int) -> dict:
        fresh_state = dict(fresh_flow["state"])
        fresh_steps = list(fresh_state.get("steps") or [])
        fresh_state["steps"] = apply_spawn_failures(fresh_steps, failed_records)
        return fresh_state

    _, error = await update_flow_with_conflict_retry(
        flow_id, revision, flow, build_state, child_keys=[], session_id=session_id
    )
    if error:
        logger.warning(
            "taskflow dispatch: failed-spawn markers not persisted for flow {}: {}",
            flow_id,
            error,
        )
    return error
