"""Process-level callback registry for dependency inversion (leaf module).

Some layers must react to events owned by other layers without importing
them: the agent layer needs the server layer's auto-turn trigger and its live
WS task table, but ``agent/**`` reaching up into ``server/**`` is the
``agent <-> server`` import cycle this registry exists to break. Owners
register their callables here at assembly time (server boot); consumers
resolve them at call time and degrade to a no-op when nothing is registered
(evals, unit tests, any process that never assembled a server).

Leaf module by contract: standard library only, no project imports, and it
never calls anything itself. Registration is last-writer-wins, so repeated
assembly is idempotent.

Hook contracts (registration sites must provide these signatures; the
``agent/**`` consumers depend on them):

``MAYBE_TRIGGER_AUTO_TURN`` (``"maybe_trigger_auto_turn"``)
    ``async (session_key: str, injection: HumanMessage) -> AutoTurnResult``.
    Fire-and-forget idle auto-turn trigger; callers ``await`` the returned
    awaitable and treat a ``"triggered"`` outcome as delivered. Missing hook
    -> consumers treat the turn as not triggered and fall back to their own
    persistence path.

``AUTO_TURN_MODULE`` (``"auto_turn_module"``)
    ``() -> module``: getter returning the auto-turn module for read-only
    access to its ``_INFLIGHT`` / ``_INFLIGHT_LOCK`` registry. Missing hook
    -> the ``auto_turn_inflight`` session signal reports not-live.

``WS_ACTIVE_TASKS`` (``"ws_active_tasks"``)
    ``() -> dict[str, asyncio.Task]``: getter returning the live per-session
    WS stream task table (owned and mutated in place by the transport layer;
    callers only read it). Missing hook -> consumers see an empty table.

``SCAN_SKILL`` (``"scan_skill"``)
    ``(path: str | os.PathLike[str]) -> ScanResult``: run the SkillSpector
    supply-chain scan over one skill path (file or directory). Registered by
    the server assembly; the skills package resolves it instead of importing
    ``server``. Missing hook -> the skill-scan call sites keep their historical
    fail-open behavior (skip the scan with a diagnostic) — the scanner is a
    warning gate at those call sites, never a hard startup dependency.

``BUILD_REJECT_MESSAGE`` (``"build_reject_message"``)
    ``(result: ScanResult) -> str | None``: render the human-readable rejection
    reason for a scan verdict. Registered alongside ``SCAN_SKILL``; missing
    hook is treated exactly as the pre-hooks import failure (both names came
    from one import statement).

``BUILD_BACKGROUND_AGENT_TOOLS`` (``"build_background_agent_tools"``)
    ``() -> list[BaseTool]``: build the fresh tool set for the cron skill's
    background agent (python REPL + read/write file). Registered by the server
    assembly; the cron script raises when the hook is missing, mirroring the
    pre-hooks ImportError that failed the job (fail-closed).

``BROWSER_MANAGER`` (``"browser_manager"``)
    ``() -> BrowserManager``: the process-wide agent-controllable browser
    (``server.service.browser_manager``). Registered by the server assembly;
    the ``browser_*`` tools resolve it at call time (``agent/**`` must not
    import ``server/**``). Missing hook -> the tools answer with a clear
    "the browser bridge is not assembled in this process" tool result
    (fail-closed, never a crash).

``RECORD_TRAJECTORY_EVENT`` (``"record_trajectory_event"``)
    ``(session_id: str, kind: str, payload: dict) -> None``: append one
    discrete event to the per-turn trajectory ledger
    (``server.service.stream.trajectory``). Registered by the server assembly;
    agent-side producers (Summarization's compaction, the subagent lifecycle)
    call it instead of importing the server module. Missing hook -> the event
    is dropped (no ledger in this process, e.g. a bare unit test).

``READ_TRAJECTORY`` (``"read_trajectory"``)
    ``async (session_id: str, *, limit: int) -> list[dict]``: read the
    per-session trajectory ledger. Registered by the server assembly so
    agent-side PTC synthesis can consume tool/todo evidence without importing
    ``server/**``. Missing hook -> synthesis returns no steps (fail-open).

``TOOL_CALL_OBSERVED`` (``"tool_call_observed"``)
    ``(session_id, tool_name, args, metadata, error, duration_ms) -> None``:
    observe one completed tool call at the SafeToolNode chokepoint (main,
    descendants and light forks all pass through it). Registered by eval
    harnesses that need cross-agent tool accounting; missing hook -> no-op.
    SafeToolNode is fail-open around the observer.

``TOOL_BATCH_OBSERVED`` (``"tool_batch_observed"``)
    ``(session_id, tool_names, batch_size) -> None``: observe one batch of tool
    calls emitted by a single AIMessage at the model-response seam
    (``InvalidToolCallRepairMiddleware``'s innermost wrap_model_call). Under
    LangGraph 1.3 the graph routes each pending call via ``Send("tools",
    [tool_call])``, so SafeToolNode only ever sees single calls; the model
    response is the one place that still sees the whole array. ``tool_names``
    is the ordered name list of the AIMessage's ``tool_calls`` array and
    ``batch_size`` its length. Registered by eval harnesses that measure tool
    batching; missing hook -> no-op.

``TRAJECTORY_EVENT_PUSH`` (``"trajectory_event_push"``)
    ``(session_id: str, event: dict) -> None``: deliver one just-persisted
    trajectory event to that session's live WS subscribers
    (``server/trigger/ws/trajectory_ws.py``). Called by the ledger after its
    upsert, fail-open; missing hook -> the event is only in the database.

``MEETING_EVENT_PUSH`` (``"meeting_event_push"``)
    ``(meeting_id: str, event: dict) -> None``: deliver one meeting frame
    (speaker change, message delta/completed, thinking, ask_user, summary) to
    that meeting's live WS subscribers (``server/trigger/ws/meeting_ws.py``).
    Called fail-open by the agent-side meeting loop; missing hook -> the event
    is dropped (no WS in this process, e.g. a bare unit test).

``WS_PUSH`` (``"ws_push"``)
    ``async (session_id: str, payload: dict) -> None``: fan a frame out to the
    session's live sockets (``runtime.session.ws_push.broadcast_to_session``).
    Registered by the server assembly; agent-side producers (the subagent load
    gate) resolve it instead of importing the concrete module (audit L8).
    Missing hook -> callers use the direct runtime import as a compatibility
    fallback, so a bare unit test still sees its patched function.

``GET_CURRENT_TURN_ID`` (``"get_current_turn_id"``)
    ``() -> str``: the active conversation turn's uuid (the
    ``current_turn_id`` contextvar set by ``turn_scope``). The message store
    reads it while persisting a batch and stamps the rows, so
    ``messages.turn_id`` joins the trajectory ledger without ``context_engine``
    importing ``server``. Missing hook or no active scope -> ``""`` (a legacy /
    non-server message row).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

__all__ = [
    "AUTO_TURN_MODULE",
    "BROWSER_MANAGER",
    "BUILD_BACKGROUND_AGENT_TOOLS",
    "BUILD_REJECT_MESSAGE",
    "GET_CURRENT_TURN_ID",
    "MEETING_EVENT_PUSH",
    "MAYBE_TRIGGER_AUTO_TURN",
    "READ_TRAJECTORY",
    "RECORD_TRAJECTORY_EVENT",
    "SCAN_SKILL",
    "TRAJECTORY_EVENT_PUSH",
    "TOOL_CALL_OBSERVED",
    "TOOL_BATCH_OBSERVED",
    "MODEL_CALL_OBSERVED",
    "WS_ACTIVE_TASKS",
    "WS_PUSH",
    "HOOK_NAMES",
    "clear",
    "is_registered",
    "registered_names",
    "register",
    "resolve",
    "unregister",
]

RECORD_TRAJECTORY_EVENT = "record_trajectory_event"
READ_TRAJECTORY = "read_trajectory"
GET_CURRENT_TURN_ID = "get_current_turn_id"
MEETING_EVENT_PUSH = "meeting_event_push"
MAYBE_TRIGGER_AUTO_TURN = "maybe_trigger_auto_turn"
AUTO_TURN_MODULE = "auto_turn_module"
WS_ACTIVE_TASKS = "ws_active_tasks"
WS_PUSH = "ws_push"
SCAN_SKILL = "scan_skill"
BUILD_REJECT_MESSAGE = "build_reject_message"
BUILD_BACKGROUND_AGENT_TOOLS = "build_background_agent_tools"
BROWSER_MANAGER = "browser_manager"
TRAJECTORY_EVENT_PUSH = "trajectory_event_push"
#: ``(session_id, tool_name, args, metadata, error, duration_ms) -> None``:
#: observe ONE completed tool call at the SafeToolNode chokepoint (main agent,
#: every descendant, and light forks all pass through it). Registered by eval
#: harnesses that need cross-agent tool accounting; missing hook -> no-op and
#: no behaviour change. The observer must never raise; SafeToolNode is
#: fail-open around it.
TOOL_CALL_OBSERVED = "tool_call_observed"

#: ``(session_id, used, cap) -> None``: observe ONE model call at the
#: IterationBudget chokepoint (main, descendants, forks all charge here).
#: Registered by eval harnesses that need per-agent turn counts; missing hook
#: -> no-op. Fail-open around the call.
MODEL_CALL_OBSERVED = "model_call_observed"

#: ``(session_id, tool_names, batch_size) -> None``: observe one AIMessage's
#: whole tool_calls batch at the SafeToolNode chokepoint, before execution.
#: ``tool_names`` is the ordered list of call names, ``batch_size`` its length.
#: Registered by eval harnesses measuring tool batching; missing hook -> no-op.
#: Fail-open around the call — observation never interrupts tool execution.
TOOL_BATCH_OBSERVED = "tool_batch_observed"

#: All documented hook names. Registration still accepts arbitrary strings
#: (eval harnesses and tests use ad-hoc names), so this is an audit reference,
#: not a runtime whitelist.
HOOK_NAMES: frozenset[str] = frozenset(
    {
        RECORD_TRAJECTORY_EVENT,
        READ_TRAJECTORY,
        GET_CURRENT_TURN_ID,
        MEETING_EVENT_PUSH,
        MAYBE_TRIGGER_AUTO_TURN,
        AUTO_TURN_MODULE,
        WS_ACTIVE_TASKS,
        WS_PUSH,
        SCAN_SKILL,
        BUILD_REJECT_MESSAGE,
        BUILD_BACKGROUND_AGENT_TOOLS,
        BROWSER_MANAGER,
        TRAJECTORY_EVENT_PUSH,
        TOOL_CALL_OBSERVED,
        MODEL_CALL_OBSERVED,
        TOOL_BATCH_OBSERVED,
    }
)

_registry: dict[str, Callable[..., Any]] = {}


def is_registered(name: str) -> bool:
    """Return whether ``name`` currently has a registered handler."""
    return name in _registry


def registered_names() -> frozenset[str]:
    """Snapshot of currently registered hook names (auditing / diagnostics)."""
    return frozenset(_registry)


def register(name: str, fn: Callable[..., Any]) -> None:
    """Bind ``name`` to ``fn`` (last registration wins; idempotent re-assembly)."""
    _registry[name] = fn


def resolve(name: str) -> Callable[..., Any] | None:
    """Return the callable bound to ``name``, or ``None`` when unregistered."""
    return _registry.get(name)


def unregister(name: str) -> None:
    """Drop ``name`` if present (no-op otherwise); for test/teardown isolation."""
    _registry.pop(name, None)


def clear() -> None:
    """Drop every registration (test isolation / process teardown)."""
    _registry.clear()
