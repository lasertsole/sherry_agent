"""Internal ``web_search`` handler — one search surface, two interchangeable backends.

Which backend serves a call is resolved per call:

1. the session's explicit choice (``StateKey.SEARCH_BACKEND``, set from the
   the client-side Model Network panel through ``PUT /sessions/search_backend``);
2. else the global default (``WEB_SEARCH_CONFIG["default_backend"]``);
3. else availability: a default whose provider is not configured switches to the
   other one when THAT is configured. Only "neither is configured" leaves the
   tool unavailable, which is what the stub result says.

Tavily is the richer backend, so it keeps its bounded retry. A Tavily call that
still fails falls back to SearXNG when an instance is configured — and the
session's websocket gets a ``search_backend_fallback`` frame so the client can
say so. SearXNG itself never falls back to Tavily (self-hosted deployments may
have no Tavily key at all), which also keeps the pair from ping-ponging.
"""

import os
import asyncio
import random
from collections.abc import Callable
from typing import Annotated, Any
from loguru import logger
from config.path import load_env
from config.features import TOOLS_TIMEOUTS
from langchain_core.tools import BaseTool
from langgraph.prebuilt.tool_node import InjectedState
from pydantic import BaseModel, Field

from agent.tools.pub_base.tool_utils import instantiate_tool

from .web_search_push import push_search_fallback, push_searxng_cooldown
from .web_search_searxng import (
    consume_searxng_recovery,
    record_searxng_outcome,
    searxng_available,
    searxng_cooling_down,
    searxng_failure_streak,
    searxng_search_outcome,
)

# Bound to the feature registry (single source of truth); names preserved.
WEB_SEARCH_TIMEOUT = TOOLS_TIMEOUTS["web_search_timeout_seconds"]
RETRY_BACKOFF_MIN = TOOLS_TIMEOUTS["web_search_retry_backoff_min_s"]
RETRY_BACKOFF_MAX = TOOLS_TIMEOUTS["web_search_retry_backoff_max_s"]
RETRY_MAX_ATTEMPTS = TOOLS_TIMEOUTS["web_search_retry_max_attempts"]

#: Substrings that identify a dead/invalid Tavily key: retrying cannot help
#: (every attempt would be rejected the same way), so the call goes straight to
#: the fallback backend.
_AUTH_ERROR_MARKERS = ("401", "403", "unauthorized", "forbidden", "invalid api key")

#: Substrings identifying a timeout reported INSIDE an error envelope.
_TIMEOUT_MARKERS = ("timeout", "timed out")


def _tavily_api_key() -> str | None:
    """Read the Tavily key at BUILD time, never at import time.

    (``agent/core.py`` moved its own dotenv work into the assembly step for the
    same reason: importing a tool module must not mutate the process env, and a
    key edited while the process runs should be picked up on the next build.)
    """
    load_env()
    # Secret-class value: TAVILY_API_KEY lives in the gitignored .network.
    return os.getenv("TAVILY_API_KEY")


def tavily_available() -> bool:
    """Whether a Tavily key is configured (no network request is made)."""
    return bool(_tavily_api_key())


class WebSearchSchema(BaseModel):
    query: str = Field(description="The search query to look up on the web.")


def _backoff_delay(attempt: int) -> float:
    delay = RETRY_BACKOFF_MIN * (2**attempt)
    jitter = random.uniform(0, delay)
    return min(delay + jitter, RETRY_BACKOFF_MAX)


def _is_auth_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _AUTH_ERROR_MARKERS)


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    message = str(exc).lower()
    return any(marker in message for marker in _TIMEOUT_MARKERS)


def _failure_reason(exc: BaseException) -> str:
    """The fallback reason code for one failed attempt."""
    if _is_auth_error(exc):
        return "tavily_auth_failed"
    if _is_timeout_error(exc):
        return "tavily_timeout"
    return "tavily_error"


