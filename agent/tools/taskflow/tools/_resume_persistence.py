"""Stage helpers for ``taskflow_resume``.

Each function owns one phase of the resume pipeline (argument validation,
result sourcing, step resolution, structural gate, verdict evaluation,
persistence, auto-dispatch, response formatting). Injectable seams such as
``judge_step_self_eval`` / ``verify_step`` are passed in by the caller so that
the tool module's monkeypatch surface stays intact.
"""

import time
from dataclasses import dataclass
from typing import Any
from collections.abc import Callable, Coroutine


from agent.tools.pub_base import SessionId
from ..config import StepStatus
from ..registry import store_sqlite
from . import _resume_verdict as rv
from ._retry import (
    apply_redispatch,
)
from ._shared import (
    apply_chain_updates,
    deps_satisfied,
    is_auto_dispatch_step,
    is_structurally_deadlocked,
    is_terminal,
    manual_dispatch_checkpoint_hint,
    PAUSE_STRUCTURAL_DEADLOCK,
    step_status,
    steps_summary,
    unlock_dependents,
    update_flow_with_conflict_retry,
)


def compute_token_totals(flow: dict, token_usage: dict | None) -> tuple[int | None, float | None]:
    """Aggregate the child's token spend onto the flow (idempotency already guarded)."""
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
    return total_tokens, total_cost


async def persist_resume_state(
    *,
    flow: dict,
    flow_id: str,
    revision: int,
    session_id: SessionId,
    step: dict | None,
    step_id: str | None,
    result_record: dict,
    result_hash_value: str,
    declared_outcome: str | None,
    redispatched_key: str | None,
    retry_count_after: int | None,
    retry_chain_updates: dict[str, str],
    retry_retired_keys: list[str],
    new_status: str | None,
    total_tokens: int | None,
    total_cost: float | None,
    child_session_key: str,
) -> tuple[dict | None, list[str], str | None]:
    """Persist the already-decided outcome through CAS retry; return (updated, newly_ready, error)."""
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
            return None, [], error
        return updated, [], None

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
            isinstance(r, dict) and r.get("result_hash") == result_hash_value for r in fresh_results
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
        return None, [], error
    return updated, unlocked_from_persisted.get("ids", []), None


async def auto_dispatch_wave(
    *,
    updated: dict,
    flow_id: str,
    newly_ready: list[str],
    auto_dispatch: bool,
    session_id: SessionId,
    dispatch_ready: Callable[
        [str, list[str], SessionId], Coroutine[Any, Any, tuple[list[str], list[str]]]
    ],
) -> tuple[dict, list[str], list[str]]:
    """Auto-dispatch the wave this resume unlocked plus every already-ready sibling."""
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
        to_dispatch = list(dict.fromkeys([*newly_ready, *all_ready]))
        if to_dispatch:
            dispatched_now, dispatch_failures = await dispatch_ready(
                flow_id, to_dispatch, session_id
            )
            updated = await store_sqlite.get_flow(flow_id, session_id) or updated
    return updated, dispatched_now, dispatch_failures


def format_resume_response(
    *,
    flow_id: str,
    updated: dict,
    results: list[dict],
    step_id: str | None,
    newly_ready: list[str],
    status_order: tuple[str, ...],
    validation_text: str,
    retry_text: str,
    judge_text: str,
    source_text: str,
    outcome_text: str,
    schema_validated: bool | None,
    schema_error: str | None,
    dispatched_now: list[str],
    dispatch_failures: list[str],
) -> str:
    """Render the single tool-result line for a resume."""
    counts = steps_summary(list((updated["state"] or {}).get("steps") or []))
    counts_text = ",".join(f"{status}={counts[status]}" for status in status_order)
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


def _schema_text(schema_validated: bool | None, schema_error: str | None) -> str:
    """One response line for the Tier 1 verdict (nothing when no schema ran)."""
    if schema_validated is None:
        return ""
    if schema_validated:
        return "\n  schema: validated"
    return f"\n  schema: invalid ({schema_error})"


@dataclass
class ResumeDecision:
    """Resolved outcome of applying a result to a flow step (before CAS persistence)."""

    result_record: dict
    parsed_result: Any
    schema_validated: bool | None
    schema_error: str | None
    retry_text: str
    redispatched_key: str | None
    retry_count_after: int | None
    retry_chain_updates: dict[str, str]
    retry_retired_keys: list[str]
    validation_text: str
    judge_text: str
    outcome_text: str


async def decide_resume_outcome(
    *,
    step: dict | None,
    steps: list[dict],
    results: list[dict],
    state: dict,
    result: str,
    structured_result: dict | None,
    declared_outcome: str | None,
    validation_criteria: str | None,
    pre_status: str,
    flow_id: str,
    session_id: SessionId,
    step_id: str | None,
    result_hash_value: str,
    child_session_key: str,
    self_eval_min_score: Callable[[dict], int],
    self_eval_max_retries: Callable[[dict], int],
    judge_step_self_eval: Callable[..., Coroutine[Any, Any, Any]],
    verify_step: Callable[[dict], Coroutine[Any, Any, Any]],
) -> ResumeDecision:
    """Build the result record and run Tier 1 + retry + Tier 2 decisions."""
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
    parsed_result, schema_validated, schema_error = rv.run_structural_gate(
        step=step,
        result=result,
        structured_result=structured_result,
        declared_outcome=declared_outcome,
    )
    if schema_validated:
        result_record["structured_result"] = parsed_result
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
        (
            retry_text,
            redispatched_key,
            retry_count_after,
            retry_chain_updates,
            retry_retired_keys,
        ) = await rv.try_failure_redispatch(
            step=step,
            steps=steps,
            results=results,
            state=state,
            result=result,
            schema_validated=schema_validated,
            schema_error=schema_error,
            declared_outcome=declared_outcome,
            flow_id=flow_id,
            session_id=session_id,
            step_id=step_id,
        )

    validation_text = ""
    judge_text = ""
    outcome_text = ""
    if step is not None and redispatched_key is None:
        (
            validation_text,
            judge_text,
            outcome_text,
            verdict_key,
            verdict_count,
            verdict_updates,
            verdict_retired,
        ) = await rv.evaluate_verdict(
            step=step,
            steps=steps,
            results=results,
            state=state,
            result=result,
            parsed_result=parsed_result,
            schema_validated=schema_validated,
            schema_error=schema_error,
            pre_status=pre_status,
            declared_outcome=declared_outcome,
            validation_criteria=validation_criteria,
            flow_id=flow_id,
            session_id=session_id,
            self_eval_min_score=self_eval_min_score,
            self_eval_max_retries=self_eval_max_retries,
            judge_step_self_eval=judge_step_self_eval,
            verify_step=verify_step,
        )
        if verdict_key is not None:
            redispatched_key = verdict_key
            retry_count_after = verdict_count
            retry_chain_updates = verdict_updates
            retry_retired_keys = verdict_retired

    return ResumeDecision(
        result_record=result_record,
        parsed_result=parsed_result,
        schema_validated=schema_validated,
        schema_error=schema_error,
        retry_text=retry_text,
        redispatched_key=redispatched_key,
        retry_count_after=retry_count_after,
        retry_chain_updates=retry_chain_updates,
        retry_retired_keys=retry_retired_keys,
        validation_text=validation_text,
        judge_text=judge_text,
        outcome_text=outcome_text,
    )
