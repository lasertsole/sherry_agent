"""Runtime-injected subagent tools for the main agent.

These 8 tools expose the subagent system's LLM interfaces (``sessions_spawn``,
``sessions_yield``, ``sessions_send``, ``sessions_kill``, ``sessions_steer``,
``agents_list``, ``subagents_list``, ``sessions_messages``) so that ``session_id`` is injected at
**runtime** via LangGraph's ``InjectedState("session_id")`` instead of being
bound at build time.

Design notes
------------
* The main agent registers tools through ``_MAIN_TOOLS_BUILDERS`` with
  zero-argument builders (``Callable[[], BaseTool | list[BaseTool]]``). Each
  builder may be called by *different* sessions (main, and recursively spawned
  subagents), so ``session_id`` must be looked up on the fly per invocation
  rather than captured at build time. ``InjectedState("session_id")`` does
  exactly that.
* Every library internal import below is relative, keeping the package
  self-contained and acyclic at import time.
* These runtime tools are the *authoritative* set for the main agent; the
  build-time variants in ``sessions_spawn.py`` etc. remain available for
  programmatic/bind-time use.
"""

import time
from typing import Annotated, Literal

from langchain_core.tools import BaseTool, tool
from pydantic import Field

from agent.tools.pub_base import SessionId

from .yield_progress import (
    YIELD_PROGRESS_INTERVAL_S,
    describe_pending_children,
    publish_yield_progress,
)


def _session_key(session_id: str) -> str:
    """Build the canonical requester session key from the state session id.

    The state ``session_id`` is a bare main id for the main agent but the full
    ``agent:...:subagent:...`` key for a nested child. The shared resolver keeps
    child/swarm keys intact, so nested spawns look their parent up at the right
    depth and token attribution can walk to the root session.
    """
    from ..spawn.privilege import resolve_caller_session_key

    return resolve_caller_session_key(session_id)


@tool("sessions_spawn")
async def sessions_spawn_runtime_tool(
    task: str,
    session_id: SessionId = "",
    task_name: str | None = None,
    label: str | None = None,
    agent_id: str = "main",
    thinking: str | None = None,
    cleanup: Literal["delete", "keep"] = "delete",
    attachments: list[dict] | None = None,
    run_timeout_seconds: Annotated[
        float | None,
        Field(
            description="Wall-clock timeout for this subagent in seconds. "
            "Default 600 (10 min), min 600, max 7200 (2 h); a value outside that "
            "range is clamped to the nearest bound. Raise it for complex tasks "
            "(e.g. large codebase refactors) — the minimum already covers most."
        ),
    ] = None,
    functional_role: Annotated[
        str | None,
        Field(
            description="Runtime mode of the child: executor (full access: write "
            "+ run) or explore (read-only; write tools and PTC are refused by the "
            "runtime gate). Omit for the default executor. An executor may spawn "
            "executor or explore children; an explore child may only spawn explore."
        ),
    ] = None,
    isolation: Annotated[
        bool,
        Field(
            description="Run the child in a private git worktree (a COPY of the "
            "project) and merge its changed files back when it completes — use it "
            "when parallel subagents would edit overlapping files. Conflicts are "
            "reported, never silently overwritten. IGNORED when you are already "
            "inside an isolated worktree (the child reuses your tree), and refused "
            "with no project directory to copy."
        ),
    ] = False,
    output_schema: Annotated[
        dict | None,
        Field(
            description="Optional business JSON Schema constraining the subagent's "
            "FINAL output. The system merges it with the result/handoff envelope "
            "and enforces it through the provider's native structured output where "
            "supported, else a structured-output tool call. Use for tasks that "
            "must return specific machine-readable fields; omit for the standard "
            "result envelope."
        ),
    ] = None,
    approval_context: Annotated[
        dict | None,
        Field(
            description="Only after the user approves a child's [NEEDS_APPROVAL] "
            "bubble: {keyword, tool} (optionally args_hash) lets THIS spawn run "
            "that keyword once. Never a permanent allow."
        ),
    ] = None,
) -> str:
    """Spawn a subagent to execute a task in the background.

    The subagent runs independently; results are delivered on completion.
    Use for complex or time-consuming tasks that can run on their own.
    Pass run_timeout_seconds to raise the 10-minute default for long tasks.
    """
    from ..spawn import spawn_subagent_direct
    from ..spawn.plan import clamp_run_timeout_seconds
    from ..spawn.privilege import check_spawn_permission

    allowed, reason = check_spawn_permission(session_id)
    if not allowed:
        return f"Subagent spawn denied: status=forbidden, error={reason}"

    requester_session_key = _session_key(session_id)

    attach_dicts = attachments or None

    result = await spawn_subagent_direct(
        task=task,
        requester_session_key=requester_session_key,
        agent_id=agent_id,
        task_name=task_name,
        label=label,
        thinking=thinking,
        cleanup=cleanup,
        attachments=attach_dicts,
        expects_completion_message=True,
        run_timeout_seconds=clamp_run_timeout_seconds(run_timeout_seconds),
        functional_role_hint=functional_role,
        isolation=isolation,
        output_schema=output_schema,
        approval_context=approval_context,
    )

    parts = [f"Subagent spawned: status={result.status}"]
    if result.run_id:
        parts.append(f"run_id={result.run_id}")
    if result.child_session_key:
        parts.append(f"session_key={result.child_session_key}")
    if result.task_name:
        parts.append(f"task_name={result.task_name}")
    if result.note:
        parts.append(result.note)
    if result.error:
        parts.append(f"error={result.error}")
    return ", ".join(parts)


