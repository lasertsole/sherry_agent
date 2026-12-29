"""``taskflow_replan`` — regenerate a flow's remaining steps after a failure.

``taskflow_update_steps`` can already replace a DAG, but the model has to author
the whole step list by hand (and re-state the DAG it only half remembers). This
tool turns that into one call: it reads the flow, keeps every ``done``/
``dispatched`` step untouched, asks an auxiliary LLM (temperature 0) for
replacement steps for the rest, and applies the result through the same update
path — so the six safety rules and the optimistic lock still run.

Transitive invalidation follows senpi-task's ``amendRun`` idea: steps that
(directly or transitively) depend on a step whose task changed are marked
``blocked`` again, because their inputs moved. They unlock through the normal
dependency pass once the new step completes.

The replan loop is bounded: every call increments ``replan_count`` on the flow
state, and past :data:`REPLAN_MAX` the tool refuses and points at
``taskflow_fail`` instead of regenerating forever.
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import tool
from loguru import logger

from agent.tools.pub_base import SessionId

from ..config import StepStatus, TaskFlowStatus
from ..registry import store_sqlite
from ._plan_guard import (
    format_plan_violations as format_plan_violations,
    reduce_transitive_deps as reduce_transitive_deps,
    validate_plan_against_constraints as validate_plan_against_constraints,
)
from ._shared import (
    clear_pause,
    deps_satisfied,
    is_auto_dispatch_step,
    is_terminal,
    manual_dispatch_checkpoint_hint,
    new_step,
    not_found_error,
    refresh_step_chains,
    stamp_creator_flow_context,
    step_status,
    steps_summary,
    terminal_error,
    update_flow_with_conflict_retry,
)

#: How many replans one flow may spend before the tool points at taskflow_fail.
REPLAN_MAX = 3

#: Characters of a step result handed to the planner (per step).
_RESULT_CLIP = 1200

_SYSTEM_PROMPT = """You re-plan the remaining steps of a task flow after a failure.

You are given the original goal, the steps that are already DONE (with their \
results — treat those as fixed facts), and the steps that still need work \
(blocked/ready/failed), including the failure that triggered this replan.

Return ONLY a JSON array of the new steps that should replace the non-done \
part, in dependency order:

[{"step_id": "step-3", "task": "...", "depends_on": ["step-1"], \
"judge_criteria": "optional acceptance criteria", "response_schema": {optional JSON schema}, \
"expected_evidence_chain": [{"id": "verify", "type": "verification", "target": "pytest -q", "depends_on": null}], \
"allowed_paths": ["optional/project-relative-files-or-dirs"]}]

