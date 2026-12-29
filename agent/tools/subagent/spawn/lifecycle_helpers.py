"""Stateless run-lifecycle helpers split out of :mod:`spawn.lifecycle`.

The definitions here have no dependency on the monkeypatched seam symbols;
:mod:`spawn.lifecycle` re-imports them under their original names so every
external patch/import contract on that module stays intact.
"""

import asyncio
import json
import time
from typing import Any

from loguru import logger

from ..hooks.progress import fire_ended_hook
from ..session.cleanup import delete_subagent_session_for_cleanup
from ..types.registry import (
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)
from .child_agent_factory import _child_model_identity
from .handoff import (
    _extract_handoff_json,
    _normalise_handoff,
    _strip_handoff_from_text,
)
from .task_state import (
    clear_acceptance as _clear_acceptance,
    clear_current_task as _clear_current_task,
)


def _store_step_output_schema(child_session_key: str, output_schema: dict | None) -> None:
    """Publish the current step's business schema for the inject middleware."""
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        if output_schema is None:
            state_register_mem.delete_state(child_session_key, StateKey.STEP_OUTPUT_SCHEMA)
            state_register_db.delete_state(child_session_key, StateKey.STEP_OUTPUT_SCHEMA)
        else:
            state_register_mem.set_state(
                child_session_key, StateKey.STEP_OUTPUT_SCHEMA, output_schema
            )
            state_register_db.set_state(
                child_session_key, StateKey.STEP_OUTPUT_SCHEMA, output_schema
            )
    except Exception:  # noqa: BLE001 - schema publication must not block a spawn
        logger.debug("Failed to publish step output_schema", exc_info=True)


def _clear_step_output_schema(child_session_key: str) -> None:
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        state_register_mem.delete_state(child_session_key, StateKey.STEP_OUTPUT_SCHEMA)
        state_register_db.delete_state(child_session_key, StateKey.STEP_OUTPUT_SCHEMA)
    except Exception:  # noqa: BLE001
        logger.debug("Failed to clear step output_schema", exc_info=True)


def _stamp_functional_role(run: SubagentRunRecord) -> None:
    """Publish the current run's runtime mode for SubagentToolRoleGate."""
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        value = run.functional_role.value
        state_register_mem.set_state(run.child_session_key, StateKey.FUNCTIONAL_ROLE, value)
        if run.flow_id:
            state_register_db.set_state(run.child_session_key, StateKey.FUNCTIONAL_ROLE, value)
    except Exception:  # noqa: BLE001 - mode stamping is advisory for the gate
        logger.debug("Failed to stamp functional role", exc_info=True)


def _reset_continuation_budget_state(run: SubagentRunRecord) -> None:
    """Reset goal-loop continuation boost state for a new run/step.

    The per-turn cap itself is installed by IterationBudget.before_agent on the
    first turn (CONTINUATION_TURN=False resets used=0 and resolves the cap).
    Chain reuse starts a new run on the same session, so boost slots must reset.
    """
    try:
        from runtime import StateKey, state_register_mem

        key = run.child_session_key
        state_register_mem.set_state(key, StateKey.CONTINUATION_BOOST_COUNT, 0)
        state_register_mem.set_state(key, StateKey.CONTINUATION_BOOST_TOTAL, 0)
        state_register_mem.set_state(key, StateKey.CONTINUATION_TURN, False)
    except Exception:  # noqa: BLE001 - budget publication must not block a spawn
        logger.debug("Failed to reset continuation budget state", exc_info=True)


class _RunWallClock:
    """One wall-clock budget shared by every turn a run makes.

    ``run_timeout_seconds`` bounds the RUN, not each model call: the goal loop
    may make ``goal_max_turns`` calls, and a per-call ``wait_for(timeout)``
    multiplied the advertised bound by the turn budget. ``remaining()`` returns
    the seconds left for the next call (``None`` when the budget is disabled by
    ``timeout_seconds <= 0``) and raises ``TimeoutError`` once it is spent, so
    the caller's normal timeout path finalizes the run as TIMEOUT.
    """

    def __init__(self, timeout_seconds: float) -> None:
        self.deadline = time.monotonic() + timeout_seconds if timeout_seconds > 0 else None

    def remaining(self) -> float | None:
        if self.deadline is None:
            return None
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining


