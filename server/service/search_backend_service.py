"""Per-session web-search backend choice (``GET/PUT /sessions/search_backend``).

``StateKey.SEARCH_BACKEND`` holds ``"tavily"`` / ``"searxng"``; absent = the
availability-aware global default, resolved per call by the search tool. The
read model also exposes the .network file values, because the Model Network panel owns
those keys and they are withheld from ``GET /env`` / ``GET /network-config``.
"""

from typing import Any

from pub.func.validator import is_safe_session_id
from runtime import StateKey

from server.service.session import settings_kv as kv

#: Backend names the control accepts.
_BACKENDS = ("tavily", "searxng")


def _search_env_view() -> dict[str, Any]:
    """The .network file as the Model Network panel edits it.

    Those keys live in ``.network`` (they moved out of ``.env``) and are
    WITHHELD from ``GET /env`` / ``GET /network-config`` (a dedicated panel owns
    them), so the panel reads them here instead. They are the FILE values — what
    a save would produce and what the next boot reads — while the sibling
    ``searxng`` / ``tavily_available`` fields report what THIS process loaded,
    which is how the panel can say "saved, restart to apply".
    """
    from server.service.config.network import network_file_values

    values = network_file_values()
    return {
        "searxng_url": values.get("SEARXNG_URL", ""),
        "searxng_proxy": values.get("SEARXNG_PROXY", ""),
        "searxng_engines": values.get("SEARXNG_ENGINES", ""),
        "searxng_categories": values.get("SEARXNG_CATEGORIES", ""),
        "searxng_verify_tls": values.get("SEARXNG_VERIFY_TLS", "true").strip().lower()
        not in ("0", "false", "no", "off"),
        #: A Tavily key sits in the file (the VALUE never leaves the server).
        "tavily_key_present": bool(values.get("TAVILY_API_KEY", "").strip()),
    }


def get_search_backend_state(session_id: str) -> dict[str, Any]:
    """The panel's read model: the session's choice, what is effective, and what
    each provider's configuration looks like.

    ``backend`` is the EFFECTIVE next-turn choice — a parked mid-turn selection
    counts (that is what the user just picked), with ``pending`` saying it only
    lands next turn. ``effective`` is what the running tool serves from now,
    i.e. the availability-aware resolution over the LIVE keys.

    An EMPTY session id is legal — Model Network is a settings tab and opens with no
    session too; it then answers the availability + default view (no explicit
    choice to report), which is what the panel's per-provider rows need.
    """
    from agent.tools.web.web_search import resolve_preferred_backend, tavily_available
    from agent.tools.web.web_search_searxng import searxng_status

    if session_id and not is_safe_session_id(session_id):
        raise ValueError("invalid session_id")

    searxng = searxng_status()
    env_view = _search_env_view()
    if not session_id:
        return {
            "backend": None,
            "effective": resolve_preferred_backend(""),
            "pending": False,
            "pending_value": None,
            "tavily_available": tavily_available(),
            "searxng": searxng,
            "env": env_view,
        }

    # A park cannot outlive its turn (restart, missed hook): an idle read settles it.
    if not kv.turn_active(session_id):
        kv.promote_pending_settings_sync(session_id)
    parked, parked_value = kv.pending_value(session_id, StateKey.SEARCH_BACKEND_PENDING)
    chosen = parked_value if parked else kv.read_value(session_id, StateKey.SEARCH_BACKEND)
    chosen = chosen if chosen in _BACKENDS else None
    return {
        "backend": chosen,
        "effective": resolve_preferred_backend(session_id),
        "pending": parked,
        "pending_value": parked_value,
        "tavily_available": tavily_available(),
        "searxng": searxng,
        "env": env_view,
    }


async def apply_search_backend_choice(session_id: str, backend: str | None) -> bool:
    """HTTP entry for ``PUT /sessions/search_backend``; returns ``pending``.

    ``None`` clears the override (back to the availability-aware global
    default). Otherwise the value must be one of the two backend names.
    """
    if backend is not None and backend not in _BACKENDS:
        raise ValueError("'backend' must be 'tavily', 'searxng', or null")

    return await kv.apply_session_choice(
        session_id,
        live_key=StateKey.SEARCH_BACKEND,
        pending_key=StateKey.SEARCH_BACKEND_PENDING,
        value=backend,
        write_live=lambda: kv.write_value(session_id, StateKey.SEARCH_BACKEND, backend),
    )
