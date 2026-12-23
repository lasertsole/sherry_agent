"""taskflow_resume: inject a child session result into the flow state (openclaw resume).

Idempotency: the (flow_id, step_id, child_session_key, result) tuple is fingerprinted; resuming
with the SAME pair again is a no-op that neither re-injects nor bumps the
revision, so announce-pipeline redeliveries cannot corrupt the state.

Failure-aware retry: when the step carries a retry_policy and the
result text classifies as a failure allowed by ``retry_on``, the step is
re-dispatched instead of marked done - the failure result is still recorded.
"""

import asyncio
import json
import time
from typing import Any

from langchain_core.tools import tool
from loguru import logger

from config.features import COMPLETION_JUDGE, TASKFLOW_INFRA
from agent.tools.subagent.registry.queries import get_run_for_step
from agent.tools.subagent.spawn.completion_judge import CompletionVerdict
from agent.tools.subagent.structured_output import (
    parse_structured_output,
    validate_structured_output,
)
from ..config import StepOutcome, StepStatus, TaskFlowStatus
from ..registry import store_sqlite
from ..self_eval import judge_step_self_eval
from ..step_state import set_step_status
from ._retry import (
    apply_redispatch,
    normalize_policy,
    requester_key_for_retry,
    should_retry_failure,
    spawn_replacement,
    spawn_step_replacement,
    step_retry_count,
    step_spawn_kwargs,
    wait_before_retry,
    with_judge_feedback,
)
from agent.tools.pub_base import SessionId
from ._shared import (
    apply_chain_updates,
    apply_dispatched_steps,
    apply_spawn_failures,
    build_task_with_bindings,
    build_task_with_dep_results,
    deps_satisfied,
    is_auto_dispatch_step,
    is_structurally_deadlocked,
    is_terminal,
    manual_dispatch_checkpoint_hint,
    PAUSE_STRUCTURAL_DEADLOCK,
    not_found_error,
    requester_session_key,
    result_hash,
    spawn_failure_record,
    step_status,
    steps_summary,
    terminal_error,
    unlock_dependents,
    update_flow_with_conflict_retry,
)


_STATUS_ORDER = tuple(status.value for status in StepStatus)

_SELF_EVAL_DEFAULT_MIN_SCORE = 7
_SELF_EVAL_DEFAULT_MAX_RETRIES = 5


def _self_eval_min_score(step: dict) -> int:
    """Read a step's passing score, clamped to 1..10 (default 7)."""
    raw = step.get("self_eval_min_score")
    if raw is None:
        return _SELF_EVAL_DEFAULT_MIN_SCORE
    try:
        return min(10, max(1, int(raw)))
    except (TypeError, ValueError):
        return _SELF_EVAL_DEFAULT_MIN_SCORE


def _self_eval_max_retries(step: dict) -> int:
    """Read a step's score-retry cap, clamped to 0..20 (default 5)."""
    raw = step.get("self_eval_max_retries")
    if raw is None:
        return _SELF_EVAL_DEFAULT_MAX_RETRIES
    try:
        return min(20, max(0, int(raw)))
    except (TypeError, ValueError):
        return _SELF_EVAL_DEFAULT_MAX_RETRIES


async def _verification_for_step(step: dict) -> dict | None:
    """Recompute handoff fact checks for the opt-in self-eval path (fail-open)."""
    if not COMPLETION_JUDGE["fact_check"]:
        return None
    child_key = str(step.get("child_session_key") or "")
    if not child_key:
        return None
    try:
        from runtime.session.project_dir import resolve_project_dir

        from ..evidence_collector import verify_step_evidence

        run = get_run_for_step(
            step_id=str(step.get("step_id") or "") or None,
            child_session_key=child_key,
        )
        handoff = run.completion.handoff if run is not None else None
        root = resolve_project_dir(child_key, getattr(run, "spawned_cwd", None) if run else None)
        if run is not None and getattr(run, "chain_id", None):
            return await verify_step_evidence(
                handoff,
                step.get("expected_evidence_chain"),
                step.get("allowed_paths"),
                child_key,
                root,
                turn_id=run.run_id,
            )
        return await verify_step_evidence(
            handoff,
            step.get("expected_evidence_chain"),
            step.get("allowed_paths"),
            child_key,
            root,
        )
    except Exception:
        logger.debug("TaskFlow self-eval verification unavailable", exc_info=True)
        return None


async def _approve_and_redispatch(
    *,
    flow_id: str,
    flow: dict,
    revision: int,
    session_id: str,
    step_id: str,
    child_session_key: str,
    approval: dict,
) -> str:
    """Re-dispatch one step with a human-approved high-risk keyword.

    The approved child is a NEW spawn: the old one already finished with a
    ``[NEEDS_APPROVAL]`` result, so there is no result to inject. The approval
    rides on the step's ``approval_context`` (and therefore on every replacement
    this step spawns, including schema retries); the new child's ToolGuardrails
    reads it from its own register.
    """
    state = dict(flow["state"])
    steps = list(state.get("steps") or [])
    results = list(state.get("results") or [])
    target = None
    if step_id:
        target = next(
            (candidate for candidate in steps if str(candidate.get("step_id")) == step_id), None
        )
    if target is None and child_session_key:
        target = next(
            (
                candidate
                for candidate in steps
                if str(candidate.get("child_session_key") or "") == child_session_key
            ),
            None,
        )
    if target is None:
        return f"Error: no step matches step_id={step_id!r} child_session_key={child_session_key!r}"
    target_id = str(target.get("step_id") or "")
    if step_status(target) == StepStatus.DONE:
        return f"Error: step {target_id} is already done; nothing to approve"
    if not deps_satisfied(target, steps):
        return f"Error: step {target_id}'s dependencies are not satisfied yet"

    task_text = build_task_with_bindings(
        build_task_with_dep_results(target, steps, results), target, steps, results
    )
    spawn_kwargs = step_spawn_kwargs({**target, "approval_context": approval}, flow_id=flow_id)
    retry_count = step_retry_count(target) + 1
    try:
        new_child_key = await spawn_replacement(
            task_text, requester_session_key(session_id), **spawn_kwargs
        )
    except Exception as exc:  # noqa: BLE001 - returned as text by the tool boundary
        return f"Error: approval re-dispatch failed: {type(exc).__name__}: {exc}"

    def build_state(fresh_flow: dict, _attempt: int) -> dict:
        fresh_state = dict(fresh_flow["state"])
        fresh_steps = list(fresh_state.get("steps") or [])
        fresh_target = next(
            (candidate for candidate in fresh_steps if str(candidate.get("step_id")) == target_id),
            None,
        )
        if fresh_target is not None:
            fresh_target["approval_context"] = approval
            apply_redispatch(fresh_target, new_child_key, retry_count)
        fresh_state["steps"] = fresh_steps
        return fresh_state

    updated, error = await update_flow_with_conflict_retry(
        flow_id,
        revision,
        flow,
        build_state,
        child_keys=[new_child_key],
        session_id=session_id,
        update_kwargs={"wait": None, "status": TaskFlowStatus.RUNNING},
    )
    if updated is None:
        return error or "Error: approval re-dispatch state write failed"
    return (
        f"TaskFlow step approved and re-dispatched: flow_id={flow_id}, step_id={target_id}, "
        f"child_session_key={new_child_key}, keyword={approval['keyword']}, "
        f"retry_count={retry_count}"
    )


