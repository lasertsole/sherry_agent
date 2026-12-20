"""taskflow_complete_step: the main session completes a READY step itself.

Why this exists: a dispatched child is the normal executor, but on hosts with
no usable OS sandbox backend every child command is refused while the main
agent can run it (measured 2026-12-06: the agent had to write the code and run
the tests itself, then could not mark the TaskFlow step done — ``resume``
requires a dispatched child and ``update_steps`` refuses a non-structural
status — so the flow deadlocked until a read-only child was invented just to
carry the result).

This action is the explicit main-executor path. The gates it keeps:

* the flow must be non-terminal and the step must exist and be ``ready``
  (its dependencies are satisfied);
* a step carrying ``response_schema`` is validated against that schema BEFORE
  any state changes — a bad payload is refused and nothing is recorded;
* the flow-level finish gates (DAG completeness, evidence, goal judge) still
  apply unchanged.

No separate step-level judge remains here: a CompletionJudge FAILED verdict
would re-dispatch to a child, which is exactly the path this action exists to
avoid. The completion is recorded with ``executor="main"`` so reports and audits
can tell an attested-by-main step from a child-verified one.
"""

import json
import time
from typing import Any

from langchain_core.tools import tool
from loguru import logger

from agent.tools.pub_base import SessionId
from agent.tools.subagent.structured_output import (
    parse_structured_output,
    validate_structured_output,
)
from ..config import StepOutcome, StepStatus, TaskFlowStatus
from ..registry import store_sqlite
from ..step_state import set_step_status
from ._shared import (
    is_terminal,
    not_found_error,
    result_hash,
    steps_summary,
    terminal_error,
    unlock_dependents,
    update_flow_with_conflict_retry,
)

#: Recorded on the step and the result row: the main session did the work.
_MAIN_EXECUTOR = "main"

#: Declared outcomes this action accepts (``approved`` is resume-only).
_OUTCOME_TO_STATUS = {
    StepOutcome.SUCCESS.value: StepStatus.DONE,
    StepOutcome.PARTIAL.value: StepStatus.DONE,
    StepOutcome.FAILURE.value: StepStatus.FAILED,
    StepOutcome.SKIPPED.value: StepStatus.SKIPPED,
    StepOutcome.BLOCKED.value: StepStatus.BLOCKED,
}


