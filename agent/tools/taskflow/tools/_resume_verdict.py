"""Stage helpers for ``taskflow_resume``.

Each function owns one phase of the resume pipeline (argument validation,
result sourcing, step resolution, structural gate, verdict evaluation,
persistence, auto-dispatch, response formatting). Injectable seams such as
``judge_step_self_eval`` / ``verify_step`` are passed in by the caller so that
the tool module's monkeypatch surface stays intact.
"""

import json
import time
from typing import Any
from collections.abc import Callable, Coroutine

from loguru import logger

from config.features import COMPLETION_JUDGE
from agent.tools.subagent.registry.queries import get_run_for_step
from agent.tools.subagent.spawn.completion_judge import CompletionVerdict
from agent.tools.subagent.structured_output import (
    parse_structured_output,
    validate_structured_output,
)
from agent.tools.pub_base import SessionId
from ..config import StepOutcome, StepStatus
from ..step_state import set_step_status
from ._retry import (
    apply_redispatch,
    normalize_policy,
    requester_key_for_retry,
    should_retry_failure,
    spawn_step_replacement,
    step_retry_count,
    with_judge_feedback,
    wait_before_retry,
)
from ._shared import (
    build_task_with_bindings,
    build_task_with_dep_results,
)


def parse_approval_and_outcome(
    approval_context: dict | None,
    step_outcome: str | None,
) -> tuple[str | None, dict | None, str | None]:
    """Validate ``step_outcome`` / ``approval_context``; return (outcome, approval, error)."""
    declared_outcome = (step_outcome or "").strip().lower() or None
    approval: dict | None = None
    if isinstance(approval_context, dict):
        keyword = str(approval_context.get("keyword") or "").strip()
        if not keyword:
            return None, None, "Error: approval_context requires a non-empty keyword"
        approval = {
            "keyword": keyword,
            "tool": str(approval_context.get("tool") or "").strip(),
            "args_hash": str(approval_context.get("args_hash") or "").strip(),
        }
    if declared_outcome == "approved":
        if approval is None:
            return (
                None,
                None,
                "Error: step_outcome='approved' requires approval_context {keyword, tool}",
            )
    elif declared_outcome is not None and declared_outcome not in {
        member.value for member in StepOutcome
    }:
        allowed = ", ".join(member.value for member in StepOutcome)
        return None, None, f"Error: step_outcome must be one of: {allowed}, approved"
    if approval is not None and declared_outcome != "approved":
        return None, None, "Error: approval_context requires step_outcome='approved'"
    return declared_outcome, approval, None


def resolve_result_source(
    *,
    flow_id: str,
    child_session_key: str,
    step_id: str,
    result: str,
    declared_outcome: str | None,
    state_steps: list[dict],
    structured_result: dict | None,
    force_result: bool,
) -> tuple[str, str, str | None]:
    """Apply the child-completion result default; return (result, source_text, error)."""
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
                result,
                "",
                f"Error: child {child_session_key} is still {child_status} (elapsed {elapsed}); "
                "its result is not final. Call taskflow(action='wait_all') to wait for the "
                "whole flow to stop (or resume after it settles), or pass force_result=true "
                "to override deliberately.",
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
                result,
                "",
                f"Error: the supplied result is {len(result)} chars but the child already stored "
                f"{len(stored_result)} chars (completion.result_text). Omit `result` to inject the "
                "child's own result, or pass force_result=true to submit a deliberate summary.",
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
    return result, source_text, None


def resolve_step_for_resume(
    *,
    flow_id: str,
    steps: list[dict],
    step_id: str | None,
    child_session_key: str,
    explicit_step_id: bool,
    result_hash_value: str,
    declared_outcome: str | None,
    supplied_result: bool,
    structured_result: dict | None,
    force_result: bool,
) -> tuple[dict | None, str | None, str | None]:
    """Resolve the target step and reject meaningless/closed resumes; return (step, step_id, error)."""
    if step_id:
        # An explicit step_id used to be IGNORED (the lookup only matched the
        # child key), so resuming an undispatched step recorded an orphan
        # result with step_id=None while the step stayed ready — a silent
        # no-op. Resolve by id and refuse the meaningless cases.
        by_id = next((s for s in steps if str(s.get("step_id") or "") == step_id), None)
        if by_id is None:
            return None, None, f"Error: step_id '{step_id}' does not exist in flow '{flow_id}'"
        bound_child = str(by_id.get("child_session_key") or "")
        if child_session_key and bound_child != child_session_key:
            return (
                None,
                None,
                f"Error: step '{step_id}' is dispatched to child "
                f"'{bound_child or '<none>'}', not '{child_session_key}'",
            )
        if explicit_step_id and StepStatus(str(by_id.get("status") or "")) in (
            StepStatus.READY,
            StepStatus.BLOCKED,
        ):
            return (
                None,
                None,
                f"Error: step '{step_id}' has not been dispatched "
                f"(status={by_id.get('status')}); dispatch it first, then resume with the "
                "child_session_key it returns",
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
            None,
            None,
            f"TaskFlow resume skipped (step already {pre_status}): flow_id={flow_id}, "
            f"step_id={step_id}, result_hash={result_hash_value}",
        )
    if (
        step is not None
        and pre_status == StepStatus.FAILED.value
        and declared_outcome == StepOutcome.FAILURE.value
        and not supplied_result
        and not force_result
    ):
        return (
            None,
            None,
            f"TaskFlow resume skipped (step already failed): flow_id={flow_id}, "
            f"step_id={step_id}, result_hash={result_hash_value}",
        )
    return step, step_id, None


