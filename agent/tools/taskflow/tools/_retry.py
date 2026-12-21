"""Step-level retry policy helpers.

A step may carry a declarative ``retry_policy`` dict::

    {"max_retries": int, "retry_delay_seconds": float, "retry_on": list[str]}

``retry_count`` (stored on the step, default 0) counts RE-dispatch attempts,
never the original dispatch: 0 while the first child runs, 1 once the first
replacement is spawned. A retry is allowed while
``retry_count < max_retries``; every field lives inside ``state_json`` (no
schema migration).

Failure classification is result-text based (``classify_failure``): the
``retry_on`` filter matches the classified type, while an empty list retries
every classified failure. ``taskflow_wait_all`` detects a dead child without
any result text, so it always consumes the budget while it lasts.

The replacement spawn goes through the shared, monkeypatchable
``_dispatch.dispatch_child`` seam (module-qualified call).
"""

import asyncio
import time
from typing import Any

from ..config import StepStatus
from . import _dispatch
from ._shared import (
    build_task_with_bindings,
    build_task_with_dep_results,
    requester_session_key,
    result_hash,
    update_flow_with_conflict_retry,
)

DEFAULT_RETRY_DELAY_SECONDS = 60.0

# Ordered classifier: timeout/rate-limit are checked before the generic error
# bucket, so a text naming both (e.g. "failed: timed out") gets the specific
# type the ``retry_on`` filter expects.
_FAILURE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("timeout", ("timeout", "timed out", "time limit")),
    ("rate_limit", ("rate limit", "rate_limit", "429", "too many requests")),
    ("error", ("error", "failed", "failure", "exception", "traceback", "aborted", "crashed")),
)

# Success phrasings that literally contain a failure word ("no errors") but
# report zero failures; stripped before classification so a clean result can
# never trigger a gratuitous retry.
_NEGATED_FAILURE_PHRASES: tuple[str, ...] = (
    "no error",
    "0 errors",
    "zero errors",
    "error-free",
    "error free",
    "without error",
    "no failure",
    "no exception",
    "no problem",
)


def classify_failure(result: str) -> str | None:
    """Classify a result text as a failure type, or None when it looks clean."""
    text = (result or "").lower()
    for phrase in _NEGATED_FAILURE_PHRASES:
        text = text.replace(phrase, " ")
    for error_type, needles in _FAILURE_PATTERNS:
        if any(needle in text for needle in needles):
            return error_type
    return None


def normalize_policy(step: dict) -> dict | None:
    """Return the step's retry policy with defaults filled, or None.

    A missing/malformed policy degrades to None: the step keeps the legacy
    no-retry behavior instead of failing the tool call.
    """
    raw = step.get("retry_policy")
    if not isinstance(raw, dict):
        return None
    try:
        max_retries = max(0, int(raw.get("max_retries") or 0))
        delay_raw = raw.get("retry_delay_seconds")
        delay = DEFAULT_RETRY_DELAY_SECONDS if delay_raw is None else max(0.0, float(delay_raw))
    except (TypeError, ValueError):
        return None
    retry_on_raw = raw.get("retry_on")
    retry_on = [str(item) for item in retry_on_raw] if isinstance(retry_on_raw, list) else []
    return {"max_retries": max_retries, "retry_delay_seconds": delay, "retry_on": retry_on}


def step_retry_count(step: dict) -> int:
    """Read a step's retry counter; absent/garbage values degrade to 0."""
    try:
        return max(0, int(step.get("retry_count") or 0))
    except (TypeError, ValueError):
        return 0


def retries_remaining(step: dict) -> int:
    """Retries still available under the step's policy (0 without a policy)."""
    policy = normalize_policy(step)
    if policy is None:
        return 0
    return max(0, policy["max_retries"] - step_retry_count(step))


def should_retry_failure(step: dict, result: str, *, schema_validated: bool | None = None) -> bool:
    """True when a failure consumes a retry under the policy.

    A clean result never retries. With a non-empty ``retry_on`` only matching
    classified types retry; with an empty list every classified failure does.

    ``schema_validated is False`` is a failure signal of its own: the result
    missed the step's declared ``response_schema`` (a required field absent, a
    wrong type, unparseable JSON), which text classification cannot see. It
    retries unless ``retry_on`` names other types and omits ``schema_error`` —
    i.e. an explicit ``retry_on`` list still decides, so a caller can opt out.
    """
    policy = normalize_policy(step)
    if policy is None or retries_remaining(step) <= 0:
        return False
    if schema_validated is False:
        if not policy["retry_on"]:
            return True
        return "schema_error" in policy["retry_on"]
    failure_type = classify_failure(result)
    if failure_type is None:
        return False
    if not policy["retry_on"]:
        return True
    return failure_type in policy["retry_on"]


