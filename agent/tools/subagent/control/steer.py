"""Steer (redirect) a running sub-agent with new task or instructions.

Handles control-scope checks, self-steer prevention, abort-settle waiting,
suppress_announce_reason, and kill reconciliation before restart.
"""

import asyncio
import time
from loguru import logger

from config.features import SUBAGENT_INFRA
from ..types.registry import SubagentRunRecord, ExecutionStatus, RunOutcome, RunOutcomeStatus
from ..registry import (
    get_run,
    set_run,
    update_run,
    cancel_task,
    replace_run_after_steer,
    save_kill_reconciliation,
    mark_run_running,
)
from ..config import get_config
from .controller import can_control_run, is_self_steer

_last_steer_at: dict[str, float] = {}  # Rate-limit tracking per caller:child pair
# Max seconds to wait for task cancellation to settle
_ABORT_SETTLE_TIMEOUT = SUBAGENT_INFRA["steer_abort_settle_timeout"]


def prune_stale_steer_marks(max_age_s: float = 3600.0) -> int:
    """Drop steer rate-limit marks older than *max_age_s* (bounded growth).

    The key is ``caller:child``, not a run id, so no run-lifecycle cleanup
    reaches it; a long-lived process would otherwise keep one entry per pair it
    ever steered. The sweeper calls this on its periodic pass.
    """
    now = time.monotonic()
    stale = [key for key, stamp in _last_steer_at.items() if now - stamp > max_age_s]
    for key in stale:
        _last_steer_at.pop(key, None)
    return len(stale)


async def steer_subagent_run(
    run_id: str,
    new_task: str | None = None,
    new_instructions: str | None = None,
    caller_session_key: str | None = None,
) -> SubagentRunRecord | None:
    """Steer a running sub-agent by cancelling its current execution and restarting with new direction."""
    run = get_run(run_id)
    if run is None:
        logger.warning("steer_subagent_run: run {} not found", run_id)
        return None

    if run.execution.status not in (ExecutionStatus.RUNNING, ExecutionStatus.INTERRUPTED):
        logger.warning(
            "steer_subagent_run: run {} not steerable (status={})", run_id, run.execution.status
        )
        return None

    if caller_session_key:
        allowed, reason = can_control_run(run, caller_session_key)
        if not allowed:
            logger.warning("steer_subagent_run: control denied for run {}: {}", run_id, reason)
            return None

        if is_self_steer(run, caller_session_key):
            logger.warning("steer_subagent_run: self-steer rejected for run {}", run_id)
            return None

    config = get_config()
    now = time.monotonic()
    rate_key = f"{caller_session_key or 'sys'}:{run.child_session_key}"
    last_steer = _last_steer_at.get(rate_key, 0)
    if now - last_steer < config.steer_rate_limit_ms / 1000.0:
        logger.warning("steer_subagent_run: rate limited for key {}", rate_key)
        return None
    _last_steer_at[rate_key] = now

    save_kill_reconciliation(run_id)

    # Suppress announce/cleanup for the pre-steer generation BEFORE cancelling: the
    # cancelled generation's KILLED completion must not announce stale findings or
    # schedule cleanup that would reap the steered generation. Cleared below when the
    # restarted generation is dispatched (so its own completion announces normally).
    update_run(run_id, suppress_announce_reason="steer-restart")

    cancel_task(run_id)

    settled = await _abort_settle_wait(run_id, timeout=_ABORT_SETTLE_TIMEOUT)
    if not settled:
        logger.warning("steer_subagent_run: abort settle timed out for run {}", run_id)

    updated = replace_run_after_steer(run_id, new_task=new_task)
    if updated is None:
        logger.error("steer_subagent_run: replace_run_after_steer failed for {}", run_id)
        return run

    # Register the new generation with the terminal tracker so a late completion
    # callback from the cancelled generation is rejected as stale.
    from ..registry.terminal_gen import get_terminal_gen_tracker

    get_terminal_gen_tracker().register_expected(run_id, updated.generation)

    frozen_fallback = None
    if run.completion and run.completion.result_text:
        frozen_fallback = run.completion.result_text[:500]

    updated = updated.model_copy(
        update={
            "suppress_announce_reason": "steer-restart",  # Suppress announce for the pre-steer generation
        }
    )
    if new_task:
        updated = updated.model_copy(update={"task": new_task})
    if frozen_fallback:
        # Preserve the previous generation's output as context for the steered run
        from ..registry.memory import update as _memory_update

        _memory_update(
            updated.run_id,
            completion=updated.completion.model_copy(
                update={
                    "result_text": f"[FROZEN FALLBACK from previous generation]\n{frozen_fallback}",
                }
            ),
        )
        updated = get_run(updated.run_id) or updated

    set_run(updated)

    logger.info(
        "Steered subagent run {}: generation={}, accumulated_runtime_ms={:.0f}",
        run_id,
        updated.generation,
        updated.accumulated_runtime_ms,
    )

    steer_message = _build_steer_message(new_task, new_instructions, run)

    if frozen_fallback:
        steer_message += f"\n\n[Previous Output (for context)]\n{frozen_fallback}"

    from ..spawn.core import _build_child_agent
    from ..spawn.plan import resolve_role_model_profile
    from agent.tools import build_main_tools

    try:
        child_agent = await _build_child_agent(
            system_prompt=_build_steer_system_prompt(updated),
            tools=build_main_tools(),
            tool_allow=updated.inherited_tool_allow,
            tool_deny=updated.inherited_tool_deny,
            role=updated.role,
            functional_role=updated.functional_role,
            # A steered run keeps the requester's per-role model choice; without
            # this the rebuild would silently fall back to the role tier.
            model_profile=resolve_role_model_profile(updated.spawned_by, updated.functional_role),
        )
    except Exception as e:
        logger.exception("Failed to rebuild child agent for steer {}: {}", run_id, e)
        return updated

    restarted = updated.model_copy(
        update={
            "execution": updated.execution.model_copy(
                update={
                    # Enter the SUBAGENT lane as PENDING; the lane wrapper stamps
                    # RUNNING/started_at once a slot is held (steer may queue).
                    "status": ExecutionStatus.PENDING,
                    "started_at": None,
                }
            ),
            "pause_reason": None,
            "suppress_announce_reason": None,
        }
    )
    set_run(restarted)

    timeout_seconds = config.run_timeout_seconds
    bg_task = asyncio.create_task(
        _execute_steered_subagent_with_lane(
            run=restarted,
            child_agent=child_agent,
            steer_message=steer_message,
            timeout_seconds=timeout_seconds,
        )
    )

    from ..registry import register_task as _register_task

    _register_task(run_id, bg_task)

    return restarted


