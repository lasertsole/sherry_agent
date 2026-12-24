"""Run lifecycle: load gate, lane execution, goal loop, cleanup and finalization.

This is everything that happens AFTER a spawn has been accepted: the deferred
dispatch waits out the host-load gate, takes a SUBAGENT lane slot, promotes the
run PENDING → RUNNING, drives the child agent (with the optional goal loop), and
always releases/finalizes the run — on success, timeout, cancellation or error.

The collaborators the facade (``spawn.core``) re-exports are passed in through
:class:`ExecutionSeams`: the test-suite monkeypatches them on ``spawn.core`` and
expects the run to pick the replacement up, so the bundle is rebuilt from the
facade's module globals at every entry. A direct call (``seams=None``) uses this
module's own functions.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from loguru import logger

from config.features import LANE_SYSTEM
from runtime.session.turn_scope import drop_turn_seq, turn_scope
from ..hooks.progress import fire_ended_hook, fire_progress_hook
from ..output_caps import resolve_subagent_output_caps
from ..registry import get_run, mark_run_running, remove_task, set_run_durable, update_run
from ..session.cleanup import delete_subagent_session_for_cleanup
from ..types.registry import (
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)
from .child_agent_factory import (
    _bind_child_run_context,
    _build_child_agent,
    _child_model_identity,
    _effective_child_deny,
    _is_structured_output_rejection,
)
from .handoff import (
    _extract_handoff_json,
    _extract_result_text,
    _normalise_handoff,
    _strip_handoff_from_text,
    build_fallback_handoff,
)
from .ptc_prefill import _try_ptc_prefill

# Acceptance checklist extracted from the task at spawn time. Stored in the
# child's state bucket so the completion judge can compare the work against the
# original task's normative clauses, and so a drift correction can quote them.
# Cleared when the child's session state is released (done/failure/timeout/kill).
_ACCEPTANCE_KEY = "subagent_task_acceptance"


def _extract_acceptance(task_text: str) -> list[str]:
    """Normative clauses from the task, capped for judge/correction prompts."""
    try:
        from agent.tools.taskflow.checklist_extractor import extract_acceptance_checklist

        return extract_acceptance_checklist(task_text)[:8]
    except Exception:  # noqa: BLE001 - acceptance is advisory, never block a spawn
        logger.debug("acceptance extraction failed", exc_info=True)
        return []


def _store_acceptance(child_session_key: str, task_text: str) -> list[str]:
    """Dual-write the task's acceptance clauses into the child's state bucket."""
    acceptance = _extract_acceptance(task_text)
    if not acceptance:
        return []
    try:
        from runtime import state_register_db, state_register_mem

        state_register_mem.set_state(child_session_key, _ACCEPTANCE_KEY, acceptance)
        state_register_db.set_state(child_session_key, _ACCEPTANCE_KEY, acceptance)
    except Exception:  # noqa: BLE001 - advisory state, never block a spawn
        logger.debug("acceptance persistence failed", exc_info=True)
    return acceptance


def _clear_acceptance(child_session_key: str) -> None:
    from runtime import state_register_db, state_register_mem

    state_register_mem.delete_state(child_session_key, _ACCEPTANCE_KEY)
    state_register_db.delete_state(child_session_key, _ACCEPTANCE_KEY)


def _read_acceptance(child_session_key: str) -> list[str]:
    from runtime import state_register_mem

    value = state_register_mem.get_state(child_session_key, _ACCEPTANCE_KEY, []) or []
    return list(value) if isinstance(value, list) else []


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


async def reset_child_provider_client(child_agent: Any) -> None:
    """Force-close a child's provider HTTP client pool after timeout/cancel.

    ``asyncio.wait_for`` raises TimeoutError / CancelledError, both of which
    bypass ``LLMRetryMiddleware``'s ``except Exception`` — so the middleware's
    ``reset_async_client()`` never fires on those paths and a stale keep-alive
    connection can stay in the pool. The goal loop reuses the same child agent
    across continuation turns, so the bad connection survives to the end of the
    run. Closing it here lets the next turn start on a fresh pool.

    Fail-open with a debug log (matching ``_refresh_provider_client``): a model
    without ``_sherry_model``/``reset_async_client``, or a failed rebuild, never
    changes the timeout/kill outcome.
    """
    try:
        model = getattr(child_agent, "_sherry_model", None)
        reset = getattr(model, "reset_async_client", None)
        if not callable(reset):
            logger.debug("child provider client reset skipped: no resettable model")
            return
        refreshed = await cast(Awaitable[Any], reset())
        if refreshed:
            logger.warning(
                "Child timeout/cancel: rebuilt the provider HTTP client on a fresh connection"
            )
        else:
            logger.debug("child provider client rebuild returned no-op")
    except Exception:  # noqa: BLE001 - fail-open boundary of cleanup
        logger.debug("child provider client reset failed (fail-open)", exc_info=True)


# Fallback when the judge flags drift but omits its own correction text.
_DRIFT_CORRECTION_PROMPT = """[SYSTEM DIRECTIVE: TASK DRIFT DETECTED]