def run_structural_gate(
    *,
    step: dict | None,
    result: str,
    structured_result: dict | None,
    declared_outcome: str | None,
) -> tuple[Any, bool | None, str | None]:
    """Tier 1 structural validation (no model calls); return (parsed, validated, error)."""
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
        else:
            schema_validated = False
            schema_error = schema_error or "no structured result to validate"
    return parsed_result, schema_validated, schema_error


async def try_failure_redispatch(
    *,
    step: dict,
    steps: list[dict],
    results: list[dict],
    state: dict,
    result: str,
    schema_validated: bool | None,
    schema_error: str | None,
    declared_outcome: str | None,
    flow_id: str,
    session_id: SessionId,
    step_id: str | None,
) -> tuple[str, str | None, int | None, dict[str, str], list[str]]:
    """Re-dispatch a step whose result classifies as a failure allowed by policy."""
    retry_text = ""
    redispatched_key: str | None = None
    retry_count_after: int | None = None
    retry_chain_updates: dict[str, str] = {}
    retry_retired_keys: list[str] = []
    policy = normalize_policy(step)
    if policy is not None and should_retry_failure(step, result, schema_validated=schema_validated):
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
                        build_task_with_dep_results(
                            step, steps, results, flow_id=flow_id, session_id=session_id
                        ),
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
    return retry_text, redispatched_key, retry_count_after, retry_chain_updates, retry_retired_keys