def validate_policy(raw: object) -> str | None:
    """Return an ``Error:`` text for a malformed policy, else None."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return "Error: retry_policy must be a dict (max_retries, retry_delay_seconds, retry_on)"
    max_retries = raw.get("max_retries")
    if max_retries is not None:
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            return "Error: retry_policy.max_retries must be a non-negative integer"
    delay = raw.get("retry_delay_seconds")
    if delay is not None:
        if isinstance(delay, bool) or not isinstance(delay, (int, float)) or delay < 0:
            return "Error: retry_policy.retry_delay_seconds must be a non-negative number"
    retry_on = raw.get("retry_on")
    if retry_on is not None:
        if not isinstance(retry_on, list) or not all(isinstance(item, str) for item in retry_on):
            return "Error: retry_policy.retry_on must be a list of strings"
    return None


def is_redispatch(step: dict) -> bool:
    """True when the step was already dispatched once, so its budget applies."""
    return bool(step.get("child_session_key")) or step_retry_count(step) > 0


def requester_key_for_retry(state: dict, session_id: str) -> str:
    """Requester key for a replacement child: flow creator, else the caller."""
    creator = str(state.get("creator_session_key") or "").strip()
    if creator:
        return creator
    return requester_session_key(session_id) if session_id else ""


async def wait_before_retry(policy: dict) -> None:
    """Sleep the policy's declared backoff (a 0 delay is a no-op)."""
    delay = float(policy.get("retry_delay_seconds") or 0.0)
    if delay > 0:
        await asyncio.sleep(delay)


def with_judge_feedback(task: str, feedback: str) -> str:
    """Append a judge's retry guidance to a re-dispatched task.

    Shared by ``taskflow_dispatch`` (pre-dispatch) and ``taskflow_resume``'s
    in-place re-dispatch: a step already marked DISPATCHED can no longer go
    through ``taskflow_dispatch``, so its replacement child would otherwise be
    spawned with the bare task text and never see the judge's guidance.
    """
    feedback = (feedback or "").strip()
    if not feedback:
        return task
    return (
        f"{task}\n\n## Previous Attempt Feedback\n"
        "The previous attempt was judged and needs revision:\n"
        f"{feedback}\n\n"
        "Address this feedback and complete the task."
    )


async def spawn_replacement(
    task: str,
    requester_key: str,
    *,
    output_schema: dict | None = None,
    functional_role: str | None = None,
    step_model: str | None = None,
    step_timeout_seconds: float | None = None,
    flow_id: str | None = None,
    step_id: str | None = None,
    approval_context: dict | None = None,
    step_persona: str | None = None,
    step_skills_whitelist: list[str] | None = None,
    step_goal_max_turns: int | None = None,
    expected_evidence_chain: list[dict] | None = None,
    allowed_paths: list[str] | None = None,
    prior_handoff: dict | None = None,
    chain_id: str | None = None,
    chain_position: str | None = None,
) -> str:
    """Spawn the step's replacement child through the shared dispatch seam.

    The replacement must inherit EVERYTHING the original dispatch carried: the
    step's ``response_schema`` (the child's structured-output contract — without
    it a schema-failed retry cannot know the full schema, only the error), its
    functional role, model override, run timeout and TaskFlow context. Keyword-only
    so a caller that forgets one is refused rather than silently spawning a
    default child.
    """
    extra: dict[str, Any] = {}
    if chain_id:
        extra["chain_id"] = chain_id
    if chain_position:
        extra["chain_position"] = chain_position
    return await _dispatch.dispatch_child(
        task=task,
        requester_session_key=requester_key,
        label=None,
        functional_role=functional_role,
        output_schema=output_schema,
        step_model=step_model,
        step_timeout_seconds=step_timeout_seconds,
        flow_id=flow_id,
        step_id=step_id,
        approval_context=approval_context,
        step_persona=step_persona,
        step_skills_whitelist=step_skills_whitelist,
        step_goal_max_turns=step_goal_max_turns,
        expected_evidence_chain=expected_evidence_chain,
        allowed_paths=allowed_paths,
        prior_handoff=prior_handoff,
        **extra,
    )