Your recent work appears to have drifted from the original task. Re-read the task:

Original task: {task}
Acceptance criteria:
{acceptance}

Refocus on the original task. Do not continue the current line of work unless it \
directly serves the original goal.
"""

_MAX_DRIFT_CORRECTIONS = 3


@dataclass(frozen=True)
class ExecutionSeams:
    """The execution loop's collaborators, resolved by the facade per call.

    ``spawn.core`` keeps the historical single-module surface the tests drive
    (they monkeypatch ``_build_child_agent`` / ``_execute_subagent`` /
    ``_finalize_child_run`` THERE), so the facade hands a bundle built from its
    own module globals to every entry point. Production callers pass nothing
    and this module's own functions are used.
    """

    execute_subagent: Callable[..., Awaitable[None]]
    build_child_agent: Callable[..., Awaitable[Any]]
    try_ptc_prefill: Callable[..., Awaitable[tuple[dict[str, Any] | None, str | None]]]
    bind_child_run_context: Callable[[SubagentRunRecord], RunnableConfig]
    run_goal_loop: Callable[..., Awaitable[tuple[str | None, RunOutcome | None, Any]]]
    release_child_resources: Callable[..., Awaitable[None]]
    finalize_child_run: Callable[..., Awaitable[None]]


def default_seams() -> ExecutionSeams:
    """The bundle used when no facade supplied its (patchable) replacements."""
    return ExecutionSeams(
        execute_subagent=_execute_subagent,
        build_child_agent=_build_child_agent,
        try_ptc_prefill=_try_ptc_prefill,
        bind_child_run_context=_bind_child_run_context,
        run_goal_loop=_run_goal_loop,
        release_child_resources=_release_child_resources,
        finalize_child_run=_finalize_child_run,
    )


#: Runs already notified about a deferred dispatch. Module-level on purpose: the
#: registry record has no generic metadata slot, and the throttle only has to
#: survive this process. Cleaned when the run leaves the lane wrapper.
_load_warned_runs: set[str] = set()


def _is_run_killed(run: SubagentRunRecord) -> bool:
    """Whether a deferred dispatch should stop waiting.

    A PENDING run that is killed does NOT become TERMINAL (the kill path only
    records ``kill_reconciliation``), so checking the status alone would keep
    waiting for a run nobody will ever execute.
    """
    return run.execution.status == ExecutionStatus.TERMINAL or run.kill_reconciliation is not None


def _fail_run_load_timeout(run: SubagentRunRecord, gate: Any) -> None:
    """Terminalize a dispatch the load gate never let through.

    MUST terminalize, not merely return: an abandoned PENDING run is an orphan,
    and the sweeper's orphan recovery would re-dispatch it → another deferral →
    a loop. ``ended_reason`` comes from the outcome status (``timeout``), and the
    load-specific detail rides the outcome's error text.
    """
    from ..registry.run_manager import complete_run

    complete_run(
        run.run_id,
        RunOutcome(
            status=RunOutcomeStatus.TIMEOUT,
            error=(
                f"load_timeout: host load stayed above the gate for more than "
                f"{LANE_SYSTEM['load_gate_max_defer_s']:.0f}s "
                f"(cpu {gate.cpu:.0f}%, ram {gate.ram:.0f}%)"
            ),
        ),
    )
    logger.warning(
        "subagent run {} terminalized: deferred by the load gate past the budget", run.run_id
    )


async def _notify_load_warning(run: SubagentRunRecord, gate: Any) -> None:
    """Push the ``load_warning`` frame for this run ONCE (best effort)."""
    if run.run_id in _load_warned_runs:
        return
    _load_warned_runs.add(run.run_id)
    try:
        from runtime import hooks

        broadcast_to_session = hooks.resolve(hooks.WS_PUSH)
        if broadcast_to_session is None:
            # Compatibility fallback for a process without the server assembly
            # (unit tests patch this module-level function directly).
            from runtime.session.ws_push import broadcast_to_session

        frame = {
            "event": "load_warning",
            "session_id": run.requester_session_key,
            "content": {
                "cpu": round(gate.cpu, 1),
                "ram": round(gate.ram, 1),
                "run_id": run.run_id,
            },
        }
        await broadcast_to_session(run.requester_session_key, frame)
    except Exception as e:  # noqa: BLE001 — a notice must never block the wait
        logger.warning("Failed to push load_warning for run {}: {}", run.run_id, e)


async def _wait_for_load_gate(run: SubagentRunRecord) -> bool:
    """Wait out a stop verdict BEFORE taking a lane slot. False = give up.

    Placed in front of ``lane_slot`` on purpose: a deferred dispatch must not
    consume a slot it will not use. The wait reads the process-wide snapshot
    (no per-run sampling), backs off ``load_gate_retry_s`` at a time, and gives
    up either when the run is killed or when the deferral budget is spent (the
    run is then terminalized — see :func:`_fail_run_load_timeout`).
    """
    if not LANE_SYSTEM["load_gate_enabled"]:
        return True  # shipped-off: byte-for-byte the old behavior, no sampling

    from agent.tools.pub_base.load_gate import get_load_gate

    defer_started = time.monotonic()
    while True:
        gate = await get_load_gate()
        if not gate.stop:
            return True
        elapsed = time.monotonic() - defer_started
        budget = float(LANE_SYSTEM["load_gate_max_defer_s"])
        if elapsed >= budget:
            _fail_run_load_timeout(run, gate)
            return False
        logger.info(
            "subagent run {} deferred by the load gate (cpu={:.0f}% ram={:.0f}%)",
            run.run_id,
            gate.cpu,
            gate.ram,
        )
        await _notify_load_warning(run, gate)
        # Never sleep past the budget: a short max_defer must be observed on time.
        await asyncio.sleep(min(float(LANE_SYSTEM["load_gate_retry_s"]), budget - elapsed))
        current = get_run(run.run_id)
        if current is None or _is_run_killed(current):
            logger.info("subagent run {} killed while deferred by the load gate", run.run_id)
            return False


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
    *,
    seams: ExecutionSeams | None = None,
) -> None:
    """Wait for a SUBAGENT lane slot, promote PENDING → RUNNING inside it, then execute.

    The lane queues over-limit runs instead of rejecting them: a spawn that
    already passed per-parent admission always proceeds, waiting here while all
    slots are busy. ``started_at`` is stamped only once the slot is held, so
    queue wait time is never counted as run time.
    """
    from runtime.lane import LaneType, lane_slot

    seams = seams or default_seams()
    try:
        # The environment gate runs FIRST: a deferred dispatch holds no slot.
        if not await _wait_for_load_gate(run):
            return
        logger.debug("subagent run {} waiting for a SUBAGENT lane slot", run.run_id)
        async with lane_slot(LaneType.SUBAGENT):
            current = get_run(run.run_id)
            if current is None or current.execution.status == ExecutionStatus.TERMINAL:
                logger.info("subagent run {} killed while waiting for a lane slot", run.run_id)
                return  # killed while waiting for a lane slot

            if current.execution.status == ExecutionStatus.PENDING:
                promoted = mark_run_running(run.run_id)
                if promoted is None:
                    logger.warning("subagent run {} vanished before PENDING -> RUNNING", run.run_id)
                    return  # race: run disappeared between lookup and transition
                current = promoted
                logger.info("subagent run {} PENDING -> RUNNING inside its lane slot", run.run_id)

            await seams.execute_subagent(
                run=current,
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
            )
    finally:
        # Early return / cancellation paths never reach _execute_subagent's own
        # cleanup, so the task reference is released here exactly once.
        _load_warned_runs.discard(run.run_id)
        remove_task(run.run_id)


#: Bound on the durable ``sessions_messages`` fallback: enough to show a child's
#: last verification steps without bloating every registry row.
_TRANSCRIPT_TAIL_MAX_MESSAGES = 30
_TRANSCRIPT_MESSAGE_MAX_CHARS = 8_000
_TRANSCRIPT_TAIL_MAX_CHARS = 120_000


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
        # Acceptance is task-scoped and must not outlive the run — otherwise a
        # reused child session would judge new work against a stale checklist.
        _clear_acceptance(run.child_session_key)
    except Exception:
        logger.exception(
            "Failed to release OutputRepetitionGuard state for session {}",
            run.child_session_key,
        )


async def _capture_child_transcript(run: SubagentRunRecord, child_agent: Any) -> None:
    """Persist a bounded transcript tail BEFORE the checkpoint is closed/pruned.

    ``sessions_messages`` was designed to read the child's checkpoint, but the
    checkpoint can be pruned, deleted by cleanup, or live in a different
    checkpointer database (the eval sandbox is one such case). Capture the last
    messages into the run record so the fallback survives either outcome. Fail
    open: a read failure must never change the run's outcome.
    """
    if child_agent is None:
        return
    try:
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from pub.func import build_agent_config

        snapshot = await asyncio.wait_for(
            child_agent.aget_state(config=build_agent_config(run.child_session_key)),
            timeout=5.0,
        )
        messages = list((snapshot.values or {}).get("messages", []))
    except Exception:  # noqa: BLE001 - diagnostics only
        logger.debug("child transcript capture skipped for {}", run.run_id, exc_info=True)
        return

    tail: list[dict[str, Any]] = []
    total = 0
    for message in reversed(messages[-_TRANSCRIPT_TAIL_MAX_MESSAGES:]):
        try:
            raw = str(getattr(message, "content", "") or "")
        except Exception:  # noqa: BLE001 - a malformed message is skipped
            continue
        text = raw[:_TRANSCRIPT_MESSAGE_MAX_CHARS]
        if total + len(text) > _TRANSCRIPT_TAIL_MAX_CHARS:
            break
        item: dict[str, Any] = {
            "type": str(getattr(message, "type", "") or ""),
            "content": text,
        }
        name = getattr(message, "name", None)
        if isinstance(name, str) and name:
            item["name"] = name
        if isinstance(message, AIMessage):
            calls = []
            for call in getattr(message, "tool_calls", None) or []:
                if not isinstance(call, dict):
                    continue
                args = call.get("args")
                if isinstance(args, str | int | float | bool) or args is None:
                    stored_args: Any = args
                else:
                    try:
                        encoded = json.dumps(args, ensure_ascii=False, default=str)
                    except (TypeError, ValueError):
                        encoded = ""
                    stored_args = args if encoded and len(encoded) <= 1000 else encoded[:1000]
                calls.append(
                    {
                        "name": str(call.get("name") or ""),
                        "args": stored_args,
                        "id": str(call.get("id") or ""),
                    }
                )
            if calls:
                item["tool_calls"] = calls
        elif isinstance(message, ToolMessage):
            item["tool_call_id"] = str(getattr(message, "tool_call_id", "") or "")
        elif isinstance(message, HumanMessage):
            item["role"] = "user"
        tail.append(item)
        total += len(text)
    tail.reverse()
    if not tail:
        return
    try:
        # Merge into the CURRENT record: completion.result_text/handoff are
        # written later by the finalizer, and this run object may predate a
        # steer or a concurrent registry write.
        current = get_run(run.run_id) or run
        updated = update_run(
            run.run_id,
            completion=current.completion.model_copy(update={"transcript_tail": tail}),
        )
        if updated is not None:
            # Durable immediately: the caller may be a hard-killed eval worker,
            # and the tool must still see this tail after the process is gone.
            set_run_durable(updated)
    except Exception:  # noqa: BLE001 - diagnostics only
        logger.debug("child transcript persist skipped for {}", run.run_id, exc_info=True)


async def _release_child_resources(run: SubagentRunRecord, child_agent: Any) -> None:
    """Close the child's checkpointer and drop its per-session state.

    Always runs, even on cancellation: every spawn opens an aiosqlite
    checkpointer and writes repetition-guard keys under the child's session
    bucket, and nothing else would release them.
    """
    child_checkpointer = getattr(child_agent, "checkpointer", None)
    # Capture BEFORE closing/pruning: this is the only point where the child's
    # in-memory state and checkpointer are both still useful.
    await _capture_child_transcript(run, child_agent)
    if child_checkpointer is not None:
        # Keep this child thread to one readable top-level checkpoint (plus its
        # writes). The child is no longer running here; tools/model namespaces
        # are safe to drop, while the latest top-level row is what
        # sessions_messages reads after a timeout/kill. A linear-chain run
        # shares its thread with the next step, so its checkpoints are pruned
        # by chain cleanup instead of per-run release.
        cleaner = (
            None
            if run.chain_position is not None
            else getattr(child_checkpointer, "aclean_thread_checkpoints", None)
        )
        if callable(cleaner):
            try:
                from pub.func import rand_str_to_int

                await cast(Awaitable[Any], cleaner(str(rand_str_to_int(run.child_session_key))))
            except Exception:
                logger.warning(
                    "Failed to prune child checkpoints for {}",
                    run.run_id,
                    exc_info=True,
                )
        try:
            await child_checkpointer.aclose()
        except Exception:
            logger.exception("Failed to close child checkpointer for {}", run.run_id)

    # Release this child's per-session OutputRepetitionGuard state. The guard
    # writes its top-level keys (output_repetition_history, ..._halted, etc.)
    # into ``state_register_mem`` under the child's unique session key. If we
    # left them behind they would accumulate in memory each time a subagent
    # is spawned and destroyed. ``clear_session`` is deliberately NOT used
    # here: it would wipe the entire session bucket and clobber the other
    # middlewares' top-level state (heartbeat_killed, summarization, tool
    # guardrails, iteration budget, ...). We delete exactly the 6 keys this
    # middleware owns, scoped to the child's own bucket via ``delete_state``.
    release_child_session_state(run)
    _clear_step_output_schema(run.child_session_key)

    remove_task(run.run_id)

    try:
        await fire_progress_hook(run, "execution completed")
    except Exception as e:
        logger.debug("fire_progress_hook error for run {}: {}", run.run_id, e)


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
    seams: ExecutionSeams | None = None,
) -> None:
    """Run a sub-agent under its OWN log scope (see :func:`_execute_subagent_scoped`).

    The child runs in an asyncio task that inherits whatever ``contextualize``
    scope the parent turn opened, so this wrapper rebinds the child's identity:
    its log lines carry the child session key and a fresh turn id, never the
    parent's, and one subagent run is greppable on its own key.

    ``turn_scope`` (not a bare ``contextualize``) is used so the ledger's
    ``current_turn_id`` contextvar is rebound too — otherwise a child event
    recorded inside this task would land on the CHILD session with the PARENT
    turn id, or be dropped entirely when the parent has no scope (e.g. a
    channel turn). ``parent_session_id`` is the join key back to the requester,
    so no child-key format change (and no checkpoint/registry migration) is
    needed. The child's sequence counter is dropped in ``finally`` to avoid a
    per-child leak (``turn_end_event`` never runs for a subagent turn).
    """
    # One run = one trajectory turn; using run_id lets the judge isolate this
    # step's tool calls even when a chain session holds several runs.
    child_turn_id = run.run_id
    try:
        with turn_scope(child_turn_id, run.child_session_key):
            with logger.contextualize(**_subagent_log_extra(run)):
                await _execute_subagent_scoped(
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
                    seams=seams,
                )
    finally:
        drop_turn_seq(child_turn_id)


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


async def _verification_for_run(
    run: SubagentRunRecord,
    handoff: dict | None,
    chain: list[dict] | None,
    allowed: list[str] | None,
) -> dict | None:
    """Run the four deterministic checks when fact_check is enabled."""
    from config.features import COMPLETION_JUDGE

    if not COMPLETION_JUDGE["fact_check"]:
        return None
    try:
        from agent.tools.taskflow.evidence_collector import verify_step_evidence
        from runtime.session.project_dir import resolve_project_dir

        root = resolve_project_dir(run.child_session_key, run.spawned_cwd)
        if getattr(run, "chain_id", None):
            return await verify_step_evidence(
                handoff,
                chain,
                allowed,
                run.child_session_key,
                root,
                turn_id=run.run_id,
            )
        return await verify_step_evidence(
            handoff,
            chain,
            allowed,
            run.child_session_key,
            root,
        )
    except Exception:
        logger.debug(
            "CompletionJudge: verification failed open for run {}",
            run.run_id,
            exc_info=True,
        )
        return None


async def _run_goal_loop(
    run: SubagentRunRecord,
    user_message: str,
    result_text: str | None,
    invoke: Any,
    goal_max_turns: int,
) -> tuple[str | None, RunOutcome | None, Any]:
    """Review each turn until DONE/FAILED or the goal-loop budget is spent.

    The judge consumes handoff fact checks plus step criteria. FAILED is a
    deterministic contradiction and is returned immediately for TaskFlow resume
    to retry; CONTINUE/DRIFTED inject a follow-up turn. Continuation turns set
    CONTINUATION_TURN so the child's per-turn counter is not reset, and may
    receive a decreasing continuation boost up to 1.5x the original cap.
    """
    from agent.middlewares.iteration_budget.core import try_continuation_boost
    from runtime import StateKey, state_register_mem
    from .completion_judge import CompletionJudgeResult, CompletionVerdict, judge_completion

    turns_used = 1
    drift_count = 0
    judge_result: Any = None
    acceptance = _read_acceptance(run.child_session_key)
    chain, allowed, criteria = _lookup_step_context(run)
    key = run.child_session_key
    original_cap = state_register_mem.get_state(key, StateKey.ITERATION_BUDGET, 0)
    if not isinstance(original_cap, int) or original_cap <= 0:
        original_cap = 0
    prev_result_text: str | None = None

    def _prepare_continuation() -> RunOutcome | None:
        """Apply boost/exhaustion check and mark the next turn as continuation."""
        if original_cap > 0:
            new_cap = try_continuation_boost(key, original_cap, result_text, prev_result_text)
            if new_cap is not None:
                logger.info("Goal loop continued with boosted per-turn cap={}", new_cap)
            else:
                used = state_register_mem.get_state(key, StateKey.ITERATION_BUDGET_USED, 0) or 0
                current_cap = state_register_mem.get_state(
                    key, StateKey.ITERATION_BUDGET, original_cap
                )
                if not isinstance(current_cap, int) or current_cap <= 0:
                    current_cap = original_cap
                try:
                    used_int = int(used)
                except (TypeError, ValueError):
                    used_int = 0
                if used_int >= current_cap:
                    return RunOutcome(
                        status=RunOutcomeStatus.BUDGET_EXHAUSTED,
                        error="goal_loop_budget_exhausted_no_boost",
                    )
        # before_agent consumes this flag: keep ITERATION_BUDGET_USED (and any
        # boosted ITERATION_BUDGET) instead of resetting for the continuation.
        state_register_mem.set_state(key, StateKey.CONTINUATION_TURN, True)
        return None

    while True:
        handoff = _extract_handoff_json(result_text)
        verification = await _verification_for_run(run, handoff, chain, allowed)
        if turns_used == 1 and _first_turn_self_evident(result_text, verification):
            logger.debug(
                "CompletionJudge skipped for run {}: first turn carries verified evidence",
                run.run_id,
            )
            self_evident = CompletionJudgeResult(
                CompletionVerdict.DONE, "first turn self-evident", ""
            )
            return result_text, None, self_evident
        judge_result = await judge_completion(
            task_text=user_message,
            last_response=_strip_handoff_from_text(result_text) or "",
            max_chars=resolve_subagent_output_caps(run.max_output_tokens).judge_chars,
            verification=verification,
            criteria=criteria,
            acceptance=acceptance,
        )
        if judge_result.verdict in (CompletionVerdict.DONE, CompletionVerdict.FAILED):
            return result_text, None, judge_result
        if judge_result.verdict == CompletionVerdict.DRIFTED:
            drift_count += 1
            if drift_count >= _MAX_DRIFT_CORRECTIONS:
                logger.warning("Subagent {} drifted {} times", run.run_id, drift_count)
                return (
                    result_text,
                    RunOutcome(
                        status=RunOutcomeStatus.BUDGET_EXHAUSTED,
                        error=f"task_drift_{drift_count}_times",
                    ),
                    judge_result,
                )
            correction = judge_result.drift_correction.strip() or _DRIFT_CORRECTION_PROMPT.format(
                task=user_message,
                acceptance=(
                    "\n".join(f"{i + 1}. {a}" for i, a in enumerate(acceptance))
                    or "(none extracted)"
                ),
            )
            from langchain_core.messages import HumanMessage

            budget_outcome = _prepare_continuation()
            if budget_outcome is not None:
                return result_text, budget_outcome, judge_result
            prev_result_text = result_text
            agent_result = await invoke(
                [
                    HumanMessage(
                        content=correction,
                        metadata={"internal": True, "provenance": "drift_correction"},
                    )
                ]
            )
            result_text = _extract_result_text(agent_result, strip_handoff=False)
            turns_used += 1
            continue
        if turns_used >= goal_max_turns:
            return (
                result_text,
                RunOutcome(
                    status=RunOutcomeStatus.BUDGET_EXHAUSTED,
                    error="goal_loop_budget_exhausted",
                ),
                judge_result,
            )
        if not judge_result.continuation_prompt.strip():
            return result_text, None, judge_result
        from langchain_core.messages import HumanMessage

        budget_outcome = _prepare_continuation()
        if budget_outcome is not None:
            return result_text, budget_outcome, judge_result
        prev_result_text = result_text
        agent_result = await invoke([HumanMessage(content=judge_result.continuation_prompt)])
        result_text = _extract_result_text(agent_result, strip_handoff=False)
        turns_used += 1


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
) -> tuple[tuple[str, ...], int, Any, bool]:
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


async def _prepare_child_initial_context(
    run: SubagentRunRecord,
    user_message: str,
    seams: ExecutionSeams,
    tools: list | None,
    effective_deny: Any,
    output_schema: dict | None,
) -> tuple[dict | None, str, Any]:
    """Run PTC prefill, store acceptance, bind context; return (ptc_result, user_message, agent_config)."""
    # System-level PTC replay runs before any child agent is built. A hit
    # completes the step with zero LLM tokens; a miss falls through to React
    # with the completed prefix in its initial message.
    ptc_result, ptc_progress = await seams.try_ptc_prefill(
        run, tools, effective_deny, output_schema
    )
    if ptc_progress:
        user_message = f"{user_message}\n\n{ptc_progress}"

    # Persist the task's acceptance clauses before the first invoke so the
    # completion judge (and any drift correction) can compare later turns
    # against the original task, not against a compacted paraphrase.
    _store_acceptance(run.child_session_key, user_message)

    # Bind the child's session context BEFORE building the agent: the tool
    # assembly reads StateKey.REQUESTER_SESSION_KEY to inherit the root
    # session's full-access sandbox choice. Binding after the build (the old
    # order) left that key unset at stamp time, so every child command was
    # refused on hosts with no OS sandbox backend.
    agent_config = seams.bind_child_run_context(run)

    return ptc_result, user_message, agent_config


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
            },
        ),
    ]

    return messages


async def _run_completion_goal_loop(
    run: SubagentRunRecord,
    user_message: str,
    agent_result: Any,
    result_text: str | None,
    seams: ExecutionSeams,
    goal_max_turns: int,
    identity: tuple[str, ...],
    strategy_level: int,
    forced_chain_level: bool,
    output_schema: dict | None,
    outcome: RunOutcome,
    invoke: Any,
) -> tuple[str | None, RunOutcome, Any]:
    """Confirm the accepted strategy level and run the completion-judge goal loop."""
    from .. import model_caps

    judge_result: Any = None
    # The model accepted this rung: if get_level had decayed it, commit the
    # lower level now (a spawn at the persisted level is a no-op, so steady
    # use cannot pin a degradation forever).
    if output_schema is not None and not forced_chain_level:
        model_caps.confirm_level(*identity, strategy_level)

    # Extract the last substantive assistant text as the result text.
    # The last message in the returned state is frequently an AIMessage with
    # empty content (only tool_calls) or a ToolMessage — both carry tool output,
    # not the final answer. Walk backwards to the last assistant message that
    # contains real text, flattening multimodal content-block lists.
    result_text = _extract_result_text(agent_result, strip_handoff=False)

    # Goal loop: the completion judge reviews every turn; CONTINUE injects its
    # continuation prompt as the next human turn until DONE or the budget is
    # spent. Fail-open (judge errors => DONE) so it cannot trap the subagent.
    # The master switch is read HERE, at the funnel every execution path
    # passes through (spawn, steer, direct calls): disabled ends the loop
    # whatever budget the caller resolved.
    from config.features import COMPLETION_JUDGE as _CJ

    if not _CJ.get("enabled", True):
        if goal_max_turns > 1:
            logger.debug(
                "CompletionJudge disabled: run {} executes without a goal loop", run.run_id
            )
        goal_max_turns = 1
    if goal_max_turns > 1:
        result_text, budget_outcome, judge_result = await seams.run_goal_loop(
            run, user_message, result_text, invoke, goal_max_turns
        )
        if budget_outcome is not None:
            outcome = budget_outcome

    return result_text, outcome, judge_result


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


async def _classify_child_failure(
    run: SubagentRunRecord,
    e: BaseException,
    timeout_seconds: float,
    child_agent: Any,
) -> tuple[RunOutcome, dict | None]:
    """Map timeout / cancellation / error to (outcome, handoff), settling provider client."""
    outcome: RunOutcome
    handoff: dict | None = None
    if isinstance(e, TimeoutError):
        # shield keeps the client reset from being cancelled mid-teardown when
        # a timeout and an external cancel race; both paths share the fail-open
        # helper so a reset failure never changes the run outcome.
        await asyncio.shield(reset_child_provider_client(child_agent))
        outcome = RunOutcome(
            status=RunOutcomeStatus.TIMEOUT, error=f"Subagent timed out after {timeout_seconds}s"
        )
        if handoff is None:
            handoff = build_fallback_handoff(
                task=run.task,
                writable_dirs=run.writable_dirs,
                reason="timeout",
                interrupted=True,
            )
    elif isinstance(e, asyncio.CancelledError):
        await asyncio.shield(reset_child_provider_client(child_agent))
        outcome = RunOutcome(status=RunOutcomeStatus.KILLED, error="Subagent was killed")
        if handoff is None:
            handoff = build_fallback_handoff(
                task=run.task,
                writable_dirs=run.writable_dirs,
                reason="killed",
                interrupted=True,
            )
    else:
        logger.opt(exception=e).warning(
            "Subagent run {} crashed with {}: {}", run.run_id, type(e).__name__, e
        )
        outcome = RunOutcome(status=RunOutcomeStatus.ERROR, error=str(e))
        if handoff is None:
            handoff = build_fallback_handoff(
                task=run.task,
                writable_dirs=run.writable_dirs,
                reason=f"error: {str(e)[:160]}",
            )
    return outcome, handoff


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
    seams: ExecutionSeams | None = None,
) -> None:
    """Run a sub-agent to completion, handling timeouts, cancellation, and lifecycle cleanup.

    This is the main execution loop for a spawned sub-agent. It:
      1. Computes the effective tool deny-list from inherited policy + scope gaps.
      2. Builds a child LangGraph agent with filtered tools and role-appropriate LLM.
      3. Invokes the agent with the assembled messages under a wall-clock timeout.
      4. (goal loop) Reviews each turn with the completion judge; CONTINUE or
         DRIFTED injects guidance and runs another turn until DONE, deterministic
         FAILED, or the budget is spent. Runs for every spawn whose budget
         exceeds one turn.
      5. Validates structured output (if an output_schema was provided).
      6. On failure (timeout / kill / error), applies a configurable grace period
         to allow in-flight completion messages to arrive before finalizing.
      7. Always runs lifecycle cleanup (thread unbinding, task removal, run completion).

    Args:
        run: The registry record for this spawn.
        system_prompt: System prompt injected into the child agent.
        user_message: The initial human-message containing the task.
        tools: Tool list to make available; ``None`` falls back to :func:`build_main_tools`.
        timeout_seconds: Wall-clock timeout in seconds.
        model_override: LLM model name override for this child.
        output_schema: Optional JSON Schema for structured output validation.
        goal_max_turns: Goal-loop turn budget including the first turn.
    """
    seams = seams or default_seams()
    effective_deny = _effective_child_deny(run)
    _store_step_output_schema(run.child_session_key, output_schema)
    _stamp_functional_role(run)
    _reset_continuation_budget_state(run)

    # Optimistic default — overridden by the appropriate exception handler below
    result_text: str | None = None
    handoff: dict | None = None
    judge_result: Any = None
    outcome = RunOutcome(status=RunOutcomeStatus.OK)
    # Bound before the try so the cleanup below can always see it, even when
    # _build_child_agent itself raised (e.g. a missing required middleware).
    child_agent: Any = None

    from .. import model_caps

    identity, strategy_level, strategy, forced_chain_level = _resolve_child_strategy(
        run, model_profile, model_tier, output_schema
    )
    # ONE wall-clock budget for the whole run, retries included: degrading a
    # strategy must not multiply the advertised run timeout.
    budget = _RunWallClock(timeout_seconds)

    try:
        ptc_result, user_message, agent_config = await _prepare_child_initial_context(
            run, user_message, seams, tools, effective_deny, output_schema
        )
        if ptc_result is not None:
            result_text = ptc_result["output"]
            handoff = None
            outcome = RunOutcome(status=RunOutcomeStatus.OK)
            return

        while True:
            # Build the child LangGraph agent with scoped tools
            child_agent = await seams.build_child_agent(
                system_prompt=system_prompt,
                tools=tools,
                tool_allow=run.inherited_tool_allow,
                tool_deny=effective_deny,
                role=run.role,
                functional_role=run.functional_role,
                model_override=model_override,
                model_tier=model_tier,
                model_profile=model_profile,
                extra_tools=extra_tools,
                session_id=run.child_session_key,
                output_schema=output_schema,
                strategy_level=strategy_level,
                spawn_depth=run.depth,
            )

            # A reused chain thread may still carry the previous step's
            # structured_response in its checkpoint state: clear it before the
            # new step's invoke so LangChain never returns stale data.
            if run.generation > 0:
                try:
                    await child_agent.aupdate_state(agent_config, {"structured_response": None})
                except Exception:
                    logger.debug(
                        "clearing structured_response skipped for run {}", run.run_id, exc_info=True
                    )
            inherited_messages = await _collect_fork_context(run)
            messages = _assemble_child_messages(run, user_message, inherited_messages)

            # Invoke the child agent under the wall-clock timeout (0 disables it).
            # ``_invoke`` is reused by goal-loop continuation turns: the same
            # config keeps the same checkpoint thread, so a continuation extends
            # the SAME child conversation instead of starting a fresh one.
            async def _invoke(msgs: list) -> dict:
                payload = {"session_id": run.child_session_key, "messages": msgs}
                remaining = budget.remaining()
                if remaining is None:
                    return await child_agent.ainvoke(input=payload, config=agent_config)
                return await asyncio.wait_for(
                    child_agent.ainvoke(input=payload, config=agent_config),
                    timeout=remaining,
                )

            try:
                agent_result = await _invoke(messages)
            except Exception as exc:  # noqa: BLE001 - a rejection is classified below
                if strategy_level < model_caps.MAX_LEVEL and _is_structured_output_rejection(exc):
                    # Degrade ONE rung and retry from a clean conversation. The
                    # level is persisted, so the NEXT child on this model starts
                    # here instead of re-hitting the same 400.
                    strategy_level = model_caps.escalate(
                        *identity,
                        strategy_level + 1,
                        reason=f"{type(exc).__name__}: {exc}",
                    )
                    strategy = model_caps.strategy_for(strategy_level)
                    logger.warning(
                        "Subagent structured output rejected for {} ({}); retrying at level {} ({})",
                        run.run_id,
                        type(exc).__name__,
                        strategy_level,
                        strategy.label,
                    )
                    await _reset_child_attempt(run, child_agent)
                    child_agent = None
                    continue
                raise
            break

        result_text, outcome, judge_result = await _run_completion_goal_loop(
            run,
            user_message,
            agent_result,
            result_text,
            seams,
            goal_max_turns,
            identity,
            strategy_level,
            forced_chain_level,
            output_schema,
            outcome,
            _invoke,
        )
        result_text, handoff, outcome = _extract_and_validate_result(
            run, result_text, output_schema, strategy, outcome
        )
    except BaseException as e:
        if not isinstance(e, asyncio.CancelledError | Exception):
            raise
        outcome, handoff = await _classify_child_failure(run, e, timeout_seconds, child_agent)
    # --- Lifecycle cleanup (always runs, even on cancellation) ---
    finally:
        # A run that ended non-OK without emitting a parseable JSON handoff gets
        # a minimal handoff so the parent's continuation path always has a dict
        # to reason about instead of re-exploring a settled run. An OK run that
        # emitted only legacy prose keeps handoff=None (fail-open compatibility).
        if handoff is None and outcome.status is not RunOutcomeStatus.OK:
            handoff = build_fallback_handoff(
                task=run.task,
                writable_dirs=run.writable_dirs,
                reason=f"incomplete: {outcome.status.value}",
                interrupted=True,
            )
        await seams.release_child_resources(run, child_agent)
        await seams.finalize_child_run(run, outcome, result_text, handoff, judge_result)
        await _kill_descendants_after_failure(run, outcome)


async def _kill_descendants_after_failure(run: SubagentRunRecord, outcome: RunOutcome) -> None:
    """Cascade-kill descendants when this run did not end OK.

    A timed-out/killed/failed parent can never collect its children's results,
    and every live grandchild would keep a SUBAGENT lane slot. The run is
    already FINALIZED here, so this is advisory: a kill problem must never
    rewrite its outcome (per-run fail-open inside the cascade).
    """
    if outcome.status is RunOutcomeStatus.OK:
        return
    try:
        from ..control.kill import kill_descendants_of_run

        killed = await kill_descendants_of_run(run.run_id, f"parent {outcome.status.value}")
        if killed:
            logger.info(
                "Subagent run {} ended {}: cascade-killed {} descendant(s)",
                run.run_id,
                outcome.status.value,
                len(killed),
            )
    except Exception:
        logger.warning("Subagent cascade kill failed for run {}", run.run_id, exc_info=True)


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