@tool
async def taskflow_complete_step(
    flow_id: str,
    step_id: str,
    result: str,
    step_outcome: str = "success",
    structured_result: dict | None = None,
    expected_revision: int | None = None,
    session_id: SessionId = "",
) -> str:
    """Complete a READY step from the MAIN session (no child dispatch).

    Use this after doing the work yourself (for example when subagents cannot
    execute commands in this environment): pass the result/evidence text and
    the step is marked done, its dependents are unlocked, and the flow's finish
    gates still decide whether the whole flow may close. A step with a
    ``response_schema`` requires a JSON ``result`` (or ``structured_result``)
    that satisfies it. ``step_outcome`` may be success / partial / failure /
    skipped / blocked; failure/skipped/blocked never unlock dependents.

    Args:
        flow_id: Target flow id.
        step_id: The step to complete; it must currently be ``ready``.
        result: What the main session did and observed (the step's result text).
        step_outcome: How the run ended; default success.
        structured_result: Pre-parsed JSON to validate instead of parsing result.
        expected_revision: Optimistic-lock revision from taskflow_inspect.
        session_id: Injected by the runtime.
    """
    flow_id = (flow_id or "").strip()
    step_id = (step_id or "").strip()
    result = result or ""
    declared = (step_outcome or StepOutcome.SUCCESS.value).strip().lower()
    if not flow_id:
        return "Error: flow_id is required"
    if not step_id:
        return "Error: step_id is required"
    if not result.strip():
        return "Error: result is required (state what the main session did and observed)"
    if declared not in _OUTCOME_TO_STATUS:
        allowed = ", ".join(sorted(_OUTCOME_TO_STATUS))
        return f"Error: step_outcome must be one of: {allowed}"

    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return not_found_error(flow_id)
    if is_terminal(flow["status"]):
        return terminal_error(flow_id, flow["status"])
    revision = (
        int(expected_revision) if expected_revision is not None else flow["expected_revision"]
    )

    state = dict(flow["state"])
    steps = list(state.get("steps") or [])
    step = next((item for item in steps if str(item.get("step_id") or "") == step_id), None)
    if step is None:
        return f"Error: step_id '{step_id}' does not exist in flow '{flow_id}'"

    current = StepStatus(str(step.get("status") or ""))
    if current is StepStatus.DONE:
        return (
            f"TaskFlow complete_step skipped (already done): "
            f"flow_id={flow_id}, step_id={step_id}, executor={step.get('executor') or 'unknown'}"
        )
    if current is StepStatus.DISPATCHED:
        return (
            f"Error: step '{step_id}' is dispatched to a child; complete it through "
            "taskflow(action='resume') with that child_session_key"
        )
    if current is not StepStatus.READY:
        return (
            f"Error: step '{step_id}' is {current.value}; only a ready step (dependencies "
            "satisfied) can be completed by the main session. Dispatch it, finish its "
            "dependencies first, or record the outcome explicitly."
        )

    # ── Tier 1: the step's structured contract, decided before any write ──
    schema = step.get("response_schema")
    parsed_result: Any = structured_result
    schema_validated: bool | None = None
    if isinstance(schema, dict):
        if parsed_result is None:
            parsed_result, schema_error = parse_structured_output(result, schema)
            if parsed_result is None:
                if schema_error and str(schema_error).startswith("Output is not valid JSON"):
                    return (
                        "Error: result is not JSON but the step declares response_schema "
                        f"({schema_error}); pass structured_result or a JSON result"
                    )
                return f"Error: result does not satisfy the step's response_schema: {schema_error}"
            schema_ok, schema_error = True, None
        else:
            schema_ok, schema_error = validate_structured_output(
                json.dumps(parsed_result, ensure_ascii=False, default=str), schema
            )
        schema_validated = bool(schema_ok)
        if not schema_ok:
            return f"Error: result does not satisfy the step's response_schema: {schema_error}"

    target = _OUTCOME_TO_STATUS[declared]
    now = time.time()
    reason_text = (result or "").strip()[:200]
    decided_fields: dict[str, Any] = {
        "completed_by": _MAIN_EXECUTOR,
        "completed_at": now,
        "executor": _MAIN_EXECUTOR,
    }
    if target is StepStatus.FAILED:
        decided_fields["fail_reason"] = f"step_outcome=failure (main): {reason_text}"
    elif target is StepStatus.SKIPPED:
        decided_fields["skip_reason"] = f"step_outcome=skipped (main): {reason_text}"
    elif target is StepStatus.BLOCKED:
        decided_fields["block_reason"] = f"step_outcome=blocked (main): {reason_text}"
    set_step_status(step, target, **decided_fields)

    hash_value = result_hash(_MAIN_EXECUTOR + f":{step_id}", result, declared)
    result_record: dict[str, Any] = {
        "child_session_key": "",
        "executor": _MAIN_EXECUTOR,
        "step_id": step_id,
        "result": result,
        "result_hash": hash_value,
        "injected_at": now,
        "step_outcome": declared,
    }
    if isinstance(schema, dict) and parsed_result is not None:
        result_record["structured_result"] = parsed_result
        result_record["schema_validated"] = schema_validated

    decided = dict(decided_fields)
    decided["status"] = target.value
    unlocked_from_persisted: dict[str, list[str]] = {}

    def build_state(fresh_flow: dict, _attempt: int) -> dict:
        fresh_state = dict(fresh_flow["state"])
        fresh_steps = list(fresh_state.get("steps") or [])
        target_step = next(
            (item for item in fresh_steps if str(item.get("step_id") or "") == step_id), None
        )
        if target_step is not None:
            # The verdict was decided against the first read; a concurrent
            # writer must not be able to clobber it back to ready.
            target_step.update(decided)
        fresh_results = list(fresh_state.get("results") or [])
        if not any(
            isinstance(row, dict) and row.get("result_hash") == hash_value for row in fresh_results
        ):
            fresh_results.append(result_record)
        unlocked_from_persisted["ids"] = unlock_dependents(fresh_steps)
        fresh_state["steps"] = fresh_steps
        fresh_state["results"] = fresh_results
        # A completion is progress: give the finish loop fresh budgets.
        fresh_state["finish_nudge_count"] = 0
        fresh_state["consecutive_failures"] = 0
        if target is StepStatus.DONE:
            fresh_state["protocol_violation_streak"] = 0
        return fresh_state

    new_status = (
        TaskFlowStatus.RUNNING.value if flow["status"] == TaskFlowStatus.WAITING.value else None
    )
    updated, error = await update_flow_with_conflict_retry(
        flow_id,
        revision,
        flow,
        build_state,
        child_keys=[],
        session_id=session_id,
        update_kwargs={"wait": None, "status": new_status},
    )
    if updated is None:
        return error or f"Error: could not persist the completion of step '{step_id}'"

    unlocked = unlocked_from_persisted.get("ids", [])
    updated_steps = list((updated.get("state") or {}).get("steps") or [])
    counts = steps_summary(updated_steps)
    lines = [
        (
            f"TaskFlow step completed by main: flow_id={flow_id}, step_id={step_id}, "
            f"status={target.value}, outcome={declared}"
            + (
                f", schema_validated={schema_validated}"
                if isinstance(schema, dict) and schema_validated is not None
                else ""
            )
        ),
        "  steps: " + ", ".join(f"{name}={count}" for name, count in counts.items() if count),
        "  unlocked: " + (", ".join(unlocked) if unlocked else "(none)"),
    ]
    logger.info(
        "TaskFlow '{}': step '{}' completed by main (status={}, outcome={})",
        flow_id,
        step_id,
        target.value,
        declared,
    )
    return "\n".join(lines)