def _error_envelope(result: object) -> BaseException | None:
    """The exception inside a ``{"error": e}`` envelope, else ``None``.

    ``langchain_tavily`` 0.2.x does NOT let a failed request raise: its ``_arun``
    catches everything (only ``ToolException`` propagates) and RETURNS
    ``{"error": e}`` — verified against the installed 0.2.18, where an invalid
    key answered ``{'error': Exception('Error 401: Unauthorized')}``. A retry /
    fallback wrapper that only catches exceptions therefore never fires on a dead
    key, and the model is handed the raw envelope instead of search results.
    Classifying the envelope here is what makes the fallback real.
    """
    if not isinstance(result, dict):
        return None
    error = result.get("error")
    if isinstance(error, BaseException):
        return error
    if error:
        return RuntimeError(str(error))
    return None


def _searxng_serving() -> bool:
    """Whether SearXNG may serve a call NOW: configured AND not cooling down.

    During the failure cooldown the instance reads as "not configured" to the
    resolver, so the existing rules take over naturally: an explicit session
    choice stops counting, a default-searxng deployment with a Tavily key
    switches to Tavily, and the Tavily fallback branch stops aiming at it.
    """
    return searxng_available() and not searxng_cooling_down()


def resolve_preferred_backend(session_id: str) -> str:
    """The backend this call should try first (see the module docstring).

    An explicit choice counts only while its provider is configured: a session
    pinned to SearXNG whose instance was removed from the .env falls back to the
    default resolution instead of answering "SearXNG is not configured".
    """
    explicit = ""
    if session_id:
        from runtime import state_register_mem
        from runtime.session.state_keys import StateKey

        explicit = str(state_register_mem.get_state(session_id, StateKey.SEARCH_BACKEND) or "")
    if explicit == "tavily" and tavily_available():
        return "tavily"
    if explicit == "searxng" and _searxng_serving():
        return "searxng"

    from config.features import WEB_SEARCH_CONFIG

    default = str(WEB_SEARCH_CONFIG["default_backend"] or "tavily").lower()
    if default not in ("tavily", "searxng"):
        default = "tavily"
    if default == "tavily" and not tavily_available() and _searxng_serving():
        return "searxng"
    if default == "searxng" and not _searxng_serving() and tavily_available():
        return "tavily"
    return default


async def _search_via_searxng(query: str, session_id: str) -> str:
    """One SearXNG attempt with the failure breaker around it.

    While the breaker is open the dial is SKIPPED (no timeout tail) and a
    readable stub comes back instead. An expiry observed here is probed for
    real; the OPEN / RECOVERED notices ride the existing fallback frame, fired
    only on transitions this call observed itself.
    """
    from config.features import WEB_SEARCH_CONFIG

    if searxng_cooling_down():
        threshold, cooldown = (
            WEB_SEARCH_CONFIG["searxng_failure_threshold"],
            WEB_SEARCH_CONFIG["searxng_cooldown_seconds"],
        )
        logger.info(
            "web_search: SearXNG cooling down (streak={}, ~{:.0f}s left); dial skipped",
            searxng_failure_streak(),
            cooldown,
        )
        return (
            "SearXNG search is temporarily unavailable: the instance failed "
            f"{threshold} consecutive times, so calls to it are paused for about "
            f"{int(cooldown)} s (it will be probed again automatically). "
            "Use Tavily if configured, or answer without web search."
        )

    recovered = consume_searxng_recovery()
    reachable, text = await asyncio.to_thread(searxng_search_outcome, query)
    record_searxng_outcome(reachable)
    if not reachable and searxng_cooling_down():
        await push_searxng_cooldown(
            session_id,
            opened=True,
            cooldown_seconds=WEB_SEARCH_CONFIG["searxng_cooldown_seconds"],
        )
    elif recovered and reachable:
        await push_searxng_cooldown(session_id, opened=False)
    return text