async def spawn_step_replacement(
    task: str,
    requester_key: str,
    step: dict,
    *,
    flow_id: str | None,
    state: dict,
    same_session: bool,
    prior_handoff: dict | None = None,
) -> tuple[str, dict[str, str], list[str]]:
    """Retry-spawn a step: same-session for judge/schema fail, new for crash.

    Returns ``(new_child_key, chain_session_updates, retired_session_keys)``.
    With chain reuse off / non-chain steps this is the historical cold
    ``spawn_replacement`` call.
    """
    from config.features import TASKFLOW_INFRA

    chain_id = str(step.get("chain_id") or "").strip() or None
    position = str(step.get("chain_position") or "").strip() or None
    enabled = bool(TASKFLOW_INFRA.get("chain_session_reuse_enabled"))
    if same_session and enabled and chain_id:
        mapping = state.get("chain_session_keys")
        chain_key = (
            str((mapping or {}).get(chain_id) or "").strip() if isinstance(mapping, dict) else ""
        )
        if chain_key:
            key = await _dispatch.continue_subagent_session(
                chain_session_key=chain_key,
                task=task,
                requester_session_key=requester_key,
                chain_id=chain_id,
                chain_position=position,
                prior_handoff=prior_handoff,
                **step_spawn_kwargs(step, flow_id=flow_id),
            )
            return key, {chain_id: key}, []
    kwargs = step_spawn_kwargs(step, flow_id=flow_id)
    if prior_handoff is not None:
        kwargs["prior_handoff"] = prior_handoff
    key = await spawn_replacement(
        task,
        requester_key,
        chain_id=chain_id if enabled else None,
        chain_position=position if enabled else None,
        **kwargs,
    )
    updates = {chain_id: key} if enabled and chain_id else {}
    retired: list[str] = []
    if enabled and chain_id and isinstance(state.get("chain_session_keys"), dict):
        old_key = str(state["chain_session_keys"].get(chain_id) or "").strip()
        if old_key and old_key != key:
            retired.append(old_key)
    return key, updates, retired


def step_spawn_kwargs(step: dict, *, flow_id: str | None = None) -> dict:
    """The spawn configuration a replacement child inherits from its step.

    One helper for both retry paths in ``taskflow_resume`` (schema-failure and
    CompletionJudge FAILED), so the two can never drift on what a replacement
    keeps.
    The TaskFlow context rides along too: a replacement child must still stamp
    its evidence with the flow it is executing.
    """
    kwargs: dict[str, Any] = {
        "output_schema": step.get("response_schema"),
        "functional_role": step.get("functional_role"),
        "step_model": step.get("step_model"),
        "step_timeout_seconds": step.get("step_timeout_seconds"),
        "flow_id": flow_id,
        "step_id": step.get("step_id"),
        "step_persona": step.get("persona_prompt"),
        "step_skills_whitelist": step.get("skills_whitelist"),
        "step_goal_max_turns": step.get("goal_max_turns"),
    }
    # Expert fields are added only when present so ordinary steps keep the
    # historical spawn keyword set (tests and diagnostics depend on it).
    for step_key, spawn_key in (
        ("expert_id", "expert_id"),
        ("iteration_budget", "expert_iteration_budget"),
        ("max_output_tokens", "expert_max_output_tokens"),
        ("context_window", "expert_context_window"),
    ):
        value = step.get(step_key)
        if value is not None:
            kwargs[spawn_key] = value
    from ._evidence_prepend import evidence_chain_from_step

    chain, allowed = evidence_chain_from_step(step)
    if chain:
        kwargs["expected_evidence_chain"] = chain
    if allowed:
        kwargs["allowed_paths"] = allowed
    # A step approved after a high-risk bubble carries its approval; an
    # ordinary step omits the key entirely so existing dispatch seams (and
    # their callers) keep their exact keyword set.
    if step.get("approval_context"):
        kwargs["approval_context"] = step.get("approval_context")
    return kwargs


def apply_redispatch(step: dict, new_child_key: str, retry_count: int) -> None:
    """Mark the step re-dispatched in place (the caller persists the state)."""
    step["retry_count"] = retry_count
    step["child_session_key"] = new_child_key
    step["dispatched_at"] = time.time()
    step["status"] = str(StepStatus.DISPATCHED)


def exhausted_note(step: dict, *, retry_count: int, max_retries: int) -> str:
    """Failure-note text recorded when a retry budget runs out."""
    child_key = str(step.get("child_session_key") or "")
    return (
        f"retry budget exhausted: step {step.get('step_id')} child "
        f"{child_key or '<none>'} settled without a result after {retry_count} "
        f"retry/retries (max_retries={max_retries}); marked done by taskflow(action='wait_all')"
    )


def failure_result_record(
    child_session_key: str, note: str, now: float, *, step_id: str = "", flow_id: str = ""
) -> dict:
    """Result entry for an exhausted step (same idempotency shape as resume)."""
    return {
        "child_session_key": child_session_key,
        "result": note,
        "result_hash": result_hash(child_session_key, note, flow_id=flow_id, step_id=step_id),
        "injected_at": now,
        "step_id": step_id or None,
        "retry_exhausted": True,
    }


