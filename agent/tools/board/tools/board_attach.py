"""board_attach tool."""

from __future__ import annotations

from langchain_core.tools import tool

from agent.tools.pub_base import SessionId

from ..access import caller_author, ensure_board_access
from ..artifacts import MAX_ATTACHMENTS_PER_CALL, stage_board_attachments
from ._common import caller_for, json_error, json_ok


@tool("board_attach")
def board_attach(
    board_id: str,
    task_id: str,
    paths: list[str],
    session_id: SessionId = "",
) -> str:
    """Publish files for the caller's own board task under the board attachments store."""
    caller = caller_for(session_id)
    err = ensure_board_access(caller, board_id, task_id, require_owned_task=True)
    if err is not None:
        return err
    raw_paths = [str(p) for p in (paths or []) if str(p or "").strip()]
    if not raw_paths:
        return json_error("at least one file path is required")
    errors: list[str] = []
    if len(raw_paths) > MAX_ATTACHMENTS_PER_CALL:
        errors.append(
            f"only the first {MAX_ATTACHMENTS_PER_CALL} of {len(raw_paths)} paths were processed"
        )
        raw_paths = raw_paths[:MAX_ATTACHMENTS_PER_CALL]
    try:
        staged = stage_board_attachments(
            board_id,
            task_id,
            raw_paths,
            session_id=session_id,
            author=caller_author(caller),
        )
        return json_ok(
            {
                "board_id": board_id,
                "task_id": task_id,
                "attachments": staged["attachments"],
                "errors": [*errors, *staged["errors"]],
            }
        )
    except Exception as exc:  # noqa: BLE001
        return json_error(f"{type(exc).__name__}: {exc}")


board_attach.metadata = {  # type: ignore[attr-defined]
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "workspace",
    "subagent_roles": ["executor"],
}