@tool("sessions_messages")
async def sessions_messages_runtime_tool(
    target_session_key: Annotated[
        str | None,
        Field(
            description="The session key of the subagent whose messages to read "
            "(the session_key= value returned by sessions_spawn, or named in a "
            "timed-out completion notice). Omit or pass empty to read your own "
            "session transcript."
        ),
    ] = None,
    session_id: SessionId = "",
    limit: Annotated[
        int,
        Field(
            description="How many recent messages to fetch from the subagent's "
            "checkpoint (default 10, clamped to [1, 30]). The output is "
            "token-budgeted regardless — this bounds the fetch, not the display."
        ),
    ] = 10,
    query: Annotated[
        str | None,
        Field(
            description="Optional case-insensitive keyword filter: only messages "
            "whose text or tool calls contain it are returned."
        ),
    ] = None,
) -> str:
    """Read a subagent session's message history by its session key.

    Use after a timed-out or killed subagent to review its partial work (tool
    calls, tool results, AI reasoning) before deciding whether to continue,
    re-plan, or report to the user. The key is the session_key= value the
    spawn returned.
    """
    from .sessions_messages import read_session_transcript

    return await read_session_transcript(
        caller_session_id=session_id,
        target_session_key=target_session_key,
        limit=limit,
        query=query,
    )