async def _reset_child_attempt(run: SubagentRunRecord, child_agent: Any) -> None:
    """Prepare a clean retry after a rejected structured-output attempt.

    Closes the failed attempt's checkpointer, wipes the child's checkpoint
    thread (the failed turn may have saved the input state — replaying it would
    duplicate the HumanMessage), and releases the repetition-guard keys so the
    fresh attempt starts from zero. Best-effort: a cleanup failure must not
    block the retry.
    """
    child_checkpointer = getattr(child_agent, "checkpointer", None) if child_agent else None
    if child_checkpointer is not None:
        try:
            await child_checkpointer.aclose()
        except Exception:
            logger.debug("subagent retry: checkpointer close failed", exc_info=True)
    try:
        from agent.checkpointer.async_sqlite_checkpointer import delete_thread_history

        await delete_thread_history(run.child_session_key)
    except Exception:
        logger.debug("subagent retry: thread wipe failed", exc_info=True)
    try:
        # Same-module helper (the registry copy does not exist).
        release_child_session_state(run)
    except Exception:
        logger.debug("subagent retry: session state release failed", exc_info=True)


def release_child_session_state(run: SubagentRunRecord) -> None:
    """Drop the per-session state a child agent leaves in the mem register.

    Split out of :func:`_release_child_resources` because a run that is killed
    while INTERRUPTED (paused on HITL, possibly restored from disk after a
    restart) has no live child agent to release — but its OutputRepetitionGuard
    keys are still in the child's bucket and would leak once per run.
    """
    try:
        from agent.middlewares.output_repetition_guard.repetition_state import (
            SESSION_STATE_KEYS,
        )
        from runtime import state_register_mem

        for _key in SESSION_STATE_KEYS:
            state_register_mem.delete_state(run.child_session_key, _key)
        # Acceptance and current-task snapshots are run-scoped and must not
        # outlive the run — otherwise a reused child session would judge new
        # work against a stale checklist/task. The task clear is run_id-guarded.
        _clear_acceptance(run.child_session_key)
        _clear_current_task(run)
    except Exception:
        logger.exception(
            "Failed to release OutputRepetitionGuard state for session {}",
            run.child_session_key,
        )


async def _finalize_child_run(
    run: SubagentRunRecord,
    outcome: RunOutcome,
    result_text: str | None,
    handoff: dict | None = None,
    judge_result: Any | None = None,
) -> None:
    """Grace period (failures only), then complete the run and fire the hooks."""
    if outcome.status in (RunOutcomeStatus.ERROR, RunOutcomeStatus.TIMEOUT):
        from ..config import get_config

        grace = get_config().lifecycle_grace_period_seconds
        if grace > 0:
            # Give in-flight completion messages a chance to arrive before finalizing
            logger.info(
                "Lifecycle grace: waiting {:.1f}s before finalizing run {} ({})",
                grace,
                run.run_id,
                outcome.status.value,
            )
            await asyncio.sleep(grace)
            from ..registry import get_run as _get_run

            latest = _get_run(run.run_id)
            if latest and latest.execution.status == ExecutionStatus.TERMINAL:
                # Run was already completed (e.g. by a yield/settle callback) during grace period
                logger.info(
                    "Lifecycle grace: run {} completed during grace period, skipping finalize",
                    run.run_id,
                )
                try:
                    await fire_ended_hook(run)
                except Exception as e:
                    logger.debug("fire_ended_hook error for run {}: {}", run.run_id, e)
                return

    from ..registry.lifecycle import complete_subagent_run

    judge_verdict = None
    judge_feedback = None
    if judge_result is not None:
        judge_verdict = str(getattr(judge_result, "verdict", "") or "") or None
        judge_feedback = (
            str(getattr(judge_result, "feedback", "") or "")
            or str(getattr(judge_result, "reason", "") or "")
            or None
        )

    # Record the run's trajectory window in the JSON record (seq bounds; the
    # precise per-run isolation uses the run_id as the trajectory turn_id).
    try:
        end_seq = 0
        from runtime import hooks

        reader = hooks.resolve(hooks.READ_TRAJECTORY)
        if reader is not None:
            events = await reader(run.child_session_key, limit=10000)
            for event in events or []:
                if isinstance(event, dict) and str(event.get("turn_id") or "") == run.run_id:
                    end_seq = max(end_seq, int(event.get("seq") or 0))
        from ..registry import update_run as _update_run

        _update_run(
            run.run_id,
            evidence_start_seq=run.evidence_start_seq if run.evidence_start_seq is not None else 0,
            evidence_end_seq=end_seq,
        )
    except Exception:
        logger.debug("evidence window stamp skipped for run {}", run.run_id, exc_info=True)

    await complete_subagent_run(
        run.run_id,
        outcome,
        result_text,
        expected_generation=run.generation,
        handoff=handoff,
        judge_verdict=judge_verdict,
        judge_feedback=judge_feedback,
    )

    try:
        await fire_ended_hook(run)
    except Exception as e:
        logger.debug("fire_ended_hook error for run {}: {}", run.run_id, e)


