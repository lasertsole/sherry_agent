"""Fork infrastructure: ONE entry point for light and heavy forks.

Light fork (``mode="light"``)
    A no-checkpointer agent run in a lane: the task text (or a pre-built
    ``messages`` list) is its only context, nothing is written to the
    checkpoint DB, the result comes back in memory. Used by the background
    reviews (memory / skill / compression-todo / session-end salvage), the
    memory consolidation and the TaskFlow Gate C Phase 2 judgment.

Heavy fork (``mode="heavy"``)
    The inherited-context half of a forked SESSION: read the parent's
    checkpoint, cut it at a user turn (or at the last completed answer), mark
    every row model-only and return the list. The child session itself is a
    normal session — ``create_side_chat`` owns its lifecycle and the server's
    turn pipeline runs its first turn with these messages; this module never
    builds or runs an agent for heavy mode.

One construction, two modes: ``build_fork_agent`` is the only
``create_agent`` call the fork family uses, so the middleware shape
(:class:`ForkToolGate` → ToolCallNormalize → ToolGuardrails → IterationBudget)
and the no-checkpointer rule cannot drift between call sites.

Why this module lives under ``agent``: a light fork imports agent middleware,
models and the state port, and the import contracts forbid ``agent → server``
(and ``pub`` may not import agent). The heavy message helpers are pure and live
in ``pub/func/message/fork_context.py`` so the server's side-chat service can
share them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, override

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.prebuilt.tool_node import ToolCallRequest
from loguru import logger

__all__ = [
    "ForkMode",
    "ForkResult",
    "ForkStateSchema",
    "ForkToolGate",
    "build_fork_agent",
    "build_fork_messages",
    "fork_agent",
]

ForkMode = Literal["light", "heavy"]

#: Lanes a fork can run in; ``"main"`` means "no lane acquire".
LaneName = Literal["main", "subagent", "background_review"]

#: The background reviews' iteration ceiling. Every current review runs at 90
#: except the two narrow ones (compression todo keeps 90 as well; the Phase 2
#: judgment passes 10).
DEFAULT_MAX_ITERATIONS = 90


@dataclass
class ForkResult:
    """Unified return for both fork modes.

    Light: ``session_id`` is the run's state identity, ``result_text`` the last
    non-empty message content.
    Heavy: ``session_id`` is the PARENT whose context was copied,
    ``result_text`` is empty and ``messages`` carries the marked inherited
    rows (the caller appends its own boundary and runs the child normally).
    """

    session_id: str
    result_text: str
    fork_mode: ForkMode
    messages: list[BaseMessage] | None = None
    #: Light mode: the final message object (carries usage metadata for the
    #: cache-hit diagnostics). ``None`` for heavy mode.
    last_message: BaseMessage | None = None


class ForkStateSchema(AgentState):
    """Agent state that carries the fork's ``session_id``."""

    session_id: str


class ForkToolGate(AgentMiddleware):
    """Tool gate for fork agents: a name allow-list or a metadata rule.

    Three modes, matching the gates the forks used before unification:

    * ``allowed_tool_names={...}`` — only those names run (the Gate C Phase 2
      read-only face);
    * ``allowed_metadata_key="k"`` — only tools whose metadata carries
      ``k is True`` run (the compression-todo and session-end faces);
    * neither — the legacy background-review rule: only tools tagged
      ``metadata["background_review"] is True`` run (memory review, the full
      tool face is bound for prefix-cache parity while this gate is the
      execution barrier).

    A fork that passes ``tool_gate=None`` to :func:`build_fork_agent` has no
    gate at all (the skill review binds its own three-tool face).
    """

    def __init__(
        self,
        allowed_tool_names: set[str] | None = None,
        allowed_metadata_key: str | None = None,
    ) -> None:
        super().__init__()
        self._allowed_names = set(allowed_tool_names) if allowed_tool_names is not None else None
        self._allowed_metadata_key = allowed_metadata_key

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Any]],
    ) -> ToolMessage | Any:
        logger.bind(middleware=type(self).__name__).debug("awrap_tool_call hook fired")
        tool_name: str = request.tool_call.get("name", "unknown")
        if not self._is_allowed(request.tool, tool_name):
            return ToolMessage(
                content=(
                    f"Tool [{tool_name}] is not allowed during a background review. "
                    "Execution has been skipped. Please reconsider your approach."
                ),
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )
        return await handler(request)

    @staticmethod
    def _is_background_review_allowed(tool: Any) -> bool:
        """Legacy metadata rule: only tools tagged ``background_review: True`` pass."""
        metadata = getattr(tool, "metadata", None)
        if isinstance(metadata, dict):
            return bool(metadata.get("background_review", False))
        return False

    def _is_allowed(self, tool: Any, tool_name: str) -> bool:
        if self._allowed_names is not None:
            return tool_name in self._allowed_names
        metadata = getattr(tool, "metadata", None)
        if not isinstance(metadata, dict):
            return False
        if self._allowed_metadata_key is None:
            return self._is_background_review_allowed(tool)
        return metadata.get(self._allowed_metadata_key) is True