@tool("sessions_yield")
async def sessions_yield_runtime_tool(
    session_id: SessionId = "",
    reason: str | None = None,
    timeout_seconds: float = 300.0,
) -> str:
    """Pause the current turn and wait for all spawned subagents to complete.

    You are automatically resumed once every subagent result has been
    delivered. Use after spawning subagents when you want their results
    before continuing.
    """
    from ..registry import register_yield_event, remove_yield_event
    from ..registry.queries import list_runs_for_requester
    from ..types.registry import ExecutionStatus

    import asyncio

    session_key = _session_key(session_id)
    from ..spawn.plan import resolve_run_timeout_for_requester

    max_child_timeout = resolve_run_timeout_for_requester(session_key)
    timeout_seconds = min(float(timeout_seconds), max_child_timeout)

    children = list_runs_for_requester(session_key)
    active = [
        c
        for c in children
        if c.execution.status
        in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING, ExecutionStatus.INTERRUPTED)
    ]
    if not active:
        return "No active subagents found. You can continue without waiting."

    event = register_yield_event(session_key)
    started = time.monotonic()
    waiter = asyncio.ensure_future(event.wait())
    try:
        # The wait is chunked so a long park keeps reporting progress: children
        # run detached and an external driver's idle timeout must not read the
        # silence as a hung turn (measured 2026-11-30: a 323 s child wait).
        while True:
            remaining = timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                break
            done, _ = await asyncio.wait(
                {waiter}, timeout=min(YIELD_PROGRESS_INTERVAL_S, remaining)
            )
            if waiter in done:
                return "All subagents have completed. Their results have been delivered to you."
            await publish_yield_progress(
                session_id,
                len(active),
                time.monotonic() - started,
                children=describe_pending_children(active),
            )
        return (
            f"Yield timed out after {timeout_seconds}s. Some subagents may still be "
            "running. Use subagents_list to check."
        )
    finally:
        waiter.cancel()
        remove_yield_event(session_key)


@tool("sessions_send")
async def sessions_send_runtime_tool(
    target_session_key: str,
    message: str,
    session_id: SessionId = "",
    max_turns: int = 1,
) -> str:
    """Send a message to another session (agent-to-agent communication).

    Use to communicate with spawned subagents or other active sessions.
    """
    from ..control.controller import can_control_run
    from ..control.send import send_subagent_message
    from ..registry.queries import get_run_by_child_session_key

    requester_key = _session_key(session_id)

    run = get_run_by_child_session_key(target_session_key)
    if run is None:
        return f"Error: No subagent found with session key '{target_session_key}'"

    allowed, reason = can_control_run(run, requester_key)
    if not allowed:
        return f"Error: Control denied for session '{target_session_key}': {reason}"

    await send_subagent_message(
        run_id=run.run_id,
        message=message,
        caller_session_key=requester_key,
        wait_for_reply=False,
    )
    return f"Message sent to {target_session_key}"


@tool("sessions_kill")
async def sessions_kill_runtime_tool(
    run_id: str,
    session_id: SessionId = "",
    cascade: bool = True,
    reason: str = "killed by parent",
) -> str:
    """Kill a running subagent by its run_id (child_session_key also accepted).

    Cancels its execution and marks it as killed. Optionally cascade to kill
    all descendant subagents as well.
    """
    from ..control import kill_subagent_run_with_cascade
    from ..control.kill import describe_missing_kill_target

    requester_session_key = _session_key(session_id)
    killed = await kill_subagent_run_with_cascade(
        run_id,
        reason=reason,
        cascade=cascade,
        requester_session_key=requester_session_key,
    )
    if not killed:
        return describe_missing_kill_target(run_id, requester_session_key)
    if len(killed) == 1:
        return f"Killed subagent {killed[0].run_id} (status=killed)."
    ids = [r.run_id for r in killed]
    return f"Killed {len(killed)} subagent(s) (cascade): {', '.join(ids[:8])}{'...' if len(ids) > 8 else ''}"


@tool("sessions_steer")
async def sessions_steer_runtime_tool(
    run_id: str,
    new_task: str | None = None,
    new_instructions: str | None = None,
) -> str:
    """Steer a running subagent by injecting new instructions or replacing its task.

    The subagent is interrupted, receives the new direction, and continues
    executing. Provide either ``new_task`` to fully replace the task or
    ``new_instructions`` to add guidance.
    """
    from ..control import steer_subagent_run

    if not new_task and not new_instructions:
        return "Error: Must provide at least one of new_task or new_instructions."

    result = await steer_subagent_run(
        run_id=run_id,
        new_task=new_task,
        new_instructions=new_instructions,
    )
    if result is None:
        return f"Error: Could not steer subagent {run_id}. It may not exist or is not running."
    return f"Steered subagent {run_id} (generation={result.generation}). It will continue with the new direction."