async def _spawn_verdict_replacement(
    *,
    step: dict,
    steps: list[dict],
    results: list[dict],
    state: dict,
    feedback: str,
    flow_id: str,
    session_id: SessionId,
    same_session: bool = True,
    prior_handoff: Any = None,
) -> tuple[str, dict[str, str], list[str]]:
    requester_key = requester_key_for_retry(state, session_id)
    kwargs: dict[str, Any] = {}
    if prior_handoff is not None:
        kwargs["prior_handoff"] = prior_handoff
    return await spawn_step_replacement(
        with_judge_feedback(
            build_task_with_bindings(
                build_task_with_dep_results(
                    step, steps, results, flow_id=flow_id, session_id=session_id
                ),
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
        same_session=same_session,
        **kwargs,
    )


async def apply_self_eval_verdict(
    *,
    step: dict,
    steps: list[dict],
    results: list[dict],
    state: dict,
    result: str,
    parsed_result: Any,
    schema_validated: bool | None,
    criteria: str,
    min_score: int,
    max_retries: int,
    flow_id: str,
    session_id: SessionId,
    judge_step_self_eval: Callable[..., Coroutine[Any, Any, Any]],
    verify_step: Callable[[dict], Coroutine[Any, Any, Any]],
) -> tuple[str, str | None, int | None, dict[str, str], list[str]]:
    """Opt-in scored self-evaluation (WorkMode stage 3)."""
    redispatched_key: str | None = None
    retry_count_after: int | None = None
    retry_chain_updates: dict[str, str] = {}
    retry_retired_keys: list[str] = []
    self_eval = await judge_step_self_eval(
        step_task=str(step.get("task") or ""),
        criteria=criteria,
        result_text=result,
        verification=await verify_step(step),
        structured_result=parsed_result if schema_validated else None,
    )
    step["self_eval_score"] = self_eval.score
    if self_eval.score is None:
        # An outage is never a passing score — treat like judge UNKNOWN.
        if str(COMPLETION_JUDGE.get("on_judge_error", "block")).lower() == "pass":
            set_step_status(step, StepStatus.DONE)
            judge_text = f"\n  judge: PASS (fail-open, self-eval unavailable): {self_eval.reason}"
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
        feedback = (
            f"Self-eval score {self_eval.score}/10 (need {min_score}): "
            f"{self_eval.reason} {self_eval.feedback}".strip()
        )
        try:
            (
                redispatched_key,
                retry_chain_updates,
                retry_retired_keys,
            ) = await _spawn_verdict_replacement(
                step=step,
                steps=steps,
                results=results,
                state=state,
                feedback=feedback,
                flow_id=flow_id,
                session_id=session_id,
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
    return judge_text, redispatched_key, retry_count_after, retry_chain_updates, retry_retired_keys


async def apply_completion_judge_verdict(
    *,
    step: dict,
    steps: list[dict],
    results: list[dict],
    state: dict,
    step_id: str | None,
    flow_id: str,
    session_id: SessionId,
) -> tuple[str, str | None, int | None, dict[str, str], list[str]]:
    """Consume the child CompletionJudge's persisted verdict/feedback."""
    redispatched_key: str | None = None
    retry_count_after: int | None = None
    retry_chain_updates: dict[str, str] = {}
    retry_retired_keys: list[str] = []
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
    feedback = judge_reason or "CompletionJudge reported a verified handoff contradiction"
    if raw_verdict == CompletionVerdict.FAILED.value:
        if step_retry_count(step) < COMPLETION_JUDGE["max_retries"]:
            try:
                (
                    redispatched_key,
                    retry_chain_updates,
                    retry_retired_keys,
                ) = await _spawn_verdict_replacement(
                    step=step,
                    steps=steps,
                    results=results,
                    state=state,
                    feedback=feedback,
                    flow_id=flow_id,
                    session_id=session_id,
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
                judge_text = f"\n  judge: FAILED re-dispatch failed ({type(exc).__name__}: {exc})"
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
    return judge_text, redispatched_key, retry_count_after, retry_chain_updates, retry_retired_keys


async def evaluate_verdict(
    *,
    step: dict | None,
    steps: list[dict],
    results: list[dict],
    state: dict,
    result: str,
    parsed_result: Any,
    schema_validated: bool | None,
    schema_error: str | None,
    pre_status: str,
    declared_outcome: str | None,
    validation_criteria: str | None,
    flow_id: str,
    session_id: SessionId,
    self_eval_min_score: Callable[[dict], int],
    self_eval_max_retries: Callable[[dict], int],
    judge_step_self_eval: Callable[..., Coroutine[Any, Any, Any]],
    verify_step: Callable[[dict], Coroutine[Any, Any, Any]],
) -> tuple[str, str, str, str | None, int | None, dict[str, str], list[str]]:
    """Run Tier 2 / outcome decisions for a step; return the report fragments and any re-dispatch."""
    validation_text = ""
    judge_text = ""
    outcome_text = ""
    redispatched_key: str | None = None
    retry_count_after: int | None = None
    retry_chain_updates: dict[str, str] = {}
    retry_retired_keys: list[str] = []
    if step is None:
        return (
            validation_text,
            judge_text,
            outcome_text,
            redispatched_key,
            retry_count_after,
            retry_chain_updates,
            retry_retired_keys,
        )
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
        # This branch is isolated from the default three-value judge below so
        # the existing verdict contract is untouched for every other step.
        (
            judge_text,
            redispatched_key,
            retry_count_after,
            retry_chain_updates,
            retry_retired_keys,
        ) = await apply_self_eval_verdict(
            step=step,
            steps=steps,
            results=results,
            state=state,
            result=result,
            parsed_result=parsed_result,
            schema_validated=schema_validated,
            criteria=judge_criteria_text or stored_criteria,
            min_score=self_eval_min_score(step),
            max_retries=self_eval_max_retries(step),
            flow_id=flow_id,
            session_id=session_id,
            judge_step_self_eval=judge_step_self_eval,
            verify_step=verify_step,
        )
    elif judge_criteria_text or stored_criteria:
        (
            judge_text,
            redispatched_key,
            retry_count_after,
            retry_chain_updates,
            retry_retired_keys,
        ) = await apply_completion_judge_verdict(
            step=step,
            steps=steps,
            results=results,
            state=state,
            step_id=str(step.get("step_id") or "") or None,
            flow_id=flow_id,
            session_id=session_id,
        )
    else:
        set_step_status(step, StepStatus.DONE)
    return (
        validation_text,
        judge_text,
        outcome_text,
        redispatched_key,
        retry_count_after,
        retry_chain_updates,
        retry_retired_keys,
    )