def build_fork_agent(
    *,
    model: Any,
    system_prompt: str,
    tools: Sequence[BaseTool],
    tool_gate: ForkToolGate | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
) -> Any:
    """Build one fork agent (the family's ONLY ``create_agent`` call).

    No checkpointer on purpose: a light fork's result never reaches the main
    graph or its checkpoint, so there is nothing to clean up.
    """
    from agent.middlewares import IterationBudget, ToolCallNormalize, ToolGuardrails

    middleware: list[Any] = []
    if tool_gate is not None:
        middleware.append(tool_gate)
    middleware.extend(
        [
            ToolCallNormalize(),
            ToolGuardrails(),
            IterationBudget(max(1, int(max_iterations))),
        ]
    )
    return create_agent(
        model=model,
        state_schema=ForkStateSchema,
        system_prompt=system_prompt,
        middleware=middleware,
        tools=list(tools),
    )


async def fork_agent(
    *,
    mode: ForkMode = "light",
    session_id: str,
    system_prompt: str = "",
    task: str = "",
    model: Any | None = None,
    tools: Sequence[BaseTool] | None = None,
    tool_gate: ForkToolGate | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    lane: LaneName = "background_review",
    messages: list[BaseMessage] | None = None,
    state_extras: dict[str, Any] | None = None,
    fork_turn_num: int | None = None,
) -> ForkResult:
    """Run a light fork, or build a heavy fork's inherited context.

    Args:
        mode: ``"light"`` (default) or ``"heavy"``.
        session_id: Light — the state identity to run under (the main session
            or a derived key such as ``"<sid>::compression-todo"``). Heavy —
            the PARENT session to copy from.
        system_prompt: The parent agent's system prompt (prefix-cache parity).
        task: Light — the task text when ``messages`` is not given. Heavy —
            unused (the inherited rows are the context).
        model: Light only; required there.
        tools: Light only. ``None`` binds ``get_agent_tools()``.
        tool_gate: Light only. ``None`` = no gate.
        max_iterations: Light only, the fork's iteration ceiling.
        lane: Light only. ``"main"`` skips lane acquisition.
        messages: Light — a pre-built message list (wins over ``task``).
            Heavy — an override for the inherited list.
        state_extras: Light — extra input-state keys (e.g.
            ``memory_origin_session``).
        fork_turn_num: Heavy only — the branch cut (user-turn ordinal);
            ``None`` cuts at the last completed answer.

    Returns:
        ``ForkResult``; ``messages`` is populated for heavy mode only.
    """
    if mode == "heavy":
        inherited = (
            messages
            if messages is not None
            else await build_fork_messages(session_id, fork_turn_num=fork_turn_num)
        )
        return ForkResult(
            session_id=session_id,
            result_text="",
            fork_mode="heavy",
            messages=inherited,
        )

    if model is None:
        raise ValueError("fork_agent(mode='light') requires a model")
    if tools is None:
        from agent import get_agent_tools

        tools = get_agent_tools()
    input_messages = messages if messages is not None else [HumanMessage(content=task)]
    agent = build_fork_agent(
        model=model,
        system_prompt=system_prompt,
        tools=tools,
        tool_gate=tool_gate,
        max_iterations=max_iterations,
    )
    input_state: dict[str, Any] = {"session_id": session_id}
    if state_extras:
        input_state.update(state_extras)
    input_state["messages"] = input_messages
    result_text, last_message = await _run_in_lane(agent, input_state, lane)
    return ForkResult(
        session_id=session_id,
        result_text=result_text,
        fork_mode="light",
        last_message=last_message,
    )


async def build_fork_messages(
    parent_session_id: str, *, fork_turn_num: int | None = None
) -> list[BaseMessage]:
    """The parent checkpoint's inherited rows for a heavy fork (marked model-only).

    Reads the LIVE transcript (post-compaction, exactly what the parent model
    saw) through the state port, cuts it at ``fork_turn_num`` (``None`` = the
    last completed answer), and marks every row with the side-chat context key.
    An empty parent yields ``[]`` — the caller decides its fallback.
    """
    from agent.state_port import read_messages
    from pub.func.message.fork_context import history_up_to_turn, mark_inherited

    parent_messages = list(await read_messages(parent_session_id))
    if not parent_messages:
        return []
    return [
        mark_inherited(message) for message in history_up_to_turn(parent_messages, fork_turn_num)
    ]


async def _run_in_lane(
    agent: Any, input_state: dict[str, Any], lane: LaneName
) -> tuple[str, BaseMessage | None]:
    """Invoke the fork agent under the requested lane; return (text, last message)."""
    if lane == "main":
        result = await agent.ainvoke(input=input_state)
    else:
        from runtime.lane import LaneType, lane_slot

        lane_type = LaneType.SUBAGENT if lane == "subagent" else LaneType.BACKGROUND_REVIEW
        async with lane_slot(lane_type):
            result = await agent.ainvoke(input=input_state)

    result_messages = result.get("messages", []) if isinstance(result, dict) else []
    last_message: BaseMessage | None = None
    for msg in reversed(result_messages):
        if last_message is None and isinstance(msg, BaseMessage):
            last_message = msg
        content = getattr(msg, "content", None)
        if isinstance(content, str) and content.strip():
            return content, msg
        if isinstance(content, list):
            # Multimodal content: keep the text blocks in order.
            text = "".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ).strip()
            if text:
                return text, msg
    return "", last_message