Rules:
* ``step_id`` must be unique. Reuse the id of a step you are replacing when it \
still means the same thing.
* ``depends_on`` may only reference DONE steps or steps you are defining here. \
Never reference an in-flight (dispatched) step.
* Keep the non-done list SHORT — only the steps actually needed to finish.
* Preserve the original request's generality: do not narrow a general syntax, \
type, API, or behavior to only the listed examples, and tell the worker to reuse existing repository grammar/AST/type constructs instead of inventing a narrower one.
* Preserve the original request's literal semantics and never invent ordered \
value tables, field orders, defaults, or canonical orderings it does not \
state. If the order/format is defined by repository metadata/spec/tests, tell \
the worker to derive it from that source; verification must check externally \
defined contracts against that source, not only round-trip expectations.
* When adding tests, tell the worker to use unique task/agent-specific test and \
helper names (e.g. `TestAgent_` / `agent_`) so they cannot collide with \
existing or downstream suites.
* A step may carry ``"auto": false`` to hold it for manual dispatch after \
upstream review (default ``true``); use sparingly, since each checkpoint costs \
an extra main-agent turn.
* No prose, no markdown fence: the JSON array only.
"""


def _clip(text: Any, limit: int = _RESULT_CLIP) -> str:
    value = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _transitive_dependents(steps: list[dict], changed_ids: set[str]) -> set[str]:
    """Every step that directly or transitively depends on ``changed_ids``.

    Borrowed from senpi-task's ``amendRun``: a step whose task changed
    invalidates the inputs of everything downstream of it, so those steps go
    back to ``blocked`` instead of running on stale data. One BFS per level, so
    a cycle terminates instead of looping.
    """
    invalidated: set[str] = set()
    frontier = set(changed_ids)
    while frontier:
        next_frontier: set[str] = set()
        for step in steps:
            step_id = str(step.get("step_id") or "")
            if not step_id or step_id in invalidated or step_id in frontier:
                continue
            deps = {str(dep) for dep in (step.get("depends_on") or [])}
            if deps & frontier:
                next_frontier.add(step_id)
        invalidated |= next_frontier
        frontier = next_frontier
    return invalidated


def _build_replan_prompt(flow: dict, reason: str, blocked_step_id: str | None) -> str:
    state = dict(flow.get("state") or {})
    steps = list(state.get("steps") or [])
    lines: list[str] = [f"Goal: {state.get('description') or flow.get('description') or '(none)'}"]
    if state.get("source_task"):
        from ._source_task import format_hard_constraints, split_source_task

        source_core, hard_constraints = split_source_task(str(state["source_task"]))
        lines.append(
            f"\nOriginal user request (authoritative — cover every requirement):\n{source_core}"
        )
        rendered_constraints = format_hard_constraints(hard_constraints)
        if rendered_constraints:
            lines.append(
                "\nHard constraints (authoritative — override conflicting task text):\n"
                f"{rendered_constraints}"
            )
    done = [s for s in steps if step_status(s) == StepStatus.DONE]
    others = [s for s in steps if step_status(s) != StepStatus.DONE]
    lines.append("\nDONE steps (fixed; keep their meaning):")
    if not done:
        lines.append("  (none)")
    for step in done:
        lines.append(
            f"  [{step.get('step_id')}] {step.get('task')}\n"
            f"    result: {_clip(_result_for(state, step))}"
        )
    lines.append("\nSteps still needing work:")
    for step in others:
        lines.append(
            f"  [{step.get('step_id')}] status={step_status(step)} task={step.get('task')} "
            f"depends_on={step.get('depends_on') or []}"
            + (
                f"\n    last result: {_clip(_result_for(state, step))}"
                if _result_for(state, step)
                else ""
            )
        )
    lines.append(f"\nReason for replanning: {reason or '(unspecified)'}")
    if blocked_step_id:
        lines.append(f"Triggering step: {blocked_step_id}")
    lines.append("\nReturn the replacement JSON array for the non-done steps.")
    return "\n".join(lines)


def _result_for(state: dict, step: dict) -> str:
    """The recorded result for a step's child, when one was injected."""
    key = str(step.get("child_session_key") or "")
    for record in state.get("results") or []:
        if isinstance(record, dict) and (
            record.get("child_session_key") == key or record.get("step_id") == step.get("step_id")
        ):
            return str(record.get("result") or "")
    return str(step.get("last_result") or "")


