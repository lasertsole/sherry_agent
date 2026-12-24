"""Cleanup logic for sub-agent sessions.

Deletes the persisted MesMemory content of a child session (messages, FTS,
watermark and derived session rows) and publishes the legacy EventBus delete
signal for any external consumer.
"""

import asyncio

from loguru import logger
from ..events import InboundMessage, get_event_bus


async def delete_subagent_session_for_cleanup(
    child_session_key: str,
) -> None:
    """Best-effort cleanup of a child sub-agent session's persisted content.

    MessagePersistenceMiddleware persists subagent transcripts into MesMemory,
    so cleanup must remove those rows when the child session is deleted. The
    EventBus delete signal is still published for compatibility with existing
    consumers.
    """
    try:
        from context_engine import delete_messages_by_session

        deleted = await asyncio.to_thread(delete_messages_by_session, child_session_key)
        logger.debug(
            "Deleted {} persisted message row(s) for subagent session {}",
            deleted,
            child_session_key,
        )
    except Exception as e:
        logger.warning("Persisted content cleanup failed for {}: {}", child_session_key, e)

    try:
        from agent.tools.taskflow.tools._fork_snapshot import clear_fork_snapshot

        clear_fork_snapshot(child_session_key)
    except Exception:  # noqa: BLE001 - cache cleanup is best-effort
        logger.debug("Fork snapshot cleanup failed for {}", child_session_key)

    try:
        msg = InboundMessage(
            channel="system",
            sender_id="subagent_cleanup",
            chat_id="direct",
            content="__session_delete__",
            session_id=child_session_key,
            metadata={
                "injected_event": "session_delete",
                "delete_transcript": True,
            },
        )
        bus = get_event_bus()
        await bus.publish_internal(msg)
        logger.debug("Session cleanup completed for: {}", child_session_key)
    except Exception as e:
        logger.warning("Session cleanup failed for {}: {}", child_session_key, e)
