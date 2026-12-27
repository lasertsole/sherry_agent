"""The agent-framework port the server drives a session's transcript through.

The server owns *when* a turn happens; it must not own the LangGraph checkpoint
shape. Reading the live message list, healing a provider-invalid trailing
super-step, and appending the interrupted-turn marker are all framework work, so
they live here and ``server/`` calls these domain operations instead of doing
``snapshot.values["messages"]`` surgery on a compiled graph.

Two boundaries stay with the server on purpose:

* constructing a turn's INPUT (``HumanMessage`` / ``Command(resume=...)``) — that
  is the agent's documented call contract, not checkpoint surgery;
* the auxiliary heartbeat agent, which builds its own throwaway graph.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import TYPE_CHECKING, Any, Literal, Protocol

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger

if TYPE_CHECKING:  # pragma: no cover - typing only, keeps the import light
    from langgraph.graph.state import CompiledStateGraph

__all__ = [
    "AgentCoreGraphLease",
    "GraphLeasePort",
    "InterruptMarkerWrite",
    "heal_interrupted_turn",
    "heal_trailing_tool_calls",
    "read_interrupt",
    "read_messages",
    "restore_interrupt_marker",
    "set_graph_lease_port",
    "truncate_messages_after_turn",
]

InterruptReason = Literal["cancelled", "heartbeat_timeout"]


class InterruptMarkerWrite:
    """What :func:`heal_interrupted_turn` did (the caller persists the rest).

    ``turn_seq`` is the human-message count the marker id was derived from; the
    resumable-breakpoint writer stores it as the validation fingerprint.
    """

    __slots__ = ("healed_calls", "marker_id", "turn_seq", "wrote_checkpointer")

    def __init__(
        self, marker_id: str, wrote_checkpointer: bool, healed_calls: int, turn_seq: int = 0
    ) -> None:
        self.marker_id = marker_id
        self.wrote_checkpointer = wrote_checkpointer
        self.healed_calls = healed_calls
        self.turn_seq = turn_seq


class GraphLeasePort(Protocol):
    """Lease the compiled graph for one bounded state-port operation.

    This is the single seam through which the port reaches ``agent.core``:
    injecting a fake lets tests drive the port without the process graph cache.
    """

    def lease(self) -> AbstractAsyncContextManager[CompiledStateGraph[Any, Any, Any, Any]]: ...


class AgentCoreGraphLease:
    """Default :class:`GraphLeasePort` backed by ``agent.core.agent_lease``."""

    @asynccontextmanager
    async def lease(self) -> AsyncIterator[CompiledStateGraph[Any, Any, Any, Any]]:
        # One lazy import keeps ``state_port`` import-light and avoids a cycle
        # with ``agent.core``; ``agent_lease`` holds and releases the graph so a
        # concurrent rebuild cannot pull the checkpointer out from under us.
        from agent import core as agent_core

        async with agent_core.agent_lease() as leased:
            yield leased


_lease_port: GraphLeasePort = AgentCoreGraphLease()


def set_graph_lease_port(port: GraphLeasePort | None) -> None:
    """Inject (or restore) the graph lease port used by this module."""
    global _lease_port
    _lease_port = port if port is not None else AgentCoreGraphLease()


@asynccontextmanager
async def _graph_lease(
    graph: CompiledStateGraph[Any, Any, Any, Any] | None,
) -> AsyncIterator[CompiledStateGraph[Any, Any, Any, Any]]:
    """Yield ``graph`` when injected, else lease one through the configured port."""
    if graph is not None:
        yield graph
        return
    async with _lease_port.lease() as leased:
        yield leased


async def read_messages(
    session_id: str,
    graph: CompiledStateGraph[Any, Any, Any, Any] | None = None,
) -> list[BaseMessage]:
    """The session's live message list (post-compaction, exactly as the model sees it).

    ``graph`` is a test seam; production passes nothing and gets a leased graph.
    """
    from pub.func import build_agent_config

    async with _graph_lease(graph) as resolved:
        snapshot = await resolved.aget_state(config=build_agent_config(session_id))
    return list((snapshot.values or {}).get("messages", []))


async def read_interrupt(
    session_id: str,
    graph: CompiledStateGraph[Any, Any, Any, Any] | None = None,
) -> dict[str, Any] | None:
    """The first pending HITL interrupt's payload, or ``None``.

    Scans EVERY task of the superstep: a graph that resumed several parallel
    branches carries one task each, and stopping at the first task silently
    drops the approval of a later one (the frontend then showed no dialog at
    all). The first interrupt with a payload wins. ``graph`` is a test seam.
    """
    from pub.func import build_agent_config

    async with _graph_lease(graph) as resolved:
        state = await resolved.aget_state(config=build_agent_config(session_id))

    for task in getattr(state, "tasks", []):
        if not (hasattr(task, "interrupts") and task.interrupts):
            continue
        for intr in task.interrupts:
            value = getattr(intr, "value", None)
            if not isinstance(value, dict):
                continue
            action_requests = value.get("action_requests", [])
            review_configs = value.get("review_configs", [])
            if not action_requests:
                continue
            ar = action_requests[0]
            rc = review_configs[0] if review_configs else {}
            return {
                "tool_name": ar.get("name", "unknown"),
                "tool_args": ar.get("args", {}),
                "description": ar.get("description", ""),
                "allowed_decisions": rc.get("allowed_decisions", []),
            }
    return None


async def heal_interrupted_turn(
    session_id: str,
    config: RunnableConfig,
    partial_text: str,
    reason: InterruptReason,
    graph: CompiledStateGraph[Any, Any, Any, Any] | None = None,
) -> InterruptMarkerWrite:
    """Reconcile the checkpoint transcript of an interrupted turn (one commit).

    Heals the TRAILING incomplete model super-step and appends the interrupt
    marker ``AIMessage`` in the SAME ``aupdate_state`` commit. The marker
    carries a DETERMINISTIC message id
    (``interrupted-{thread_id}-{turn_seq}``), so the ``add_messages`` reducer
    upserts it — a retried write is an idempotent rewrite, never a duplicate.
    """
    async with _graph_lease(graph) as resolved:
        return await _heal_with_graph(resolved, session_id, config, partial_text, reason)


async def _heal_with_graph(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    session_id: str,
    config: RunnableConfig,
    partial_text: str,
    reason: InterruptReason,
) -> InterruptMarkerWrite:
    snapshot = await graph.aget_state(config=config)
    messages: list[BaseMessage] = list((snapshot.values or {}).get("messages", []))

    thread_id = (config.get("configurable") or {}).get("thread_id", session_id)
    # turn_seq = number of HumanMessages in the CURRENT state: stable across
    # marker-write retries (no new human turn can land in between — the turn
    # being interrupted is not finished), deterministic per thread.
    turn_seq = sum(1 for m in messages if m.type == "human")
    marker_id = f"interrupted-{thread_id}-{turn_seq}"

    if any(getattr(m, "id", None) == marker_id for m in messages):
        # Idempotent rewrite: the deterministic id is already in state — skip
        # the checkpointer write, but let the caller run its cleanup.
        logger.info(
            "interrupt_marker: marker {!r} already in state; skipping the checkpointer write "
            "(idempotent rewrite)",
            marker_id,
        )
        return InterruptMarkerWrite(
            marker_id, wrote_checkpointer=False, healed_calls=0, turn_seq=turn_seq
        )

    marker = AIMessage(
        content=f"[interrupted] {partial_text}".strip(),
        id=marker_id,
        metadata={"interrupted": True, "reason": reason},
    )
    placeholders = heal_trailing_tool_calls(messages, marker_id)
    # ONE aupdate_state commit: [placeholders..., marker] — the marker is
    # appended after a provider-valid element.
    # as_node="model" is REQUIRED on create_agent graphs: LangGraph cannot
    # infer the attribution node on a bare graph's state-only checkpoint
    # (next-node inference is ambiguous -> InvalidUpdateError "Ambiguous
    # update, specify as_node"); explicit attribution to the model node is
    # deterministic regardless of where the cancel landed — langchain's
    # create_agent registers that node under the name "model".
    await graph.aupdate_state(config, {"messages": [*placeholders, marker]}, as_node="model")
    logger.info(
        "interrupt_marker: marker {!r} written to checkpointer "
        "(reason={!r}, partial_len={}, healed_calls={})",
        marker_id,
        reason,
        len(partial_text),
        len(placeholders),
    )
    return InterruptMarkerWrite(
        marker_id, wrote_checkpointer=True, healed_calls=len(placeholders), turn_seq=turn_seq
    )


def heal_trailing_tool_calls(messages: list[BaseMessage], marker_id: str) -> list[ToolMessage]:
    """Synthesize error ToolMessages for the TRAILING incomplete super-step.

    Decision (spike verdict): heal at WRITE time, in the SAME
    ``aupdate_state`` commit as the marker. Relying on input-time
    ``ToolCallNormalize`` healing is NOT safe — its span scan silently DROPS the
    next HumanMessage when the dangling span reaches end-of-transcript
    (pre-existing behaviour, out of scope) — and the marker only rescues that
    case by accident of its message type. Only the TRAILING incomplete
    super-step is healed; earlier dangling spans stay untouched for provider
    validity (appending a ToolMessage at the end can only answer the last
    AIMessage's calls anyway).
    """
    from pub.func.transcript_repair import MISSING_HIGH_RISK_TOOL_RESULT, make_missing_tool_result

    last_ai_idx = None
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], AIMessage):
            last_ai_idx = i
            break
    if last_ai_idx is None:
        return []

    trailing_ai = messages[last_ai_idx]
    tool_calls = getattr(trailing_ai, "tool_calls", None) or []
    # id -> tool name, for error placeholder labeling.
    call_names: dict[str, str | None] = {
        tc["id"]: tc.get("name") for tc in tool_calls if isinstance(tc, dict) and tc.get("id")
    }
    if not call_names:
        return []

    answered: set[str] = set()
    for m in messages[last_ai_idx + 1 :]:
        if isinstance(m, ToolMessage) and getattr(m, "tool_call_id", None) in call_names:
            answered.add(m.tool_call_id)

    placeholders: list[ToolMessage] = []
    for call_id in call_names:
        if call_id in answered:
            continue
        name = call_names[call_id]
        placeholder = make_missing_tool_result(call_id, name)
        if name and _missing_result_high_risk(name):
            # A cancelled/killed high-risk call may already have taken effect:
            # a blind retry is the duplicate this marker must not invite.
            placeholder.content = MISSING_HIGH_RISK_TOOL_RESULT
        # Deterministic placeholder id: the id-keyed reducer upserts it, so a
        # retried reconciliation never duplicates the heal.
        placeholder.id = f"{marker_id}-heal-{call_id}"
        placeholders.append(placeholder)
    return placeholders


def _missing_result_high_risk(tool_name: str) -> bool:
    """Whether a missing result may hide an irreversible side effect.

    Name-only (this seam has no tool object): the fail-safe set is MCP plus the
    shell/interpreter tools, the same names the high-risk scan always covers.
    """
    from agent.tools.pub_base.high_risk_policy import should_scan_keywords_by_name

    return should_scan_keywords_by_name(tool_name)


async def restore_interrupt_marker(
    session_id: str,
    config: RunnableConfig,
    marker_id: str,
    content: str,
    graph: CompiledStateGraph[Any, Any, Any, Any] | None = None,
) -> bool:
    """Rewrite an interrupt marker's content back to the CLEAN partial answer.

    A continuation reuses the max-tokens continuation path, which assumes the
    trailing ``AIMessage`` holds exactly what the model produced so far. The
    interrupt marker instead reads ``"[interrupted] {partial}"``; rewriting it
    (same id, so the ``add_messages`` reducer upserts in place) removes the
    prefix without touching the MesMemory row that records the interruption.
    The replacement carries no ``interrupted`` metadata — the continuation turn
    owns the tail from here on.

    Returns ``False`` when the marker is no longer in state (a later turn moved
    the transcript on): the caller then refuses the continuation instead of
    appending text after an unrelated message.
    """
    async with _graph_lease(graph) as resolved:
        snapshot = await resolved.aget_state(config=config)
        messages: list[BaseMessage] = list((snapshot.values or {}).get("messages", []))
        if not any(getattr(m, "id", None) == marker_id for m in messages):
            return False
        await resolved.aupdate_state(
            config,
            {"messages": [AIMessage(id=marker_id, content=content)]},
            as_node="model",
        )
        return True


async def truncate_messages_after_turn(
    session_id: str,
    turn_num: int,
    graph: CompiledStateGraph[Any, Any, Any, Any] | None = None,
    config: RunnableConfig | None = None,
) -> int:
    """Delete turn ``turn_num`` and everything after it from the live checkpoint.

    The checkpoint history is pruned to the newest top-level checkpoint after
    every turn (``turn_runner.on_turn_finished``), so ``aget_state_history``
    rewind is not available. This instead reads the ONE live checkpoint and
    removes the trailing messages by id through the ``add_messages`` reducer's
    ``RemoveMessage`` support.

    Turn boundaries are counted over NON-internal ``HumanMessage``s: reminder
    blocks and workspace notices are injected human messages that belong to the
    turn they precede, never a turn of their own.

    ``config`` is a test seam (an explicit per-thread config); production
    passes nothing and resolves the session's own config.

    Returns the number of removed messages, ``0`` when the turn exists but has
    no id-bearing tail, and ``-1`` when turn ``turn_num`` is no longer in the
    checkpoint (compacted away — the caller refuses the edit).
    """
    from langchain_core.messages import RemoveMessage

    runnable_config = config if config is not None else _config(session_id)
    async with _graph_lease(graph) as resolved:
        snapshot = await resolved.aget_state(config=runnable_config)
        messages: list[BaseMessage] = list((snapshot.values or {}).get("messages", []))

        seen = 0
        cut_index: int | None = None
        for index, message in enumerate(messages):
            if message.type != "human":
                continue
            metadata: dict[str, Any] = getattr(message, "metadata", None) or {}
            if metadata.get("internal") is True:
                continue
            seen += 1
            if seen == turn_num:
                cut_index = index
                break
        if cut_index is None:
            return -1

        removals: list[RemoveMessage] = []
        for message in messages[cut_index:]:
            message_id = getattr(message, "id", None)
            if message_id:
                removals.append(RemoveMessage(id=message_id))
        if not removals:
            return 0
        await resolved.aupdate_state(
            config=runnable_config, values={"messages": removals}, as_node="model"
        )
        return len(removals)


def _config(session_id: str) -> RunnableConfig:
    """The session's runnable config (imported lazily to keep this module light)."""
    from pub.func import build_agent_config

    return build_agent_config(session_id)