async def _abort_settle_wait(run_id: str, timeout: float = _ABORT_SETTLE_TIMEOUT) -> bool:
    """Wait for the current task to settle after cancellation, up to the given timeout."""
    from ..registry import get_task

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = get_task(run_id)
        if task is None or task.done():
            return True
        await asyncio.sleep(0.1)
    return False


async def _execute_steered_subagent_with_lane(
    run: SubagentRunRecord,
    child_agent,
    steer_message: str,
    timeout_seconds: float,
) -> None:
    """Wait for a SUBAGENT lane slot, promote PENDING → RUNNING, then run the steered sub-agent."""
    from runtime.lane import LaneType, lane_slot

    try:
        async with lane_slot(LaneType.SUBAGENT):
            current = get_run(run.run_id)
            if current is None or current.execution.status == ExecutionStatus.TERMINAL:
                return  # killed while waiting for a lane slot

            if current.execution.status == ExecutionStatus.PENDING:
                promoted = mark_run_running(run.run_id)
                if promoted is None:
                    return  # race: run disappeared between lookup and transition
                current = promoted

            await _execute_steered_subagent(
                run=current,
                child_agent=child_agent,
                steer_message=steer_message,
                timeout_seconds=timeout_seconds,
            )
    finally:
        # Early return / cancellation paths never reach _execute_steered_subagent's
        # own cleanup, so the task reference is released here exactly once.
        from ..registry import remove_task as _remove_task

        _remove_task(run.run_id)