@tool("taskflow_resume")
async def taskflow_resume(
    flow_id: str,
    child_session_key: str = "",
    result: str = "",
    expected_revision: int | None = None,
    token_usage: dict | None = None,
    validation_criteria: str | None = None,
    structured_result: dict | None = None,
    step_outcome: str | None = None,
    auto_dispatch: bool = True,
    step_id: str | None = "",
    approval_context: dict | None = None,
    force_result: bool = False,
    session_id: SessionId = "",
) -> str:
    """Inject a completed child session result into the flow state (idempotent).

    Appends {child_session_key, result, step_id, result_hash} to the flow's results and returns the
    flow to running when it was waiting. Resuming with the SAME
    child_session_key and result again is a no-op (already resumed), so
    duplicate deliveries never inject twice. Pass expected_revision to fail
    fast on concurrent writers. Pass
    token_usage={"input_tokens": N, "output_tokens": M, "model_name": "..."} to
    accumulate the child's token spend and estimated cost onto the flow.

    When the step carries validation_criteria (set by taskflow_run_task or
    passed here), the step result is judged by an auxiliary-LLM step judge:
    PASS marks the step done, RETRY re-dispatches it (reusing the step's own
    retry budget) and records the judge's guidance on ``judge_feedback``, and
    BLOCK marks the step blocked. The judge is fail-open: when it is disabled
    or unavailable the step is marked done as before.

    ``auto_dispatch`` (default True) starts every ready step after the result
    lands — the downstream steps this resume unlocked AND sibling branches that
    were already ready but never dispatched. It is the flow's wave boundary, so
    a single completion cannot leave a forgotten parallel branch parked. Pass
    False to only record the result and report the unlocked ids.

    When the result text classifies as a failure and the step's retry_policy
    allows it (``retry_on`` filter, budget left), a replacement child is
    spawned and the step stays dispatched on the new child; otherwise the step
    is marked done. ``session_id`` is injected by the runtime and used as the
    fallback requester for a replacement child.

    Two-tier quality gate (both tiers are opt-in per step, and they chain):

    * **Tier 1 — structure (free).** When the step declares ``response_schema``,
      the result is parsed (``structured_result`` when the caller passes it,
      else the result text) and validated against that schema. A result that
      fails structure is recorded (``schema_validated=false``) and treated as a
      failure: it retries under the step's policy (``schema_error`` is the retry
      type) and never spends a judge call. A pass stores
      ``structured_result`` + ``schema_validated=true`` and continues to Tier 2
      — structure alone never proves the content is right.
    * **Tier 2 — semantics (LLM).** When the step declares ``judge_criteria``
      (or the legacy ``validation_criteria``), the step judge evaluates the
      result — the validated ``structured_result`` when there is one, else the
      result text.

    ``step_outcome`` lets the caller state how the run ended
    (``success``/``failure``/``partial``/``skipped``/``blocked``), which
    outranks the gates: ``failure`` marks the step ``failed`` and skips the
    judge, ``blocked`` leaves it ``blocked`` with the partial result readable
    (its dependents stay blocked), ``skipped`` marks it ``skipped`` (its
    dependents cascade ``skipped``), and ``success``/``partial`` are recorded
    on the result while the gates still run. A ``failed`` step never unlocks
    its dependents.

    Omitting ``result`` injects the child's stored ``completion.result_text``
    (the parent only sees a ~4k delivery carrier, so retyping a long report
    loses it). A materially shorter caller-supplied result is refused while the
    child is recorded as successful/partial; declaring ``failure``/``blocked``
    carries the caller's own note instead. A child that is not TERMINAL cannot
    be resumed at all: wait for it, do not speak for it. ``force_result`` is an
    INTERNAL escape (never exposed in the tool schema) for tests/maintenance.
    """
    flow_id = (flow_id or "").strip()
    child_session_key = (child_session_key or "").strip()
    step_id = (step_id or "").strip()
    result = result or ""
    declared_outcome = (step_outcome or "").strip().lower() or None
    approval: dict | None = None
    if isinstance(approval_context, dict):
        keyword = str(approval_context.get("keyword") or "").strip()
        if not keyword:
            return "Error: approval_context requires a non-empty keyword"
        approval = {
            "keyword": keyword,
            "tool": str(approval_context.get("tool") or "").strip(),
            "args_hash": str(approval_context.get("args_hash") or "").strip(),
        }
    if declared_outcome == "approved":
        if approval is None:
            return "Error: step_outcome='approved' requires approval_context {keyword, tool}"
    elif declared_outcome is not None and declared_outcome not in {
        member.value for member in StepOutcome
    }:
        allowed = ", ".join(member.value for member in StepOutcome)
        return f"Error: step_outcome must be one of: {allowed}, approved"
    if approval is not None and declared_outcome != "approved":
        return "Error: approval_context requires step_outcome='approved'"
    if not flow_id:
        return "Error: flow_id is required"
    if approval is None and not child_session_key and not result:
        return "Error: taskflow(action='resume') requires child_session_key or result"

    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return not_found_error(flow_id)
    if is_terminal(flow["status"]):
        return terminal_error(flow_id, flow["status"])

    revision = (
        int(expected_revision) if expected_revision is not None else flow["expected_revision"]
    )

    # Approval resume: the human approved a high-risk keyword that a step's
    # child bubbled up. Re-dispatch the step with the approval attached — this
    # is NOT a result injection, so it returns before the result bookkeeping.
    if approval is not None:
        return await _approve_and_redispatch(
            flow_id=flow_id,
            flow=flow,
            revision=revision,
            session_id=session_id,
            step_id=step_id,
            child_session_key=child_session_key,
            approval=approval,
        )

    explicit_step_id = bool(step_id)
    state_for_steps = dict(flow["state"] or {})
    state_steps = list(state_for_steps.get("steps") or [])

    # ── Result source (2026-11-24) ─────────────────────────────────────────
    # Omitting `result` means "use the child's own result". The parent only
    # ever sees the DELIVERY CARRIER (capped at ~4k chars), so requiring it to
    # retype a long report invites a short summary in place of the real thing;
    # a DeepSWE run lost a 24k research report exactly that way and the judge
    # then (correctly) rejected the 452-char summary. The stored completion is
    # the source of truth; `force_result` is the explicit opt-out.
    child_run = None
    if child_session_key:
        try:
            child_run = get_run_for_step(
                flow_id=flow_id,
                step_id=step_id or None,
                child_session_key=child_session_key,
            )
        except Exception:  # noqa: BLE001 - registry unavailable: keep the old path
            child_run = None
    # A schema-bound step is a STRUCTURED-CONTRACT step: the caller passes the
    # validated JSON (often a short one), and Tier 1 parses `result` against the
    # schema. Defaulting that to the child's prose answer would break the
    # contract, so the stored-text default and the summary guard apply to
    # PROSE steps only; schema steps keep the pre-change behaviour exactly.
    if step_id:
        schema_step = next(
            (
                step
                for step in state_steps
                if isinstance(step, dict) and str(step.get("step_id") or "") == step_id
            ),
            None,
        )
    else:
        schema_step = next(
            (
                step
                for step in state_steps
                if isinstance(step, dict) and step.get("child_session_key") == child_session_key
            ),
            None,
        )
    schema_bound = isinstance((schema_step or {}).get("response_schema"), dict)
    stored_result = ""
    child_outcome = ""
    child_status = None
    if child_run is not None:
        stored_result = str(getattr(child_run.completion, "result_text", "") or "")
        outcome = getattr(child_run.execution, "outcome", None)
        child_outcome = str(getattr(outcome, "status", "") or "")
        child_status = child_run.execution.status
    if child_run is not None and not force_result:
        from agent.tools.subagent.types.registry import ExecutionStatus

        if child_status != ExecutionStatus.TERMINAL:
            started = getattr(child_run.execution, "started_at", None)
            elapsed = f"{max(0.0, time.monotonic() - started):.0f}s" if started else "unknown"
            return (
                f"Error: child {child_session_key} is still {child_status} (elapsed {elapsed}); "
                "its result is not final. Call taskflow(action='wait_all') to wait for the "
                "whole flow to stop (or resume after it settles), or pass force_result=true "
                "to override deliberately."
            )
    supplied_result = bool(result.strip())
    if (
        child_run is not None
        and stored_result.strip()
        and structured_result is None
        and not force_result
        and not schema_bound
    ):
        if not supplied_result:
            result = stored_result
        elif (
            declared_outcome in (None, "success", "partial")
            and len(stored_result) >= 2 * len(result)
            and len(stored_result) >= 2000
        ):
            return (
                f"Error: the supplied result is {len(result)} chars but the child already stored "
                f"{len(stored_result)} chars (completion.result_text). Omit `result` to inject the "
                "child's own result, or pass force_result=true to submit a deliberate summary."
            )
    result_source = ""
    if structured_result is None:
        if child_run is not None and stored_result.strip() and not supplied_result:
            result_source = "child_completion"
        elif supplied_result:
            result_source = "caller"
    source_text = ""
    if result_source:
        source_text = f"\n  result_source={result_source} ({len(result)} chars)"
        if child_outcome:
            source_text += f", child_outcome={child_outcome}"

    result_hash_value = result_hash(
        child_session_key,
        result,
        declared_outcome or "",
        flow_id=flow_id,
        step_id=step_id or "",
    )
    state = dict(flow["state"])
    results = list(state.get("results") or [])
    if any(isinstance(r, dict) and r.get("result_hash") == result_hash_value for r in results):
        return (
            f"TaskFlow resume skipped (already resumed): flow_id={flow_id}, "
            f"result_hash={result_hash_value}, results={len(results)}"
        )

    # DAG bookkeeping: a retried failure keeps the step dispatched on its
    # replacement child; any other result marks the step done and may unlock
    # blocked dependents. The auto-dispatch wave (below) then starts the
    # unlocked downstream AND any sibling that was already ready.
    steps = list(state.get("steps") or [])
    if step_id:
        # An explicit step_id used to be IGNORED (the lookup only matched the
        # child key), so resuming an undispatched step recorded an orphan
        # result with step_id=None while the step stayed ready — a silent
        # no-op. Resolve by id and refuse the meaningless cases.
        by_id = next((s for s in steps if str(s.get("step_id") or "") == step_id), None)
        if by_id is None:
            return f"Error: step_id '{step_id}' does not exist in flow '{flow_id}'"
        bound_child = str(by_id.get("child_session_key") or "")
        if child_session_key and bound_child != child_session_key:
            return (
                f"Error: step '{step_id}' is dispatched to child "
                f"'{bound_child or '<none>'}', not '{child_session_key}'"
            )
        if explicit_step_id and StepStatus(str(by_id.get("status") or "")) in (
            StepStatus.READY,
            StepStatus.BLOCKED,
        ):
            return (
                f"Error: step '{step_id}' has not been dispatched "
                f"(status={by_id.get('status')}); dispatch it first, then resume with the "
                "child_session_key it returns"
            )
        step = by_id
    else:
        matching = [s for s in steps if s.get("child_session_key") == child_session_key]
        step = matching[-1] if matching else None
    resolved_step_id = step.get("step_id") if step is not None else None
    step_id = str(resolved_step_id) if resolved_step_id is not None else None
    pre_status = str(step.get("status") or "") if step is not None else ""
    if step is not None and (
        pre_status == StepStatus.CANCELLED.value
        or (
            pre_status == StepStatus.DONE.value
            and not supplied_result
            and structured_result is None
        )
    ):
        # Closed/terminal step: a late empty delivery must not append another
        # result record or re-run a judge over already-closed work. An
        # explicit, different caller-supplied result keeps the legacy behavior.
        return (
            f"TaskFlow resume skipped (step already {pre_status}): flow_id={flow_id}, "
            f"step_id={step_id}, result_hash={result_hash_value}"
        )
    if (
        step is not None
        and pre_status == StepStatus.FAILED.value
        and declared_outcome == StepOutcome.FAILURE.value
        and not supplied_result
        and not force_result
    ):
        return (
            f"TaskFlow resume skipped (step already failed): flow_id={flow_id}, "
            f"step_id={step_id}, result_hash={result_hash_value}"
        )

    result_record = {
        "child_session_key": child_session_key,
        "result": result,
        "result_hash": result_hash_value,
        "injected_at": time.time(),
    }
    results.append(result_record)
    state["results"] = results

    # ── Tier 1: structural gate (expectation -> actual pairing) ──────────────
    # Nothing here calls a model: a schema-less step skips it entirely, keeping
    # pre-closure flows byte-identical.
    schema = step.get("response_schema") if step is not None else None
    parsed_result: Any = structured_result
    schema_validated: bool | None = None
    schema_error: str | None = None
    # An explicitly failed/blocked/skipped child did not promise a structured
    # result; never turn its empty/prose output into a schema contradiction.
    # Only success/partial (and undeclared) outcomes go through Tier 1.
    if schema is not None and declared_outcome in (None, "success", "partial"):
        if parsed_result is None:
            parsed_result, schema_error = parse_structured_output(result, schema)
            if schema_error and schema_error.startswith("Output is not valid JSON:"):
                # Preserve the pre-parser feedback wording ("result is not JSON")
                # that retry prompts and older callers look for.
                schema_error = "result is not JSON:" + schema_error.split(":", 1)[1]
        else:
            schema_ok, schema_error = validate_structured_output(
                json.dumps(parsed_result, ensure_ascii=False, default=str), schema
            )
            if not schema_ok:
                parsed_result = None
        if parsed_result is not None and schema_error is None:
            schema_validated = True
            result_record["structured_result"] = parsed_result
        else:
            schema_validated = False
            schema_error = schema_error or "no structured result to validate"
    result_record["step_id"] = step_id
    result_record["schema_validated"] = schema_validated
    if declared_outcome is not None:
        result_record["step_outcome"] = declared_outcome

    retry_text = ""
    redispatched_key: str | None = None
    retry_count_after: int | None = None
    retry_chain_updates: dict[str, str] = {}
    retry_retired_keys: list[str] = []
    if step is not None:
        policy = normalize_policy(step)
        if policy is not None and should_retry_failure(
            step, result, schema_validated=schema_validated
        ):
            requester_key = requester_key_for_retry(state, session_id)
            await wait_before_retry(policy)
            # Tier 1 short-circuits BEFORE the judge, so ``judge_feedback`` is
            # empty on a schema failure — the replacement would be re-spawned
            # with the bare task and would have to guess what was wrong. Hand it
            # the validator's own message (field path + expected/got), which is
            # exactly the correction it needs.
            if schema_validated is False and schema_error:
                feedback = (
                    f"Your previous output failed schema validation: {schema_error}. "
                    "Ensure your output is valid JSON matching the required response_schema."
                )
            else:
                feedback = str(step.get("judge_feedback") or "")
            try:
                (
                    redispatched_key,
                    retry_chain_updates,
                    retry_retired_keys,
                ) = await spawn_step_replacement(
                    with_judge_feedback(
                        build_task_with_bindings(
                            build_task_with_dep_results(step, steps, results),
                            step,
                            steps,
                            results,
                        ),
                        feedback,
                    ),
                    requester_key,
                    step,
                    flow_id=flow_id,
                    state=state,
                    # Timeout/crash/exception replacements start a fresh
                    # session; judge/schema failures continue the same one.
                    same_session=declared_outcome != StepOutcome.FAILURE.value,
                )
            except Exception as exc:
                retry_text = (
                    f"\n  retry: re-dispatch failed for step_id={step_id} "
                    f"({type(exc).__name__}: {exc}); step left done with the failure result"
                )
            else:
                retry_count_after = step_retry_count(step) + 1
                apply_redispatch(step, redispatched_key, retry_count_after)
                retry_text = (
                    f"\n  retry: re-dispatched step_id={step_id}, "
                    f"child_session_key={redispatched_key}, "
                    f"retry_count={retry_count_after}/{policy['max_retries']}, "
                    f"retry_delay_seconds={policy['retry_delay_seconds']}"
                )

    validation_text = ""
    judge_text = ""
    outcome_text = ""
    if step is not None and redispatched_key is None:
        criteria = (validation_criteria or "").strip()
        if criteria:
            step["validation_criteria"] = criteria
        stored_criteria = str(step.get("validation_criteria") or "").strip()
        # Tier 2 criteria: judge_criteria wins over the legacy field.
        judge_criteria_text = str(step.get("judge_criteria") or "").strip()
        if judge_criteria_text:
            validation_text = f"\n  judge_criteria: {judge_criteria_text}"
        elif stored_criteria:
            validation_text = f"\n  validation_criteria: {stored_criteria}"

        if schema_validated is False:
            # Tier 1 failed with no retry left: the expectation was not met.
            # No judge call — the structure is already known to be wrong. A
            # repeated failed resume keeps the first fail_reason.
            if pre_status == StepStatus.FAILED.value:
                outcome_text = f"\n  outcome: failed (still; schema invalid: {schema_error})"
            else:
                set_step_status(
                    step,
                    StepStatus.FAILED,
                    fail_reason=f"response_schema not satisfied: {schema_error}",
                )
                outcome_text = f"\n  outcome: failed (schema, no retry left: {schema_error})"
        elif declared_outcome == StepOutcome.FAILURE.value:
            # The caller reported a definitive failure: it outranks the gates.
            if pre_status == StepStatus.FAILED.value:
                outcome_text = "\n  outcome: failed (still; existing fail_reason preserved)"
            else:
                set_step_status(
                    step,
                    StepStatus.FAILED,
                    fail_reason=f"step_outcome=failure: {(result or '')[:200]}",
                )
                outcome_text = "\n  outcome: failed (declared by the caller)"
        elif declared_outcome == StepOutcome.BLOCKED.value:
            # The run did work but completion was never proven (budget/time
            # exhausted). Keep the partial result readable and the dependents
            # blocked; the agent can retry, replan, or cancel the flow.
            set_step_status(
                step,
                StepStatus.BLOCKED,
                block_reason=f"step_outcome=blocked: {(result or '')[:200]}",
            )
            outcome_text = "\n  outcome: blocked (declared by the caller)"
        elif declared_outcome == StepOutcome.SKIPPED.value:
            set_step_status(step, StepStatus.SKIPPED, skip_reason="step_outcome=skipped")
            outcome_text = "\n  outcome: skipped (declared by the caller)"
        elif step.get("self_evaluate") and (judge_criteria_text or stored_criteria):
            # Opt-in scored self-evaluation (WorkMode stage 3). This branch is
            # isolated from the default three-value judge below so the existing
            # verdict contract is untouched for every other step.
            min_score = _self_eval_min_score(step)
            max_retries = _self_eval_max_retries(step)
            self_eval = await judge_step_self_eval(
                step_task=str(step.get("task") or ""),
                criteria=judge_criteria_text or stored_criteria,
                result_text=result,
                verification=await _verification_for_step(step),
                structured_result=parsed_result if schema_validated else None,
            )
            step["self_eval_score"] = self_eval.score
            if self_eval.score is None:
                # An outage is never a passing score — treat like judge UNKNOWN.
                if str(COMPLETION_JUDGE.get("on_judge_error", "block")).lower() == "pass":
                    set_step_status(step, StepStatus.DONE)
                    judge_text = (
                        f"\n  judge: PASS (fail-open, self-eval unavailable): {self_eval.reason}"
                    )
                else:
                    set_step_status(
                        step,
                        StepStatus.BLOCKED,
                        block_reason=f"self-eval unavailable (unverified): {self_eval.reason}",
                    )
                    judge_text = f"\n  judge: BLOCKED (self-eval outage): {self_eval.reason}"
            elif self_eval.score >= min_score:
                set_step_status(step, StepStatus.DONE)
                judge_text = f"\n  judge: self-eval PASS score={self_eval.score}/{min_score}"
            elif step_retry_count(step) < max_retries:
                requester_key = requester_key_for_retry(state, session_id)
                feedback = (
                    f"Self-eval score {self_eval.score}/10 (need {min_score}): "
                    f"{self_eval.reason} {self_eval.feedback}".strip()
                )
                try:
                    (
                        redispatched_key,
                        retry_chain_updates,
                        retry_retired_keys,
                    ) = await spawn_step_replacement(
                        with_judge_feedback(
                            build_task_with_bindings(
                                build_task_with_dep_results(step, steps, results),
                                step,
                                steps,
                                results,
                            ),
                            feedback,
                        ),
                        requester_key,
                        step,
                        flow_id=flow_id,
                        state=state,
                        same_session=True,
                    )
                except Exception as exc:  # tool boundary: block instead of raising
                    set_step_status(
                        step,
                        StepStatus.BLOCKED,
                        block_reason=f"self-eval RETRY re-dispatch failed: {exc}",
                    )
                    judge_text = f"\n  judge: self-eval re-dispatch failed: {exc}"
                else:
                    retry_count_after = step_retry_count(step) + 1
                    apply_redispatch(step, redispatched_key, retry_count_after)
                    step["judge_feedback"] = feedback
                    judge_text = (
                        f"\n  judge: self-eval RETRY score={self_eval.score}/{min_score} "
                        f"({retry_count_after}/{max_retries})"
                    )
            else:
                # Retry budget exhausted: FORCE a pass with an audit marker so
                # a self-critical model cannot deadlock the flow forever.
                step["self_eval_forced_pass"] = True
                set_step_status(step, StepStatus.DONE)
                judge_text = (
                    f"\n  judge: self-eval FORCED PASS score={self_eval.score}/{min_score} "
                    f"after {step_retry_count(step)} retries (max_retries={max_retries})"
                )
        elif judge_criteria_text or stored_criteria:
            # StepJudge is gone: the child CompletionJudge already ran at spawn
            # completion. Resume only consumes its persisted verdict/feedback.
            child_key = str(step.get("child_session_key") or "")
            run = get_run_for_step(
                flow_id=flow_id,
                step_id=str(step.get("step_id") or "") or None,
                child_session_key=child_key,
            )
            completion = run.completion if run is not None else None
            raw_verdict = str(getattr(completion, "judge_verdict", None) or "").strip().lower()
            judge_reason = str(getattr(completion, "judge_feedback", None) or "").strip()
            judge_text = ""
            feedback = judge_reason or "CompletionJudge reported a verified handoff contradiction"
            if raw_verdict == CompletionVerdict.FAILED.value:
                feedback = (
                    judge_reason or "CompletionJudge reported a verified handoff contradiction"
                )
                if step_retry_count(step) < COMPLETION_JUDGE["max_retries"]:
                    requester_key = requester_key_for_retry(state, session_id)
                    try:
                        (
                            redispatched_key,
                            retry_chain_updates,
                            retry_retired_keys,
                        ) = await spawn_step_replacement(
                            with_judge_feedback(
                                build_task_with_bindings(
                                    build_task_with_dep_results(step, steps, results),
                                    step,
                                    steps,
                                    results,
                                ),
                                feedback,
                            ),
                            requester_key,
                            step,
                            flow_id=flow_id,
                            state=state,
                            same_session=True,
                            prior_handoff=getattr(completion, "handoff", None)
                            if completion is not None
                            else None,
                        )
                    except Exception as exc:  # tool boundary: block instead of raising
                        set_step_status(
                            step,
                            StepStatus.BLOCKED,
                            block_reason=f"CompletionJudge FAILED re-dispatch failed: {exc}",
                        )
                        judge_text = (
                            f"\n  judge: FAILED re-dispatch failed ({type(exc).__name__}: {exc})"
                        )
                    else:
                        retry_count_after = step_retry_count(step) + 1
                        apply_redispatch(step, redispatched_key, retry_count_after)
                        step["judge_feedback"] = feedback
                        judge_text = (
                            f"\n  judge: FAILED RETRY ({retry_count_after}/"
                            f"{COMPLETION_JUDGE['max_retries']}), "
                            f"child_session_key={redispatched_key}: {feedback}"
                        )
                else:
                    set_step_status(
                        step,
                        StepStatus.BLOCKED,
                        block_reason=(
                            f"CompletionJudge FAILED retry budget exhausted (retry_count="
                            f"{step_retry_count(step)}, max_retries={COMPLETION_JUDGE['max_retries']}): "
                            f"{feedback}"
                        ),
                    )
                    judge_text = f"\n  judge: BLOCKED retry budget exhausted: {feedback}"
            elif raw_verdict == CompletionVerdict.DONE.value:
                set_step_status(step, StepStatus.DONE)
                judge_text = f"\n  judge: PASS {judge_reason}"
            else:
                # CONTINUE/DRIFTED should have been settled in the goal loop; a
                # missing verdict means the judge never ran. Treat it as an
                # outage, never as a free PASS.
                if str(COMPLETION_JUDGE.get("on_judge_error", "block")).lower() == "pass":
                    logger.warning(
                        "TaskFlow step {}: CompletionJudge unavailable, failing open by config",
                        step_id,
                    )
                    set_step_status(step, StepStatus.DONE)
                    judge_text = f"\n  judge: PASS (fail-open, judge unavailable): {judge_reason}"
                else:
                    set_step_status(
                        step,
                        StepStatus.BLOCKED,
                        block_reason=f"CompletionJudge unavailable (unverified): {judge_reason}",
                    )
                    judge_text = f"\n  judge: BLOCKED (unverified, judge outage): {judge_reason}"
        else:
            set_step_status(step, StepStatus.DONE)
    newly_ready: list[str] = []

    # Resuming a waiting flow returns it to running; a running flow stays running.
    new_status = (
        TaskFlowStatus.RUNNING.value if flow["status"] == TaskFlowStatus.WAITING.value else None
    )

    # Aggregate the child's token spend when the caller reports it. The
    # idempotency guard above already returned for a duplicate delivery, so a
    # redelivered result never double-counts.
    total_tokens: int | None = None
    total_cost: float | None = None
    if token_usage:
        from config.features import MODEL_PRICING

        input_tokens = int(token_usage.get("input_tokens") or 0)
        output_tokens = int(token_usage.get("output_tokens") or 0)
        pricing_table = MODEL_PRICING["model_pricing_per_m_tokens"]
        model_name = str(token_usage.get("model_name") or "")
        pricing = pricing_table.get(model_name, pricing_table["_default"])

        total_tokens = int(flow.get("total_tokens") or 0) + input_tokens + output_tokens
        cost_delta = (
            input_tokens * pricing["input"] / 1_000_000
            + output_tokens * pricing["output"] / 1_000_000
        )
        total_cost = round(float(flow.get("total_cost") or 0.0) + cost_delta, 6)

    if redispatched_key is not None:
        replacement_key = redispatched_key
        replacement_count = retry_count_after or 0

        def build_state(fresh_flow: dict, _attempt: int) -> dict:
            fresh_state = dict(fresh_flow["state"])
            fresh_results = list(fresh_state.get("results") or [])
            if not any(
                isinstance(r, dict) and r.get("result_hash") == result_hash_value
                for r in fresh_results
            ):
                fresh_results.append(result_record)
            fresh_steps = list(fresh_state.get("steps") or [])
            target = next((s for s in fresh_steps if s.get("step_id") == step_id), None)
            if target is not None:
                apply_redispatch(target, replacement_key, replacement_count)
                if step is not None and step.get("judge_feedback"):
                    target["judge_feedback"] = step["judge_feedback"]
            fresh_state["results"] = fresh_results
            fresh_state["steps"] = fresh_steps
            apply_chain_updates(fresh_state, retry_chain_updates, retry_retired_keys)
            # This resume is progress: give the finish loop fresh budgets.
            fresh_state["finish_nudge_count"] = 0
            fresh_state["consecutive_failures"] = 0
            return fresh_state

        updated, error = await update_flow_with_conflict_retry(
            flow_id,
            revision,
            flow,
            build_state,
            child_keys=[replacement_key],
            session_id=session_id,
            update_kwargs={
                "wait": None,
                "status": new_status,
                "total_tokens": total_tokens,
                "total_cost": total_cost,
            },
        )
        if updated is None:
            assert error is not None
            return error
    else:
        # The verdict above was decided against the FIRST read, but the write
        # must survive a concurrent writer: a parallel step of the same flow
        # finishing at the same moment rewrites the step list, and a plain
        # ``update_flow`` would lose this result to the conflict. The callback
        # re-applies the ALREADY-DECIDED outcome (never re-running the judge or
        # the retry spawn) onto whatever the fresh state holds, then re-derives
        # the unlock set from it — the ids the persisted state actually carries.
        decided_fields = (
            {
                key: step[key]
                for key in (
                    "status",
                    "fail_reason",
                    "block_reason",
                    "skip_reason",
                    "validation_criteria",
                )
                if key in step
            }
            if step is not None
            else {}
        )
        unlocked_from_persisted: dict[str, list[str]] = {}

        def build_state(fresh_flow: dict, _attempt: int) -> dict:
            fresh_state = dict(fresh_flow["state"])
            fresh_steps = list(fresh_state.get("steps") or [])
            fresh_results = list(fresh_state.get("results") or [])
            if step_id is not None:
                target = next((s for s in fresh_steps if s.get("step_id") == step_id), None)
                if target is not None:
                    target.update(decided_fields)
            if not any(
                isinstance(r, dict) and r.get("result_hash") == result_hash_value
                for r in fresh_results
            ):
                fresh_results.append(result_record)
            unlocked_from_persisted["ids"] = unlock_dependents(fresh_steps)
            fresh_state["steps"] = fresh_steps
            fresh_state["results"] = fresh_results
            # A resume is progress: reset the nudge and real-failure budgets.
            # The protocol streak only clears when a step actually reached done.
            fresh_state["finish_nudge_count"] = 0
            fresh_state["consecutive_failures"] = 0
            if decided_fields.get("status") == StepStatus.DONE.value:
                fresh_state["protocol_violation_streak"] = 0
            # Structural deadlock: no ready and no dispatched step remains but
            # work is unfinished. Pause so the stall reminder can surface the
            # decision instead of waiting for the time-based liveness sweep.
            if not fresh_state.get("pause_reason") and is_structurally_deadlocked(fresh_steps):
                fresh_state["pause_reason"] = PAUSE_STRUCTURAL_DEADLOCK
                fresh_state["paused_at"] = time.time()
            return fresh_state

        updated, error = await update_flow_with_conflict_retry(
            flow_id,
            revision,
            flow,
            build_state,
            child_keys=[child_session_key] if child_session_key else [],
            session_id=session_id,
            update_kwargs={
                "wait": None,
                "status": new_status,
                "total_tokens": total_tokens,
                "total_cost": total_cost,
            },
        )
        if updated is None:
            assert error is not None
            return error
        newly_ready = unlocked_from_persisted.get("ids", newly_ready)

    # Auto-dispatch the wave this resume unlocked, plus every sibling that was
    # already ready but never dispatched. A resume is the flow's natural wave
    # boundary: without the full scan the loop can follow one branch and leave a
    # parallel branch parked until finish's ``dag_completeness`` gate. Fail-open: a step that
    # cannot spawn stays ready and is named in the answer for a manual retry.
    dispatched_now: list[str] = []
    dispatch_failures: list[str] = []
    if auto_dispatch and not is_terminal(updated["status"]):
        fresh_steps = list((updated["state"] or {}).get("steps") or [])
        all_ready = [
            str(step["step_id"])
            for step in fresh_steps
            if step.get("step_id") is not None
            and step_status(step) == StepStatus.READY
            and is_auto_dispatch_step(step)
            and not step.get("child_session_key")
            and deps_satisfied(step, fresh_steps)
        ]
        if TASKFLOW_INFRA["auto_dispatch_all_ready_on_resume"]:
            to_dispatch = list(dict.fromkeys([*newly_ready, *all_ready]))
        else:
            to_dispatch = list(dict.fromkeys(newly_ready))
        if to_dispatch:
            dispatched_now, dispatch_failures = await _auto_dispatch_ready(
                flow_id, to_dispatch, session_id
            )
            updated = await store_sqlite.get_flow(flow_id, session_id) or updated
    counts = steps_summary(list((updated["state"] or {}).get("steps") or []))

    counts_text = ",".join(f"{status}={counts[status]}" for status in _STATUS_ORDER)
    unlocked_text = ",".join(newly_ready)
    dispatched_text = ",".join(dispatched_now)
    failure_text = "; ".join(dispatch_failures)
    checkpoint_hint = manual_dispatch_checkpoint_hint(
        list((updated.get("state") or {}).get("steps") or [])
    )
    return (
        f"TaskFlow resumed: flow_id={flow_id}, revision={updated['expected_revision']}, "
        f"results={len(results)}, status={updated['status']}, step_id={step_id}, "
        f"unlocked=[{unlocked_text}], step_statuses={counts_text}"
        f"{validation_text}"
        f"{retry_text}"
        f"{judge_text}"
        f"{source_text}"
        f"{outcome_text}"
        f"{_schema_text(schema_validated, schema_error)}"
        f"\n  auto_dispatched=[{dispatched_text}]"
        + (f"\n  auto_dispatch_failed={failure_text}" if failure_text else "")
        + (f"\n  {checkpoint_hint}" if checkpoint_hint else "")
    )


