"""Session ↔ expert registry bridges."""

from __future__ import annotations

from loguru import logger

from server.trigger.core import app
from server.trigger.http.helpers import bad_request, not_found, ok, read_body
from server.service.session.expert_snapshot import build_expert_snapshot
from server.service.session.from_expert import (
    SessionFromExpertError,
    create_session_from_expert,
)


@app.get("/sessions/<session_id>/expert-snapshot")
async def expert_snapshot_handler(request, path_params):
    from pub.func.validator.session_id import is_safe_session_id

    session_id = str(path_params.get("session_id") or "")
    if not is_safe_session_id(session_id):
        return bad_request("invalid session_id")
    title = str(request.query_params.get("title") or "") if hasattr(request, "query_params") else ""
    return ok({"expert": build_expert_snapshot(session_id, title)})


@app.post("/sessions/from-expert")
async def session_from_expert_handler(request):
    body = read_body(request)
    if body is None:
        return bad_request("JSON body required")
    try:
        result = create_session_from_expert(
            str(body.get("expert_name") or ""),
            session_id=str(body.get("session_id") or "") or None,
            title=str(body.get("title") or "") or None,
        )
    except SessionFromExpertError as exc:
        logger.info("session-from-expert rejected: {}", exc)
        return not_found(str(exc)) if "not registered" in str(exc) else bad_request(str(exc))
    return ok(result)