@tool("agents_list")
async def agents_list_runtime_tool() -> str:
    """List available agent IDs that can be used as targets for sessions_spawn."""
    from ..config import get_config

    config = get_config()
    allow_agents = config.allow_agents
    if "*" in allow_agents:
        return (
            "Available agents: * (all agents allowed). Use agent_id='main' for the default agent."
        )
    agents = [f"- {aid}" for aid in allow_agents]
    return "Available agents:\n" + "\n".join(agents)


@tool("subagents_list")
async def subagents_list_runtime_tool(
    session_id: SessionId = "",
) -> str:
    """List active and recent subagent runs for the current session."""
    from ..control import build_subagent_list

    session_key = _session_key(session_id)
    info = build_subagent_list(session_key)

    lines = [
        f"Subagents: total={info['total']}, active={info['active_count']}, "
        f"recent={info['recent_count']}"
    ]
    if info["active"]:
        lines.append("\nActive:")
        for a in info["active"]:
            lines.append(
                f"  - [{a['run_id'][:8]}] {a['label'] or a['task']} "
                f"(pending_descendants={a['pending_descendants']}, runtime={a['runtime']})"
            )
    if info["recent"]:
        lines.append("\nRecent:")
        for r in info["recent"]:
            lines.append(
                f"  - [{r['run_id'][:8]}] {r['label'] or r['task']} "
                f"(status={r['status']}, runtime={r['runtime']})"
            )
    return "\n".join(lines)


# Scope visibility tags: sessions_kill / sessions_steer are usable ONLY by the
# main agent. ``metadata["scope"] = "main_only"`` is enforced non-overridably by
# ``spawn.inherited_tool_policy.apply_tool_policy`` — subagents can never
# receive these tools, regardless of allow/deny lists or ORCHESTRATOR unblock.
#
# Idempotency metadata for ToolGuardrails: the five mutating tools declare
# ``idempotent: False``; the two pure list tools declare ``idempotent: True``
# so their repeatable results can feed no-progress detection.
sessions_spawn_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": True,
    "compactable": False,
    "idempotent": False,
}
sessions_yield_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "session",
    "skip_heartbeat": True,
}
sessions_send_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "session",
}
sessions_kill_runtime_tool.metadata = {
    "scope": "main_only",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "session",
}
sessions_steer_runtime_tool.metadata = {
    "scope": "main_only",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "session",
}
agents_list_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": True,
    "compactable": True,
    "prune_summary": "agents list",
    "delegation_pressure": "count",
    "idempotent": True,
}
subagents_list_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": True,
    "compactable": True,
    "prune_summary": "subagents list",
    "delegation_pressure": "count",
    "idempotent": True,
}
sessions_messages_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": True,
    "compactable": True,
    "prune_summary": "sessions messages",
    "idempotent": True,
}


_SUBAGENT_RUNTIME_TOOLS: list[BaseTool] = [
    sessions_spawn_runtime_tool,
    sessions_yield_runtime_tool,
    sessions_send_runtime_tool,
    sessions_kill_runtime_tool,
    sessions_steer_runtime_tool,
    agents_list_runtime_tool,
    subagents_list_runtime_tool,
    sessions_messages_runtime_tool,
]


def build_subagent_runtime_tools() -> list[BaseTool]:
    """Build and return the 8 runtime-injected subagent tools.

    Meant to be registered in ``_MAIN_TOOLS_BUILDERS``. ``session_id`` is
    injected per-invocation from the current LangGraph state.
    """
    from agent.tools.pub_base.tool_metadata import ensure_tool_metadata

    for t in _SUBAGENT_RUNTIME_TOOLS:
        t.handle_tool_error = True
        ensure_tool_metadata(t)
    return list(_SUBAGENT_RUNTIME_TOOLS)