async def _auto_dispatch_ready(
    flow_id: str, ready_ids: list[str], session_id: str
) -> tuple[list[str], list[str]]:
    """Serialize the auto-dispatch wave on the flow-local dispatch lock."""
    from . import _dispatch

    async with _dispatch.flow_dispatch_lock(flow_id):
        return await _auto_dispatch_ready_locked(flow_id, ready_ids, session_id)


async def _auto_dispatch_ready_locked(
    flow_id: str, ready_ids: list[str], session_id: str
) -> tuple[list[str], list[str]]:
    """Dispatch every ready step in the wave; returns ``(dispatched, failures)``.

    The loop is what makes a flow advance without an AI turn per step: a resume
    that unlocked the next wave starts it here instead of parking until the
    model reads the result and calls ``taskflow_dispatch`` itself. ``ready_ids``
    is the union of the downstream steps this resume unlocked and the siblings
    that were already ready, so a parallel branch cannot be forgotten. Each step
    is dispatched exactly like the dispatch tool does it (task bindings + judge
    feedback), and every failure is reported, never raised — a step that could
    not spawn is left ``ready`` for the caller to retry, and the resume's own
    answer names it.

    The caller holds ``flow_dispatch_lock``, so ``ready_ids`` is re-checked
    against the freshly-read state: a manual dispatch (or another wave) that won
    the lock first has already moved a step to ``dispatched``; that step is
    skipped instead of spawned a second time.
    """
    from . import _dispatch

    dispatched: list[str] = []
    failures: list[str] = []
    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return dispatched, [f"{sid}: flow vanished" for sid in ready_ids]
    state = dict(flow["state"])
    # A paused flow (structural deadlock) is waiting for an agent decision.
    # Auto-dispatching would fight the pause: the agent was told to replan or
    # cancel, and a silent re-dispatch would hide the deadlock again.
    if state.get("pause_reason"):
        return dispatched, []
    steps = list(state.get("steps") or [])
    results = list(state.get("results") or [])
    by_id = {step.get("step_id"): step for step in steps}
    # A step unknown here stays in the list so _spawn_one reports it by id.
    # ``deps_satisfied`` keeps a stale blocked/ready entry from being spawned
    # after a concurrent writer re-blocked it with a new dependency.
    ready_ids = [
        sid
        for sid in ready_ids
        if (step := by_id.get(sid)) is None
        or (
            step_status(step) == StepStatus.READY
            and is_auto_dispatch_step(step)
            and not step.get("child_session_key")
            and deps_satisfied(step, steps)
        )
    ]
    requester_key = requester_session_key(session_id)

    async def _spawn_one(
        sid: str,
    ) -> tuple[str, str | None, str | None, str, dict[str, str], list[str]]:
        """Spawn one step's child; never raises — the failure is a string."""
        step = by_id.get(sid)
        if step is None:
            return sid, None, f"{sid}: unknown step", "", {}, []
        feedback = str(step.get("judge_feedback") or "").strip()
        task_text = with_judge_feedback(
            build_task_with_bindings(
                build_task_with_dep_results(step, steps, results), step, steps, results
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
        except Exception as exc:  # the flow advances without this step; report it
            logger.warning(
                "taskflow auto-dispatch failed for step {} of flow {}: {}", sid, flow_id, exc
            )
            return sid, None, f"{sid}: {type(exc).__name__}: {exc}", feedback, {}, []
        return sid, child_key, None, feedback, updates, retired

    # The wave spawns CONCURRENTLY, bounded by ``max_parallel_dispatch`` (the
    # SUBAGENT lane is the global backpressure; this cap keeps one dispatch call
    # from flooding it). Results are collected in the caller's order.
    semaphore = asyncio.Semaphore(max(1, int(TASKFLOW_INFRA["max_parallel_dispatch"])))

    async def _bounded(
        sid: str,
    ) -> tuple[str, str | None, str | None, str, dict[str, str], list[str]]:
        async with semaphore:
            return await _spawn_one(sid)

    spawned = await asyncio.gather(*(_bounded(sid) for sid in ready_ids))

    records: list[dict] = []
    failed_records: list[dict] = []
    chain_updates: dict[str, str] = {}
    retired_keys: list[str] = []
    for sid, child_key, failure, feedback, updates, retired in spawned:
        chain_updates.update(updates)
        for key in retired:
            if key not in retired_keys:
                retired_keys.append(key)
        if failure is not None or child_key is None:
            message = failure or f"{sid}: dispatch returned no child key"
            failures.append(message)
            # Persisted so the board can tell "waiting for the automatic wave"
            # from "this step's spawn failed and needs a manual retry".
            failed_records.append(
                spawn_failure_record(sid, message.removeprefix(f"{sid}: "), time.time())
            )
            continue
        if feedback:
            by_id[sid].pop("judge_feedback", None)
        records.append(
            {
                "step_id": sid,
                "status": str(StepStatus.DISPATCHED),
                "child_session_key": child_key,
                "dispatched_at": time.time(),
            }
        )
        dispatched.append(sid)

    if records or failed_records or chain_updates or retired_keys:
        # Persist through the CAS-retry helper: the children are ALREADY alive,
        # so a concurrent writer must not be able to drop their keys — the
        # callback re-applies the records onto the fresh step list instead.
        # Failed-spawn markers ride the same write, so a retryable step is
        # visible on the board even when the whole wave failed.
        def build_state(fresh_flow: dict, _attempt: int) -> dict:
            fresh_state = dict(fresh_flow["state"])
            fresh_steps = list(fresh_state.get("steps") or [])
            fresh_state["steps"] = apply_spawn_failures(
                apply_dispatched_steps(fresh_steps, records), failed_records
            )
            apply_chain_updates(fresh_state, chain_updates, retired_keys)
            return fresh_state

        updated, error = await update_flow_with_conflict_retry(
            flow_id,
            flow["expected_revision"],
            flow,
            build_state,
            child_keys=[str(record.get("child_session_key") or "") for record in records],
            session_id=session_id,
        )
        if updated is None:
            if records:
                # The children ARE running; the dispatch record failed. A later
                # resume / dispatch pass reconciles the bookkeeping.
                logger.error(
                    "taskflow auto-dispatch state write failed for flow {}: {}", flow_id, error
                )
            else:
                # No child to protect: the board marker is the only casualty.
                logger.warning(
                    "taskflow auto-dispatch: failed-spawn markers not persisted for flow {}: {}",
                    flow_id,
                    error,
                )
            if error:
                failures.append(error)
    return dispatched, failures


def _schema_text(schema_validated: bool | None, schema_error: str | None) -> str:
    """One response line for the Tier 1 verdict (nothing when no schema ran)."""
    if schema_validated is None:
        return ""
    if schema_validated:
        return "\n  schema: validated"
    return f"\n  schema: invalid ({schema_error})"