def _finalize_web_search_tool(tool: BaseTool) -> BaseTool:
    """Pin the one shipped identity every backend branch must share.

    ONE internal handler name across every branch. ``TavilySearch``'s own
    default is ``tavily_search``, which would make the backend swap visible as
    a DIFFERENT internal handler. The model only sees the merged ``web`` tool
    (action ``search``), so this name is an implementation identity, not a
    model-facing tool.

    The keyed branch used to return BEFORE the metadata assignment, so the
    shipped Tavily handler carried neither flag; the finalizer runs for every
    branch, which is what keeps the three products interchangeable.
    """
    tool.name = "web_search"
    tool.handle_tool_error = True
    tool.metadata = {"idempotent": False}
    return tool


def _build_tavily_web_search_tool() -> BaseTool:
    """Tavily: bounded retry + timeout, plus the SearXNG fallback."""
    from langchain_tavily import TavilySearch

    # The input model lives in the submodule (the package re-exports only the
    # tool classes). Importing it loudly is deliberate: a rename upstream must
    # break here, not silently drop the injected session id again.
    from langchain_tavily.tavily_search import TavilySearchInput

    class WebSearchInput(TavilySearchInput):
        """Tavily's own input schema plus the repo's injected session id.

        ``TavilySearch`` is a class-based tool, so it never sees the graph
        state: without this field the tool has NO session id in production
        (LangGraph injects ``InjectedState`` fields only, and the model never
        fills one in), which silently disabled the per-session backend choice
        AND the downgrade notice. Injecting through the input schema is the
        same mechanism the ``@tool``-decorated session-aware tools use, and
        ``tool_call_schema`` strips injected arguments, so the model's view is
        unchanged.
        """

        session_id: Annotated[str, InjectedState("session_id")] = ""

    class BackendAwareTavilySearch(TavilySearch):
        """Tavily with a bounded retry, a timeout, and a SearXNG fallback.

        A SUBCLASS, not a monkeypatched private method: patching
        ``base._arun`` silently dropped the wrapper (and the metadata below)
        the day the library renamed or stopped dispatching through that name.
        Overriding it here fails loudly instead — the override is checked by
        the type system.
        """

        # Tavily's dict on success, a human-readable failure string otherwise
        # (the base declares ``Dict[str, Any]``; the union is deliberate).
        async def _arun(self, *args: Any, **kwargs: Any) -> Any:
            query = str(kwargs.get("query") or (args[0] if args else ""))
            session_id = str(kwargs.get("session_id") or "")
            preferred = resolve_preferred_backend(session_id)
            if preferred == "searxng":
                # The session (or the config) picked the self-hosted backend:
                # it is the primary, and its failures are reported as its own.
                logger.info("web_search: SearXNG preferred (session={})", session_id or "-")
                return await _search_via_searxng(query, session_id)

            call_kwargs = {
                key: value
                for key, value in kwargs.items()
                if key in ("query", "max_results", "search_depth", "topic", "include_domains")
            }
            if not call_kwargs.get("query") and args:
                call_kwargs["query"] = args[0]

            last_error = None
            fallback_reason = "tavily_error"
            for attempt in range(RETRY_MAX_ATTEMPTS):
                try:
                    result = await asyncio.wait_for(
                        super()._arun(**call_kwargs),
                        timeout=WEB_SEARCH_TIMEOUT,
                    )
                    failure = _error_envelope(result)
                except TimeoutError:
                    last_error = f"timed out after {WEB_SEARCH_TIMEOUT}s"
                    fallback_reason = "tavily_timeout"
                    logger.warning(
                        "web_search attempt {}/{} {}",
                        attempt + 1,
                        RETRY_MAX_ATTEMPTS,
                        last_error,
                    )
                except Exception as exc:  # noqa: BLE001 — classified below
                    last_error = str(exc)
                    fallback_reason = _failure_reason(exc)
                    if fallback_reason == "tavily_auth_failed":
                        logger.warning("Tavily rejected the API key; falling back without retries")
                        break
                    logger.warning(
                        "web_search attempt {}/{} failed: {}",
                        attempt + 1,
                        RETRY_MAX_ATTEMPTS,
                        last_error,
                    )
                else:
                    if failure is None:
                        return result
                    # An error ENVELOPE is a failure too (see `_error_envelope`):
                    # classify and retry it exactly like a raise, or a dead key
                    # would be answered with the envelope and never fall back.
                    last_error = str(failure)
                    fallback_reason = _failure_reason(failure)
                    if fallback_reason == "tavily_auth_failed":
                        logger.warning("Tavily rejected the API key; falling back without retries")
                        break
                    logger.warning(
                        "web_search attempt {}/{} failed: {}",
                        attempt + 1,
                        RETRY_MAX_ATTEMPTS,
                        last_error,
                    )

                if attempt < RETRY_MAX_ATTEMPTS - 1:
                    delay = _backoff_delay(attempt)
                    logger.debug("web_search retry in {:.1f}s", delay)
                    await asyncio.sleep(delay)

            if searxng_available():
                logger.info("web_search: falling back to SearXNG ({})", fallback_reason)
                await push_search_fallback(session_id, "searxng", fallback_reason)
                return await _search_via_searxng(query, session_id)

            return (
                f"Web search failed after {RETRY_MAX_ATTEMPTS} attempts. "
                f"Last error: {last_error}. "
                "Please try a more specific query or answer without web search."
            )

    base = instantiate_tool(
        BackendAwareTavilySearch,
        tavily_api_key=_tavily_api_key(),
        max_results=5,
        args_schema=WebSearchInput,
    )
    return _finalize_web_search_tool(base)