async def _execute_steered_subagent(
    run: SubagentRunRecord,
    child_agent,
    steer_message: str,
    timeout_seconds: float,
) -> None:
    """Run the steered sub-agent to completion, handling timeout/cancel/error outcomes."""
    from langchain_core.messages import HumanMessage

    from ..spawn.lifecycle import _stamp_functional_role

    _stamp_functional_role(run)

    # Steer is a continuation of the same child run: keep the accumulated
    # per-turn iteration counter (and any boosted cap) instead of resetting it.
    try:
        from runtime import StateKey, state_register_mem

        state_register_mem.set_state(run.child_session_key, StateKey.CONTINUATION_TURN, True)
    except Exception:  # noqa: BLE001 - budget marking must not block a steer
        logger.debug("steer: failed to set continuation flag", exc_info=True)

    result_text: str | None = None
    outcome = RunOutcome(status=RunOutcomeStatus.OK)

    try:
        from pub.func import build_agent_config

        # run_timeout_seconds <= 0 means "no timeout" — only wrap in wait_for when a positive timeout is set.
        if timeout_seconds > 0:
            agent_result = await asyncio.wait_for(
                child_agent.ainvoke(
                    input={
                        "session_id": run.child_session_key,
                        "messages": [HumanMessage(content=steer_message)],
                    },
                    config=build_agent_config(session_id=run.child_session_key),
                ),
                timeout=timeout_seconds,
            )
        else:
            agent_result = await child_agent.ainvoke(
                input={
                    "session_id": run.child_session_key,
                    "messages": [HumanMessage(content=steer_message)],
                },
                config=build_agent_config(session_id=run.child_session_key),
            )

        if agent_result and "messages" in agent_result:
            last_msg = agent_result["messages"][-1] if agent_result["messages"] else None
            if last_msg and hasattr(last_msg, "content"):
                result_text = (
                    last_msg.content if isinstance(last_msg.content, str) else str(last_msg.content)
                )

    except TimeoutError:
        # CancelledError/TimeoutError bypass LLMRetryMiddleware's except
        # Exception; force-close the child's provider pool so the restart does
        # not reuse a stale keep-alive connection. Fail-open via the shared helper.
        from ..spawn.lifecycle import reset_child_provider_client

        await asyncio.shield(reset_child_provider_client(child_agent))
        outcome = RunOutcome(
            status=RunOutcomeStatus.TIMEOUT,
            error=f"Steered subagent timed out after {timeout_seconds}s",
        )
    except asyncio.CancelledError:
        from ..spawn.lifecycle import reset_child_provider_client

        await asyncio.shield(reset_child_provider_client(child_agent))
        outcome = RunOutcome(status=RunOutcomeStatus.KILLED, error="Steered subagent was killed")
    except Exception as e:
        outcome = RunOutcome(status=RunOutcomeStatus.ERROR, error=str(e))
    finally:
        from ..registry import remove_task

        remove_task(run.run_id)

        from ..registry.lifecycle import complete_subagent_run

        await complete_subagent_run(
            run.run_id, outcome, result_text, expected_generation=run.generation
        )


def _build_steer_message(
    new_task: str | None, new_instructions: str | None, original_run: SubagentRunRecord
) -> str:
    """Compose the human-readable steer message sent to the sub-agent."""
    parts = ["[STEER] Your task has been redirected by your parent agent.\n"]

    if new_task:
        parts.append(f"NEW TASK:\n{new_task}")
    else:
        parts.append(f"ORIGINAL TASK (unchanged):\n{original_run.task}")

    if new_instructions:
        parts.append(f"\nADDITIONAL INSTRUCTIONS:\n{new_instructions}")

    parts.append("\nPlease adjust your approach accordingly and continue.")
    return "\n\n".join(parts)


def _build_steer_system_prompt(run: SubagentRunRecord) -> str:
    """Build the system prompt for a steered sub-agent, including role and session context."""
    from ..types.capability import SubagentSessionRole

    base = (
        "You are a focused subagent working on a specific delegated task.\n"
        f"You were spawned by {run.requester_session_key}.\n"
        "Focus ONLY on the assigned task. Do not take proactive actions beyond your task scope.\n"
        "When done, report your results concisely and finish.\n"
    )

    if run.role == SubagentSessionRole.LEAF:
        # LEAF workers cannot spawn further sub-agents
        role_rules = (
            "\nYou are a LEAF worker — you CANNOT spawn further subagents.\n"
            "Execute your task directly and report back.\n"
        )
    elif run.role == SubagentSessionRole.ORCHESTRATOR:
        # ORCHESTRATOR workers can spawn, yield, and kill child sub-agents
        role_rules = (
            "\nYou are an ORCHESTRATOR — you MAY spawn further subagents using sessions_spawn.\n"
            "Use sessions_yield to wait for children to complete.\n"
            "Use sessions_kill to cancel subagents that are no longer needed.\n"
        )
    else:
        role_rules = ""

    context_section = ""
    if run.child_session_key:
        context_section = (
            f"\nSession context:\n"
            f"  Your session key: {run.child_session_key}\n"
            f"  Parent session key: {run.requester_session_key}\n"
            f"  Depth: {run.depth}\n"
            f"  Generation: {run.generation}\n"
        )

    return base + role_rules + context_section