def _parse_steps(raw: str) -> list[dict]:
    """Parse the planner's JSON array (tolerating a fenced block)."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("planner returned no JSON array")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, list):
        raise ValueError("planner returned a non-list")
    steps: list[dict] = []
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        step_id = str(entry.get("step_id") or "").strip()
        task = str(entry.get("task") or "").strip()
        if not step_id or not task:
            continue
        steps.append(entry)
    if not steps:
        raise ValueError("planner returned no usable steps")
    return steps


@tool("taskflow_replan")
async def taskflow_replan(
    flow_id: str,
    reason: str = "",
    blocked_step_id: str | None = None,
    keep_done: bool = True,
    auto_dispatch: bool = True,
    session_id: SessionId = "",
) -> str:
    """Re-plan a flow's remaining steps after a step failed or its premise moved.

    Keeps every ``done`` (and, when ``keep_done`` is true, every completed) step
    exactly as it is, asks an auxiliary model for replacement steps for the rest,
    and applies them through the normal update path (DAG safety rules + the
    optimistic lock still run). Steps downstream of a step whose task changed go
    back to ``blocked`` so they cannot run on stale inputs, and the newly-ready
    steps are auto-dispatched when ``auto_dispatch`` is true (the default),
    matching the normal plan/resume wave behavior; pass ``auto_dispatch=False``
    to leave them ``ready`` for an explicit dispatch.

    Use it when the step judge BLOCKs, a step fails irrecoverably, or a result
    invalidates the assumptions of the steps that follow. Bounded per flow:
    after :data:`REPLAN_MAX` replans it refuses and points at ``taskflow_fail``.
    """
    return await _taskflow_replan_async(
        flow_id, reason, blocked_step_id, keep_done, auto_dispatch, session_id
    )


async def _taskflow_replan_async(
    flow_id: str,
    reason: str,
    blocked_step_id: str | None,
    keep_done: bool,
    auto_dispatch: bool,
    session_id: str,
) -> str:
    flow_id = (flow_id or "").strip()
    if not flow_id:
        return "Error: flow_id is required"
    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return not_found_error(flow_id)
    if is_terminal(flow["status"]):
        return terminal_error(flow_id, flow["status"])
    stamp_creator_flow_context(session_id, flow_id)

    state = dict(flow["state"] or {})
    replan_count = int(state.get("replan_count") or 0)
    if replan_count >= REPLAN_MAX:
        return (
            f"Error: flow_id '{flow_id}' already spent {replan_count} replan(s) "
            f"(max {REPLAN_MAX}); use taskflow(action='fail') or a new flow"
        )

    steps = list(state.get("steps") or [])
    if not steps:
        return f"Error: flow_id '{flow_id}' has no steps to replan"

    kept = [s for s in steps if keep_done and step_status(s) == StepStatus.DONE]
    # The step set a dispatched child is still working on must survive: replacing
    # it would orphan the running child (a safety rule the update path enforces).
    in_flight = [s for s in steps if step_status(s) == StepStatus.DISPATCHED]
    kept_ids = {str(s.get("step_id")) for s in [*kept, *in_flight]}

    from ._source_task import split_source_task

    _, hard_constraints = split_source_task(str(state.get("source_task") or ""))
    prompt = _build_replan_prompt(flow, reason, blocked_step_id)
    # lazy re-export resolved through models/__init__.__getattr__
    from models import build_taskflow_llm  # pyright: ignore[reportAttributeAccessIssue]

    new_steps: list[dict] = []
    try:
        llm = build_taskflow_llm(temperature=0)
        for attempt in range(2):
            response = await llm.ainvoke(
                [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ]
            )
            raw = response.content if hasattr(response, "content") else str(response)
            try:
                planned = _parse_steps(str(raw))
            except ValueError as exc:
                if attempt == 0:
                    logger.info(
                        "taskflow_replan: planner output was not parseable for {}: {}; retrying once",
                        flow_id,
                        exc,
                    )
                    prompt = (
                        f"{prompt}\n\nYour previous response was not a valid JSON array "
                        f"({exc}). Return ONLY the corrected JSON array of steps, with no "
                        "prose or markdown fence."
                    )
                    continue
                raise
            planned_ids = {str(entry.get("step_id")).strip() for entry in planned}
            candidate: list[dict] = []
            for entry in planned:
                step_id = str(entry.get("step_id")).strip()
                if step_id in kept_ids:
                    continue
                deps = [str(dep) for dep in (entry.get("depends_on") or []) if str(dep).strip()]
                unknown = [dep for dep in deps if dep not in kept_ids and dep not in planned_ids]
                if unknown:
                    return (
                        f"Error: replanned step '{step_id}' depends on unknown step(s): {unknown}"
                    )
                raw_chain = entry.get("expected_evidence_chain")
                chain = (
                    [node for node in raw_chain if isinstance(node, dict)]
                    if isinstance(raw_chain, list)
                    else None
                )
                raw_allowed = entry.get("allowed_paths")
                allowed_paths = (
                    [path.strip() for path in raw_allowed if isinstance(path, str) and path.strip()]
                    if isinstance(raw_allowed, list)
                    else None
                )
                candidate.append(
                    new_step(
                        step_id,
                        str(entry.get("task")).strip(),
                        depends_on=deps,
                        status=StepStatus.BLOCKED if deps else StepStatus.READY,
                        response_schema=entry.get("response_schema"),
                        judge_criteria=entry.get("judge_criteria"),
                        expected_evidence_chain=chain or None,
                        allowed_paths=allowed_paths or None,
                        auto=(entry.get("auto") if isinstance(entry.get("auto"), bool) else None),
                    )
                )
            if not candidate:
                return f"Error: replan produced no new steps for flow_id '{flow_id}'"
            reduce_transitive_deps(
                [*kept, *in_flight, *candidate],
                target_ids={str(step.get("step_id")) for step in candidate},
            )
            violations = validate_plan_against_constraints(candidate, hard_constraints)
            if not violations:
                new_steps = candidate
                break
            if attempt == 0:
                logger.info(
                    "taskflow_replan: planned steps violated constraints for {}: {}; retrying once",
                    flow_id,
                    "; ".join(violations),
                )
                prompt = f"{prompt}\n\n" + format_plan_violations(
                    violations,
                    header="Your previous plan was rejected for these reason(s):",
                )
                continue
            return "Error: planner output violates task constraints: " + "; ".join(violations)
    except Exception as exc:  # noqa: BLE001 - the tool boundary reports it as text
        logger.warning("taskflow_replan: planner failed for flow {}: {}", flow_id, exc)
        return f"Error: replan planning failed ({type(exc).__name__}: {exc})"

    rejected = [s for s in steps if step_status(s) not in (StepStatus.DONE, StepStatus.DISPATCHED)]
    changed_ids = {
        str(s.get("step_id"))
        for s in rejected
        if str(s.get("step_id")) in {str(n.get("step_id")) for n in new_steps}
    }
    invalidated = _transitive_dependents([*new_steps, *kept, *in_flight], changed_ids)
    merged = [*kept, *in_flight, *new_steps]
    # A replacement step whose dependencies are all done must become READY here;
    # replan builds steps before the merged list exists, so this dependency pass
    # is what lets the first replacement (and a no-dependency plan) actually run.
    for step in new_steps:
        step_id = str(step.get("step_id"))
        if step_id in invalidated:
            step["status"] = str(StepStatus.BLOCKED)
            step["block_reason"] = "replan: an upstream step's task changed"
        elif deps_satisfied(step, merged):
            step["status"] = str(StepStatus.READY)
            step.pop("block_reason", None)
    refresh_step_chains(merged)

    def build_state(fresh_flow: dict, _attempt: int) -> dict:
        fresh_state = dict(fresh_flow["state"] or {})
        fresh_state["steps"] = merged
        fresh_state["replan_count"] = replan_count + 1
        fresh_state["replan_reason"] = reason or ""
        clear_pause(fresh_state)  # an explicit replan resolves a paused flow
        return fresh_state

    updated, error = await update_flow_with_conflict_retry(
        flow_id,
        flow["expected_revision"],
        flow,
        build_state,
        # No spawn happens here: every child key belongs to a step the replan
        # KEPT (in-flight) rather than created, so the retry never has to
        # protect a fresh spawn.
        child_keys=[],
        session_id=session_id,
        update_kwargs={"status": TaskFlowStatus.RUNNING.value},
    )
    if updated is None:
        assert error is not None
        return error

    auto_dispatched: list[str] = []
    auto_dispatch_failed: list[str] = []
    if auto_dispatch:
        from .taskflow_resume import _auto_dispatch_ready

        new_ids = {str(s.get("step_id")) for s in new_steps}
        ready_ids = [
            str(step.get("step_id"))
            for step in list((updated.get("state") or {}).get("steps") or [])
            if str(step.get("step_id")) in new_ids
            and step_status(step) == StepStatus.READY
            and is_auto_dispatch_step(step)
        ]
        if ready_ids:
            auto_dispatched, auto_dispatch_failed = await _auto_dispatch_ready(
                flow_id, ready_ids, session_id
            )
            updated = await store_sqlite.get_flow(flow_id, session_id) or updated
    counts = steps_summary(list((updated.get("state") or {}).get("steps") or []))
    counts_text = ",".join(f"{status}={counts[status]}" for status in (s.value for s in StepStatus))
    replaced = [str(s.get("step_id")) for s in new_steps]
    logger.info(
        "taskflow_replan: flow={} replaced {} step(s) with {} (replan {}/{})",
        flow_id,
        [str(s.get("step_id")) for s in rejected],
        replaced,
        replan_count + 1,
        REPLAN_MAX,
    )
    checkpoint_hint = manual_dispatch_checkpoint_hint(
        list((updated.get("state") or {}).get("steps") or [])
    )
    return (
        f"TaskFlow replanned: flow_id={flow_id}, revision={updated['expected_revision']}, "
        f"replan={replan_count + 1}/{REPLAN_MAX}, new_steps=[{','.join(replaced)}], "
        f"kept=[{','.join(sorted(kept_ids))}], invalidated=[{','.join(sorted(invalidated))}], "
        f"step_statuses={counts_text}"
        + (f"\n  auto_dispatched=[{','.join(auto_dispatched)}]" if auto_dispatched else "")
        + (
            f"\n  auto_dispatch_failed={'; '.join(auto_dispatch_failed)}"
            if auto_dispatch_failed
            else ""
        )
        + (f"\n  {checkpoint_hint}" if checkpoint_hint else "")
    )


__all__ = ["REPLAN_MAX", "taskflow_replan", "_transitive_dependents"]