def _build_searxng_web_search_tool() -> BaseTool:
    """SearXNG: the self-hosted backend, with its failure breaker."""
    from langchain_core.tools import tool

    class SearxngWebSearchInput(WebSearchSchema):
        """The plain schema plus the injected session id.

        Same mechanism as the keyed branch: the breaker notices need a session
        to push to, and ``tool_call_schema`` strips injected fields so the
        model's view is unchanged.
        """

        session_id: Annotated[str, InjectedState("session_id")] = ""

    @tool("web_search", args_schema=SearxngWebSearchInput)
    async def web_search(query: str, session_id: str = "") -> str:
        """Search the web for information through the configured SearXNG instance."""
        return await _search_via_searxng(query, session_id)

    return _finalize_web_search_tool(web_search)


def _build_unavailable_web_search_tool() -> BaseTool:
    """Neither backend configured: a real tool whose answer says how to fix it."""
    from langchain_core.tools import tool

    @tool("web_search", args_schema=WebSearchSchema)
    def web_search(query: str) -> str:
        """Search the web for information. Currently unavailable due to missing API key or configuration."""
        return (
            "Web search is currently unavailable: neither TAVILY_API_KEY nor SEARXNG_URL is "
            "configured. Configure one in the Model Network panel (or the .env file) and retry, or "
            "answer without web search."
        )

    return _finalize_web_search_tool(web_search)


#: Backend selection table: the FIRST entry whose availability probe returns
#: true builds the tool (Tavily wins when both are configured, matching the
#: historical if/elif order). Probes are lambdas — not direct function
#: references — so they resolve the module globals at CALL time, which keeps
#: ``tavily_available`` / ``searxng_available`` monkeypatchable per test.
_WEB_SEARCH_BUILDERS: tuple[tuple[Callable[[], bool], Callable[[], BaseTool]], ...] = (
    (lambda: tavily_available(), _build_tavily_web_search_tool),
    (lambda: searxng_available(), _build_searxng_web_search_tool),
)


def build_web_search_tool() -> BaseTool:
    """Build the internal search handler over whichever backends are configured."""
    for available, builder in _WEB_SEARCH_BUILDERS:
        if available():
            return builder()
    return _build_unavailable_web_search_tool()
