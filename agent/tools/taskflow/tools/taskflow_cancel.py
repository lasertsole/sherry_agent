"""taskflow_cancel: cancel the flow (openclaw requestCancel / cancel)."""

from langchain_core.tools import tool
from loguru import logger

from ..config import StepStatus, TaskFlowStatus
from ..registry import store_sqlite
from ..progress_push import push_taskflow_progress
from ..registry.store_sqlite import FlowConflictError, FlowNotFoundError
from ._shared import conflict_error, is_terminal, not_found_error, step_status, terminal_error
from agent.tools.pub_base import SessionId


@tool("taskflow_cancel")
async def taskflow_cancel(
    flow_id: str,
    reason: str = "",
    expected_revision: int | None = None,
    session_id: SessionId = "",
    rollback_files: bool = True,
) -> str:
    """Cancel the flow; terminal, no further mutations are accepted.

    Records the cancellation reason in the flow state. Already-dispatched
    child sessions keep running; their results are still deliverable via
    taskflow_resume until the flow was cancelled. Pass expected_revision to
    fail fast on concurrent writers. By default the files changed during the
    flow are rolled back to its start checkpoint (best-effort, fail-open);
    pass ``rollback_files=False`` to keep every file as it is.
    """
    flow_id = (flow_id or "").strip()
    if not flow_id:
        return "Error: flow_id is required"

    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return not_found_error(flow_id)
    if is_terminal(flow["status"]):
        return terminal_error(flow_id, flow["status"])

    revision = (
        int(expected_revision) if expected_revision is not None else flow["expected_revision"]
    )

    state = dict(flow["state"])
    if reason:
        state["cancel_reason"] = reason

    # Steps that never produced a result are cancelled with the flow: their DAG
    # status must not keep saying ready/dispatched/blocked after the flow is
    # terminal. Steps already done stay done (their work happened).
    cancelled_steps = 0
    steps = list(state.get("steps") or [])
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step_status(step) in (StepStatus.DONE.value, StepStatus.CANCELLED.value):
            continue
        step["status"] = str(StepStatus.CANCELLED)
        step["cancel_reason"] = reason or "flow cancelled"
        cancelled_steps += 1
    if steps:
        state["steps"] = steps

    try:
        updated = await store_sqlite.update_flow(
            flow_id,
            revision,
            session_id=session_id,
            state=state,
            wait=None,
            status=TaskFlowStatus.CANCELLED.value,
            terminal_reason="cancelled",
        )
    except FlowConflictError as exc:
        return conflict_error(exc)
    except FlowNotFoundError:
        return not_found_error(flow_id)

    rollback_note = ""
    if rollback_files:
        # Only after the CAS succeeded: a losing writer must not roll back files.
        from ._rollback import format_rollback_note, rollback_flow_files

        try:
            result = await rollback_flow_files(flow_id, session_id, state)
        except Exception as exc:  # noqa: BLE001 - rollback is strictly best-effort
            logger.warning("TaskFlow '{}': file rollback failed (fail-open): {}", flow_id, exc)
            result = {"restored": False, "reason": f"error:{type(exc).__name__}"}
        rollback_note = format_rollback_note(result)

    from ._shared import cleanup_flow_chain_sessions, notify_flow_todos_cancelled

    await cleanup_flow_chain_sessions(state)
    await notify_flow_todos_cancelled(session_id, flow_id)
    await push_taskflow_progress(session_id)
    return (
        f"TaskFlow cancelled: flow_id={flow_id}, revision={updated['expected_revision']}, "
        f"status={updated['status']}, steps_cancelled={cancelled_steps}{rollback_note}"
    )