def _subagent_log_extra(run: SubagentRunRecord) -> dict[str, str]:
    """Build the child's log extra: session identity plus advisory business ids."""
    extra: dict[str, str] = {
        "agent": "subagent",
        "parent_session_id": run.requester_session_key,
    }
    for key, value in (
        ("expert_id", run.expert_id),
        ("team_id", run.team_id),
        ("label", run.label),
    ):
        if value:
            extra[key] = value
    return extra


def _lookup_step_context(
    run: SubagentRunRecord,
) -> tuple[list[dict] | None, list[str] | None, list[str] | None]:
    """Resolve TaskFlow chain/boundary/criteria for a spawned step (fail-open)."""
    if not run.flow_id or not run.step_id:
        return None, None, None
    try:
        from agent.tools.taskflow.registry.store_sqlite import get_flow_sync

        flow = get_flow_sync(run.flow_id, run.requester_session_key)
        steps = ((flow or {}).get("state") or {}).get("steps") or []
        step = next(
            (
                item
                for item in steps
                if isinstance(item, dict) and str(item.get("step_id") or "") == run.step_id
            ),
            None,
        )
        if step is None:
            return None, None, None
        chain = [
            node for node in (step.get("expected_evidence_chain") or []) if isinstance(node, dict)
        ]
        allowed = [
            str(path).strip() for path in (step.get("allowed_paths") or []) if str(path).strip()
        ]
        raw_criteria = step.get("judge_criteria") or step.get("validation_criteria")
        criteria = [str(raw_criteria).strip()] if str(raw_criteria or "").strip() else None
        return chain or None, allowed or None, criteria
    except Exception:
        logger.debug(
            "CompletionJudge: TaskFlow context lookup failed for run {}",
            run.run_id,
            exc_info=True,
        )
        return None, None, None


def _first_turn_self_evident(result_text: str | None, verification: dict | None) -> bool:
    """True when the opening turn needs no judge: result + verified claims."""
    if not (result_text or "").strip() or not verification:
        return False
    if verification.get("hard_failures"):
        return False
    try:
        check_1 = (verification.get("checks") or {}).get("1_evidence_match")
    except AttributeError:
        return False
    return bool(check_1)


