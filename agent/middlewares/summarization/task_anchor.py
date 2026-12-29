"""Task-anchor helpers preserved across compression.

Kept in its own module so ``compression.py`` stays under the file-size cap;
compression imports the two entry points and calls them after summarization.
"""

from collections.abc import Sequence
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage
from loguru import logger

from runtime import StateKey, state_register_mem

from .summary_generation import _SUMMARY_LC_SOURCE

_SUBAGENT_TASK_META_KEY = "subagent_task"
_SUBAGENT_TASK_SNAPSHOT_META_KEY = "task_snapshot"
_SUBAGENT_TASK_RUN_ID_META_KEY = "task_run_id"
_SUBAGENT_TASK_FLOW_ID_META_KEY = "task_flow_id"
_SUBAGENT_TASK_STEP_ID_META_KEY = "task_step_id"


def _is_subagent_task_message(message: BaseMessage) -> bool:
    """True for the child's initial task HumanMessage (tagged at spawn)."""
    meta = getattr(message, "metadata", None) or {}
    return isinstance(meta, dict) and bool(meta.get(_SUBAGENT_TASK_META_KEY))


def _is_current_task_anchor(message: BaseMessage, run_id: str) -> bool:
    """True for the current run's original task message or rebuilt snapshot."""
    meta = getattr(message, "metadata", None) or {}
    if not isinstance(meta, dict) or not meta.get(_SUBAGENT_TASK_META_KEY):
        return False
    if not run_id:
        return False
    return str(meta.get(_SUBAGENT_TASK_RUN_ID_META_KEY) or "") == str(run_id)


def _task_anchor_insert_at(final_messages: list[BaseMessage]) -> int:
    """Insert position right after the summary pair (and before reminders/tail)."""
    insert_at = 0
    for index, message in enumerate(final_messages):
        if getattr(message, "additional_kwargs", {}).get("lc_source") == _SUMMARY_LC_SOURCE:
            insert_at = index + 1
    return insert_at


def _read_current_task_snapshot(session_id: str) -> dict[str, Any] | None:
    """Read the current run's task state payload (mem first, then durable DB)."""
    if not session_id:
        return None
    try:
        value = state_register_mem.get_state(session_id, StateKey.SUBAGENT_CURRENT_TASK, None)
        if isinstance(value, dict):
            return value
    except Exception:  # noqa: BLE001 - fallback to the durable register
        logger.debug("current task snapshot mem read failed", exc_info=True)
    try:
        from runtime import state_register_db

        value = state_register_db.get_state(session_id, StateKey.SUBAGENT_CURRENT_TASK, None)
        if isinstance(value, dict):
            return value
    except Exception:  # noqa: BLE001 - legacy message fallback
        logger.debug("current task snapshot durable read failed", exc_info=True)
    return None


def _current_task_snapshot_message(snapshot: dict[str, Any]) -> HumanMessage | None:
    task_text = str(snapshot.get("task_text") or "")
    run_id = str(snapshot.get("run_id") or "")
    if not task_text or not run_id:
        return None
    return HumanMessage(
        content=task_text,
        metadata={
            "origin": "user",
            _SUBAGENT_TASK_META_KEY: True,
            _SUBAGENT_TASK_SNAPSHOT_META_KEY: True,
            _SUBAGENT_TASK_RUN_ID_META_KEY: run_id,
            _SUBAGENT_TASK_FLOW_ID_META_KEY: str(snapshot.get("flow_id") or ""),
            _SUBAGENT_TASK_STEP_ID_META_KEY: str(snapshot.get("step_id") or ""),
        },
    )


def _inject_subagent_task_anchor(
    final_messages: list[BaseMessage],
    original_messages: Sequence[BaseMessage],
) -> list[BaseMessage]:
    """Legacy fallback: keep the latest tagged task message visible.

    Used when no state snapshot exists (old sessions/tests). Picks the LAST
    tagged task message — chain reuse appends newer steps after older ones.
    """
    if any(_is_subagent_task_message(message) for message in final_messages):
        return final_messages
    anchor = next(
        (message for message in reversed(original_messages) if _is_subagent_task_message(message)),
        None,
    )
    if anchor is None:
        return final_messages
    insert_at = _task_anchor_insert_at(final_messages)
    return [*final_messages[:insert_at], anchor, *final_messages[insert_at:]]


def _inject_current_subagent_task_snapshot(
    final_messages: list[BaseMessage],
    original_messages: Sequence[BaseMessage],
    session_id: str,
) -> list[BaseMessage]:
    """Keep the current run's exact task visible after compression.

    Prefers the state-backed snapshot written at spawn (all subagent spawns,
    including non-TaskFlow), so chain reuse restores the CURRENT step instead
    of the oldest tagged message. If the current original task message is still
    present in the preserved tail, keep it unchanged (no duplicate snapshot).
    Falls back to :func:`_inject_subagent_task_anchor` when state is absent.
    """
    snapshot = _read_current_task_snapshot(session_id)
    if snapshot is not None:
        run_id = str(snapshot.get("run_id") or "")
        if run_id:
            if any(_is_current_task_anchor(message, run_id) for message in final_messages):
                return final_messages
            anchor = _current_task_snapshot_message(snapshot)
            if anchor is not None:
                insert_at = _task_anchor_insert_at(final_messages)
                return [*final_messages[:insert_at], anchor, *final_messages[insert_at:]]
    return _inject_subagent_task_anchor(final_messages, original_messages)