def plan_settled_retries(
    steps: list[dict],
    results: list[dict],
    settled_pairs: list[tuple[str, str]],
) -> list[dict]:
    """Decide the retry action for each settled dispatched step.

    ``settled_pairs`` is the ``(step_id, child_session_key)`` snapshot the poll
    waited on. Each action is either ``"redispatch"`` (budget remains: spawn a
    replacement) or ``"exhausted"`` (mark done with a failure-note result).

    Steps WITHOUT a retry policy produce no action (legacy wait_all behavior),
    and a child whose result was already injected is left alone: the caller
    owns that result.
    """
    injected_pairs = {
        (str(record.get("step_id") or ""), str(record.get("child_session_key") or ""))
        for record in results
        if isinstance(record, dict) and record.get("step_id")
    }
    # Legacy result rows have no step_id; keep matching them by child key, but
    # a chain step's result must not bless a later step sharing that child key.
    legacy_injected_keys = {
        str(record.get("child_session_key") or "")
        for record in results
        if isinstance(record, dict) and not record.get("step_id")
    }
    by_id = {step.get("step_id"): step for step in steps}
    now = time.time()
    actions: list[dict] = []
    for step_id, child_key in settled_pairs:
        step = by_id.get(step_id)
        if step is None:
            continue
        policy = normalize_policy(step)
        if policy is None or (
            (str(step_id), child_key) in injected_pairs or child_key in legacy_injected_keys
        ):
            continue
        count = step_retry_count(step)
        if count < policy["max_retries"]:
            actions.append(
                {
                    "action": "redispatch",
                    "step_id": step_id,
                    "child_session_key": child_key,
                    "retry_count": count + 1,
                    "policy": policy,
                    "task": build_task_with_bindings(
                        build_task_with_dep_results(step, steps, results), step, steps, results
                    ),
                }
            )
        else:
            note = exhausted_note(step, retry_count=count, max_retries=policy["max_retries"])
            actions.append(
                {
                    "action": "exhausted",
                    "step_id": step_id,
                    "child_session_key": child_key,
                    "retry_count": count,
                    "max_retries": policy["max_retries"],
                    "record": failure_result_record(
                        child_key, note, now, step_id=str(step_id), flow_id=""
                    ),
                }
            )
    return actions


async def persist_retry_actions(
    flow_id: str,
    flow: dict,
    executed: dict,
    *,
    session_id: str,
) -> tuple[dict | None, str | None]:
    """Persist the executed wait_all retry plan with optimistic-lock retries.

    ``executed`` is ``{"redispatches": [(action, new_child_key), ...],
    "exhausted": [action, ...]}``. Replacement children are already alive, so
    the write goes through the bounded conflict-retry helper that re-applies
    the plan onto a freshly-read step list instead of dropping them.
    """
    redispatches: list[tuple[dict, str]] = list(executed.get("redispatches") or [])
    exhausted: list[dict] = list(executed.get("exhausted") or [])
    chain_updates = dict(executed.get("chain_updates") or {})
    retired_keys = list(executed.get("retired_keys") or [])
    if not redispatches and not exhausted and not chain_updates:
        return None, None
    new_keys = [new_key for _, new_key in redispatches]

    def build_state(fresh_flow: dict, _attempt: int) -> dict:
        fresh_state = dict(fresh_flow["state"])
        fresh_steps = list(fresh_state.get("steps") or [])
        by_id = {s.get("step_id"): s for s in fresh_steps if s.get("step_id") is not None}
        for action, new_key in redispatches:
            target = by_id.get(action["step_id"])
            if target is not None:
                apply_redispatch(target, new_key, action["retry_count"])
        fresh_results = list(fresh_state.get("results") or [])
        hashes = {r.get("result_hash") for r in fresh_results if isinstance(r, dict)}
        for action in exhausted:
            record = action["record"]
            if record.get("result_hash") not in hashes:
                fresh_results.append(dict(record))
                hashes.add(record.get("result_hash"))
            target = by_id.get(action["step_id"])
            if target is not None:
                target["status"] = str(StepStatus.DONE)
        fresh_state["steps"] = fresh_steps
        fresh_state["results"] = fresh_results
        if chain_updates or retired_keys:
            from ._shared import apply_chain_updates

            apply_chain_updates(fresh_state, chain_updates, retired_keys)
        return fresh_state

    return await update_flow_with_conflict_retry(
        flow_id,
        int(flow["expected_revision"]),
        flow,
        build_state,
        child_keys=new_keys,
        session_id=session_id,
    )
