"""Shared Robyn HTTP response helpers.

``server/trigger/http/subagent.py`` and ``server/trigger/http/cron.py``
previously carried identical private ``_to_text_response`` / ``_ok`` /
``_bad_request`` / ``_not_found`` / ``_read_body`` sets, and
``server/trigger/http/skills.py`` a matching ``_json_response``. They are
extracted here verbatim; each endpoint module re-exports them under its
original private names so call sites (and tests that patch those names) are
unaffected.
"""

import json

from loguru import logger
from robyn import Response


def to_text_response(status_code: int, payload: dict) -> Response:
    """Build a JSON Robyn Response."""
    return Response(
        status_code=status_code,
        headers={"Content-Type": "application/json"},
        description=json.dumps(payload, ensure_ascii=False),
    )


def ok(payload: dict) -> Response:
    return to_text_response(200, payload)


def bad_request(message: str) -> Response:
    return to_text_response(400, {"success": False, "message": message})


def not_found(message: str) -> Response:
    return to_text_response(404, {"success": False, "message": message})


def failure_detail(error: Exception) -> str:
    """Public-safe failure detail for a response body.

    Client-contract errors (``ValueError``, raised deliberately by handlers for
    bad input) keep their message — the UI surfaces that text. Anything else is
    reported as the exception class name only: a response must not leak
    internal paths/state, while the caller's ``logger.exception`` keeps the
    full detail for debugging.
    """
    return str(error) if isinstance(error, ValueError) else type(error).__name__


def read_body(request) -> dict | None:
    """Parse a JSON request body defensively.

    ``request.json()`` is the primary path. It rejects a BYTES body (the Robyn
    test client builds ``Request`` from encoded bytes) with a TypeError, while a
    real server hands over text; the fallback decodes the raw body so the two
    environments accept the same payload.
    """
    try:
        body = request.json()
    except Exception as exc:
        logger.debug("request body not JSON; falling back to raw decode: {}", exc)
        body = None
    if isinstance(body, dict):
        return body
    raw = getattr(request, "body", "")
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", "replace")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def query_int(
    query,
    key: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """
    Read an integer query parameter, clamped to the given bounds.

    Robyn's ``QueryParams.get`` casts its default argument to ``str`` and raises
    ``TypeError`` for anything else, so the obvious ``int(q.get(key, 500))`` form
    always raised and the surrounding ``except`` quietly produced the fallback —
    the parameter was accepted but never honored (`/knowledge-graph` max_depth /
    max_nodes, `/logs` lines). Pass the fallback as the string it really is and
    convert here.

    @param query Robyn ``request.query_params`` (or an equivalent mapping).
    @param key Parameter name.
    @param default Value used when the parameter is missing or unparsable.
    @param minimum Optional inclusive lower bound.
    @param maximum Optional inclusive upper bound.
    @returns The parsed (and clamped) integer.
    """
    try:
        value = int(query.get(key, str(default)))
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value
