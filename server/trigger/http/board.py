"""HTTP routes for the persistent board task queue."""

from __future__ import annotations

from server.trigger.core import app
from server.trigger.http.helpers import bad_request, not_found, ok, read_body


def _board_error(exc: Exception):
    name = type(exc).__name__
    if name == "BoardNotFoundError":
        return not_found(str(exc))
    return bad_request(str(exc))


@app.get("/board/tasks")
async def list_board_tasks_handler(request):
    from agent.tools.board import store_sqlite
    from agent.tools.board.tools._common import public_task

    board_id = str(request.query_params.get("board_id", "") or "").strip()
    column = str(request.query_params.get("column", "") or "").strip() or None
    try:
        limit = int(request.query_params.get("limit", "100") or 100)
    except ValueError:
        limit = 100
    try:
        tasks = store_sqlite.list_tasks(board_id, column=column, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _board_error(exc)
    return ok({"success": True, "board_id": board_id, "tasks": [public_task(t) for t in tasks]})


@app.post("/board/tasks")
async def create_board_task_handler(request):
    from agent.tools.board import store_sqlite
    from agent.tools.board.tools._common import public_task

    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    board_id = str(body.get("board_id") or "").strip()
    title = str(body.get("title") or "").strip()
    if not board_id or not title:
        return bad_request("board_id and title are required")
    try:
        task = store_sqlite.create_task(
            board_id,
            title,
            str(body.get("body") or ""),
            task_id=str(body.get("task_id") or "").strip() or None,
            functional_role=str(body.get("functional_role") or "executor"),
            expert_id=str(body.get("expert_id") or "").strip() or None,
            priority=int(body.get("priority") or 0),
            depends_on=[str(x) for x in (body.get("depends_on") or [])],
            actor="http",
        )
    except Exception as exc:  # noqa: BLE001
        return _board_error(exc)
    return ok({"success": True, "task": public_task(task)})


@app.get("/board/tasks/:task_id")
async def show_board_task_handler(request, path_params):
    from agent.tools.board import store_sqlite
    from agent.tools.board.access import ensure_board_access, resolve_board_caller
    from agent.tools.board.tools._common import public_task

    board_id = str(request.query_params.get("board_id", "") or "").strip()
    task_id = str((path_params or {}).get("task_id") or "").strip()
    caller = resolve_board_caller("")
    err = ensure_board_access(caller, board_id, task_id)
    if err is not None:
        return bad_request(err)
    try:
        task = store_sqlite.get_task(board_id, task_id)
        if task is None:
            return not_found(f"board task not found: {board_id}/{task_id}")
        return ok(
            {
                "success": True,
                "task": public_task(task),
                "comments": store_sqlite.list_task_comments(board_id, task_id),
                "attachments": store_sqlite.list_task_attachments(board_id, task_id),
                "parents": store_sqlite.list_direct_parent_tasks(board_id, task_id),
            }
        )
    except Exception as exc:  # noqa: BLE001
        return _board_error(exc)


@app.patch("/board/tasks/:task_id")
async def move_board_task_handler(request, path_params):
    from agent.tools.board import store_sqlite
    from agent.tools.board.tools._common import public_task

    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    board_id = str(body.get("board_id") or "").strip()
    task_id = str((path_params or {}).get("task_id") or "").strip()
    target = str(body.get("column") or body.get("target") or "").strip()
    expected = body.get("expected_updated_at")
    try:
        task = store_sqlite.move_task(
            board_id,
            task_id,
            target,
            expected_updated_at=float(expected) if expected is not None else None,
            actor=str(body.get("actor") or "http"),
            reason=str(body.get("reason") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        return _board_error(exc)
    return ok({"success": True, "task": public_task(task)})


@app.post("/board/tasks/:task_id/dispatch")
async def dispatch_board_task_handler(request, path_params):
    from agent.tools.board.dispatcher import dispatch_once

    body = read_body(request) or {}
    board_id = str(body.get("board_id") or request.query_params.get("board_id", "") or "").strip()
    task_id = str((path_params or {}).get("task_id") or "").strip()
    if not board_id:
        return bad_request("board_id is required")
    try:
        results = await dispatch_once(board_id, task_id=task_id or None)
    except Exception as exc:  # noqa: BLE001
        return _board_error(exc)
    return ok(
        {
            "success": True,
            "board_id": board_id,
            "results": [
                {
                    "task_id": r.task_id,
                    "status": r.status,
                    "run_id": r.run_id,
                    "error": r.error,
                }
                for r in results
            ],
        }
    )


@app.post("/board/tasks/:task_id/comments")
async def add_board_comment_handler(request, path_params):
    from agent.tools.board import store_sqlite
    from agent.tools.board.access import caller_author, ensure_board_access, resolve_board_caller
    from config.features import COORDINATION

    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    board_id = str(body.get("board_id") or "").strip()
    task_id = str((path_params or {}).get("task_id") or "").strip()
    text = str(body.get("body") or "").strip()
    if not text:
        return bad_request("body is required")
    caller = resolve_board_caller("")
    err = ensure_board_access(caller, board_id, task_id)
    if err is not None:
        return bad_request(err)
    limit = int(COORDINATION["max_text_chars"])
    truncated = len(text) > limit
    text = text[:limit]
    author = str(body.get("author") or "").strip() or caller_author(caller)
    try:
        event_id = store_sqlite.add_task_comment(board_id, task_id, author, text)
    except Exception as exc:  # noqa: BLE001
        return _board_error(exc)
    return ok(
        {
            "success": True,
            "board_id": board_id,
            "task_id": task_id,
            "event_id": event_id,
            "author": author,
            "truncated": truncated,
        }
    )
