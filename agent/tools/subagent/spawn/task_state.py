"""Task-scoped child state: acceptance clauses + current-task snapshot.

Both are run-scoped state-register entries. They are kept together here so
``spawn/lifecycle.py`` (already above the file-size cap) only imports the
entry points; see ``_store_current_task`` / ``_clear_current_task`` for the
state-backed task anchor written for every child spawn.
"""

import time

from loguru import logger

from ..types.registry import SubagentRunRecord

# Acceptance checklist extracted from the task at spawn time. Stored in the
# child's state bucket so the completion judge can compare the work against the
# original task's normative clauses, and so a drift correction can quote them.
# Cleared when the child's session state is released (done/failure/timeout/kill).
ACCEPTANCE_KEY = "subagent_task_acceptance"


def extract_acceptance(task_text: str) -> list[str]:
    """Normative clauses from the task, capped for judge/correction prompts."""
    try:
        from agent.tools.taskflow.checklist_extractor import extract_acceptance_checklist

        return extract_acceptance_checklist(task_text)[:8]
    except Exception:  # noqa: BLE001 - acceptance is advisory, never block a spawn
        logger.debug("acceptance extraction failed", exc_info=True)
        return []


def store_acceptance(child_session_key: str, task_text: str) -> list[str]:
    """Dual-write the task's acceptance clauses into the child's state bucket."""
    acceptance = extract_acceptance(task_text)
    if not acceptance:
        return []
    try:
        from runtime import state_register_db, state_register_mem

        state_register_mem.set_state(child_session_key, ACCEPTANCE_KEY, acceptance)
        state_register_db.set_state(child_session_key, ACCEPTANCE_KEY, acceptance)
    except Exception:  # noqa: BLE001 - advisory state, never block a spawn
        logger.debug("acceptance persistence failed", exc_info=True)
    return acceptance


def clear_acceptance(child_session_key: str) -> None:
    from runtime import state_register_db, state_register_mem

    state_register_mem.delete_state(child_session_key, ACCEPTANCE_KEY)
    state_register_db.delete_state(child_session_key, ACCEPTANCE_KEY)


def read_acceptance(child_session_key: str) -> list[str]:
    from runtime import state_register_mem

    value = state_register_mem.get_state(child_session_key, ACCEPTANCE_KEY, []) or []
    return list(value) if isinstance(value, list) else []


def store_current_task(run: SubagentRunRecord, task_text: str) -> None:
    """Persist the exact final task HumanMessage for compression recovery.

    Applies to every child spawn (TaskFlow step and direct sessions_spawn):
    flow_id / step_id are empty strings for non-TaskFlow children, run_id is
    always present. Dual-write mem + DB; fail-open (compression falls back to
    the legacy message anchor when state is unavailable).
    """
    if not task_text or not run.run_id:
        return
    payload = {
        "run_id": str(run.run_id),
        "flow_id": str(run.flow_id or ""),
        "step_id": str(run.step_id or ""),
        "task_text": str(task_text),
        "chars": len(str(task_text)),
        "created_at": time.time(),
    }
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        state_register_mem.set_state(run.child_session_key, StateKey.SUBAGENT_CURRENT_TASK, payload)
        state_register_db.set_state(run.child_session_key, StateKey.SUBAGENT_CURRENT_TASK, payload)
    except Exception:  # noqa: BLE001 - task snapshot is best-effort
        logger.debug("current task snapshot persistence failed", exc_info=True)


def clear_current_task(run: SubagentRunRecord) -> None:
    """Clear the current task snapshot only when it belongs to *run*.

    A chain-reused child session can already hold the NEXT step's snapshot by
    the time the previous run's cleanup runs; never delete another run's task.
    """
    try:
        from runtime import StateKey, state_register_db, state_register_mem

        for register in (state_register_mem, state_register_db):
            stored = register.get_state(run.child_session_key, StateKey.SUBAGENT_CURRENT_TASK, None)
            if isinstance(stored, dict) and str(stored.get("run_id") or "") != str(run.run_id):
                continue
            register.delete_state(run.child_session_key, StateKey.SUBAGENT_CURRENT_TASK)
    except Exception:  # noqa: BLE001 - cleanup is best-effort
        logger.debug("current task snapshot cleanup failed", exc_info=True)
