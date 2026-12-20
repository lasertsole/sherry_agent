"""Pure helpers for a forked session's inherited context.

A "heavy" fork copies the parent's checkpoint into a child session. Three
operations decide WHAT gets copied and how it is marked; they are pure
functions over messages, so they live in ``pub`` and can be shared by
``agent/fork.py`` (the builder) and ``server/service/side_chat_service.py``
(the session-level fork lifecycle: link row, settings copy, cleanup).

The mark is deliberate: ``additional_kwargs["side_chat_context"] = True`` makes
``MessagePersistence`` keep the copied rows out of the child's VISIBLE history
while the model still sees them.
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, BaseMessage

__all__ = ["completed_history", "history_up_to_turn", "mark_inherited"]

#: The additional_kwargs key that marks a copied parent message as model-only.
SIDE_CHAT_CONTEXT_KEY = "side_chat_context"


def mark_inherited(message: BaseMessage) -> BaseMessage:
    """Mark one copied parent message as model-only side-chat context."""
    kwargs = dict(getattr(message, "additional_kwargs", None) or {})
    kwargs[SIDE_CHAT_CONTEXT_KEY] = True
    return message.model_copy(update={"additional_kwargs": kwargs})


def completed_history(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Cut a parent transcript at its last completed assistant answer.

    A parent caught mid-tool (a pending HITL approval or an interrupted run)
    leaves a trailing AIMessage whose tool calls have no results; copying that
    into the child would make its first turn execute the parent's unfinished
    call. The last call-less assistant message is the stable fork boundary.
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AIMessage) and not getattr(message, "tool_calls", None):
            return list(messages[: index + 1])
    return []


def history_up_to_turn(messages: list[BaseMessage], turn_num: int | None) -> list[BaseMessage]:
    """Cut a parent transcript at a fork point.

    ``turn_num is None`` keeps the legacy side-chat rule (the last completed,
    call-less assistant answer). ``turn_num=N`` cuts after the Nth USER turn's
    last call-less assistant answer — the branch fork point.

    Turn boundaries are counted over non-internal ``HumanMessage``s: reminder
    blocks and workspace notices are injected humans that belong to the turn
    they precede, and the client's ``turn_num`` (which the fork button sends)
    never counts them.

    Returns ``[]`` when turn N is not in the transcript (compacted away); the
    caller then falls back to the bounded text snapshot. A turn whose answer was
    still mid-tool when it was cut off has no safe assistant boundary, so the
    fork stops at the turn's FIRST message: replaying the parent's dangling tool
    call would make the child's first turn execute it.
    """
    if turn_num is None:
        return completed_history(messages)

    human_count = 0
    turn_start: int | None = None
    turn_end = len(messages)
    for index, message in enumerate(messages):
        if message.type != "human":
            continue
        metadata = getattr(message, "metadata", None) or {}
        if metadata.get("internal") is True:
            continue
        human_count += 1
        if human_count == turn_num:
            turn_start = index
        elif human_count == turn_num + 1:
            turn_end = index
            break
    if turn_start is None:
        return []

    for offset in range(turn_end - turn_start - 1, -1, -1):
        message = messages[turn_start + offset]
        if isinstance(message, AIMessage) and not getattr(message, "tool_calls", None):
            return list(messages[: turn_start + offset + 1])
    return list(messages[:turn_start])