def _resolve_child_strategy(
    run: SubagentRunRecord,
    model_profile: dict[str, str] | None,
    model_tier: str | None,
    output_schema: dict | None,
) -> tuple[tuple[str, str], int, Any, bool]:
    """Resolve the child's model capability level, strategy and chain forcing."""
    from .. import model_caps

    identity = _child_model_identity(model_profile, run.functional_role, model_tier, run.role)
    # A model that already degraded starts at its learned level, so a later
    # subagent never pays for the same rejected request again. The level is
    # resolved for EVERY spawn, schema or not: the label's STRUCTURED aspect
    # only matters to schema-bound children, but its THINKING aspect applies
    # to all of them — deepseek-flash's reasoning mode rejects a multi-turn
    # conversation once the first turn's reasoning_content must be passed
    # back, and a plain (no output_schema) child has no structured request
    # for the ladder to ride on, so without this it simply dies mid-run.
    strategy_level = model_caps.get_level(*identity)
    forced_chain_level = bool(run.chain_id and output_schema is not None and strategy_level < 1)
    if forced_chain_level:
        # Chained schema steps use json_object mode (level 1) so history never
        # carries a previous step's random structured-output tool_call name.
        strategy_level = 1
    strategy = model_caps.strategy_for(strategy_level)
    if strategy_level:
        logger.info(
            "Subagent model caps: {} starts at level {} ({})",
            "/".join(identity),
            strategy_level,
            strategy.label,
        )

    return identity, strategy_level, strategy, forced_chain_level


async def _collect_fork_context(run: SubagentRunRecord) -> list:
    """Copy fork checkpoint messages and private plan notes for a branch child."""
    inherited_messages: list = []
    if run.fork_from_session_key:
        try:
            from agent.tools.taskflow.tools._fork_snapshot import (
                get_branch_fork_messages,
            )

            inherited_messages = await get_branch_fork_messages(run.fork_from_session_key)
        except Exception:
            logger.debug("fork checkpoint copy skipped for run {}", run.run_id, exc_info=True)
        # Each branch child gets an independent copy of the parent's
        # private plan notes; sibling branches never share later edits.
        try:
            import shutil

            from agent.tools.plan_notes.path import plan_notes_dir

            parent_notes = plan_notes_dir(run.fork_from_session_key)
            child_notes = plan_notes_dir(run.child_session_key)
            if parent_notes.is_dir() and not child_notes.exists():
                shutil.copytree(parent_notes, child_notes)
                logger.debug("Forked notes dir: {} → {}", parent_notes, child_notes)
        except Exception:  # noqa: BLE001 - fail-open: fork without notes
            logger.debug("Fork notes copy skipped for run {}", run.run_id, exc_info=True)

    return inherited_messages


def _assemble_child_messages(
    run: SubagentRunRecord, user_message: str, inherited_messages: list
) -> list:
    """Build the child's initial message list with role-switch and task anchors."""
    from langchain_core.messages import HumanMessage

    # The role-switch message is a control signal: internal and
    # filtered out of compression summaries; run_mode also lets the
    # serializer collapse cross-mode tool noise.
    # origin=user makes the task summarize as `[User]` (2000 chars)
    # instead of `[System notice]` (500 chars) when history is compacted;
    # subagent_task marks it as the task anchor that compression
    # re-injects after summarizing away earlier history.
    messages = [
        *inherited_messages,
        HumanMessage(
            content=f"[Mode: {run.functional_role.value.upper()}]",
            metadata={
                "origin": "internal",
                "internal": True,
                "provenance": "role_switch",
                "run_mode": run.functional_role.value,
            },
        ),
        HumanMessage(
            content=user_message,
            metadata={
                "origin": "user",
                "subagent_task": True,
                "task_run_id": str(run.run_id or ""),
                "task_flow_id": str(run.flow_id or ""),
                "task_step_id": str(run.step_id or ""),
            },
        ),
    ]

    return messages


def _extract_and_validate_result(
    run: SubagentRunRecord,
    result_text: str | None,
    output_schema: dict | None,
    strategy: Any,
    outcome: RunOutcome,
) -> tuple[str | None, dict | None, RunOutcome]:
    """Extract handoff JSON and validate structured output from the child answer."""
    # Extract the layer's handoff from the raw answer (JSON handoff
    # sub-object or legacy fenced block), then strip it from stored
    # result_text so TaskFlow resume validates pure business JSON.
    handoff = _extract_handoff_json(result_text)
    if result_text:
        from ..handoff_schema import (
            extract_handoff_from_parsed,
            inject_handoff_and_result_into_schema,
        )
        from ..structured_output import parse_structured_output

        merged_schema = inject_handoff_and_result_into_schema(output_schema)
        stripped_text = _strip_handoff_from_text(result_text)
        looks_json = isinstance(stripped_text, str) and stripped_text.lstrip().startswith("{")
        parsed: Any = None
        schema_error: str | None = None
        if output_schema is not None or looks_json:
            parsed, schema_error = parse_structured_output(result_text, merged_schema)
            if schema_error is not None and output_schema is not None:
                # Backward compatibility: accept a legacy business-only JSON
                # that predates the injected handoff.
                legacy_parsed, legacy_error = parse_structured_output(result_text, output_schema)
                if legacy_error is None and isinstance(legacy_parsed, dict):
                    parsed = legacy_parsed
                    schema_error = None
        if isinstance(parsed, dict):
            schema_handoff = extract_handoff_from_parsed(parsed)
            if schema_handoff:
                handoff = _normalise_handoff(schema_handoff)
            if isinstance(output_schema, dict):
                # Keep the stored result valid against the ORIGINAL step
                # schema (often additionalProperties:false): drop the
                # injected result wrapper fields the step did not declare.
                own_props = output_schema.get("properties")
                own_props = own_props if isinstance(own_props, dict) else {}
                for injected_field in ("status", "summary", "details", "errors", "next_steps"):
                    if injected_field not in own_props:
                        parsed.pop(injected_field, None)
            result_text = json.dumps(parsed, ensure_ascii=False, default=str)
        elif schema_error is not None:
            if output_schema is not None:
                if strategy.local_validation_fatal and outcome.status is RunOutcomeStatus.OK:
                    outcome = RunOutcome(
                        status=RunOutcomeStatus.ERROR,
                        error=(
                            f"Structured output validation failed: {schema_error}; "
                            f"got {result_text[:160]!r}"
                        ),
                    )
                else:
                    logger.warning(
                        "Structured output validation failed for run {}: {}",
                        run.run_id,
                        schema_error,
                    )
            else:
                logger.warning(
                    "Structured output validation failed for run {}: {}",
                    run.run_id,
                    schema_error,
                )

    return result_text, handoff, outcome


async def _rollback_spawn(
    child_session_key: str,
    run_id: str | None,
    attachments_dir: str | None,
    attachments_root_dir: str | None,
) -> None:
    """Clean up partial spawn state (attachments, session, registry) after a failed spawn.

    Performs three cleanup steps in order:
      1. Remove materialised attachment files from disk.
      2. Delete the child session entry.
      3. Remove the registry run record (if one was created) and fire stop hooks.

    Args:
        child_session_key: Session key of the failed child.
        run_id: Run identifier if registration succeeded before the failure.
        attachments_dir: Absolute path to the attachments directory (if created).
        attachments_root_dir: Root directory under which attachments live.
    """
    if attachments_dir:
        from ..registry.helpers import safe_remove_attachments_dir

        safe_remove_attachments_dir(attachments_dir, attachments_root_dir)

    await delete_subagent_session_for_cleanup(child_session_key)
    try:
        from agent.tools.taskflow.tools._fork_snapshot import clear_fork_snapshot

        clear_fork_snapshot(child_session_key)
    except Exception:  # noqa: BLE001 - cache cleanup is best-effort
        logger.debug("fork snapshot cleanup skipped for {}", child_session_key, exc_info=True)
    try:
        from agent.tools.plan_notes.path import remove_plan_notes_dir

        remove_plan_notes_dir(child_session_key)
    except Exception as e:  # noqa: BLE001 - notes cleanup is best-effort
        logger.debug("plan notes cleanup failed for {}: {}", child_session_key, e)

    if run_id:
        from ..registry import remove_run as _remove_run

        try:
            await _remove_run(run_id)
        except Exception as e:
            logger.debug("remove_run failed for run {}: {}", run_id, e)

        from ..hooks.base import fire_stop_hooks

        try:
            await fire_stop_hooks(
                SubagentRunRecord(
                    run_id=run_id,
                    child_session_key=child_session_key,
                    requester_session_key="",
                    task="",
                )
            )
        except Exception as e:
            logger.debug("fire_stop_hooks error for run {}: {}", run_id, e)
