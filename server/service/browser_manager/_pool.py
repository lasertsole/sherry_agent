"""Per-session page pool verbs (idle sweep, list/open/close/evict)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from loguru import logger

from server.service.browser_manager.cdp import CdpError
from ._base import BrowserPage, _BrowserManagerBase


class _BrowserPagePoolMixin(_BrowserManagerBase):
    """The page pool: per-session pages, LRU cap, idle sweep.

    A mixin (not a collaborator object) so every method keeps operating on the
    manager's own transport/pages/config — the split is about responsibility,
    not about inventing a second source of truth for live CDP state.
    """

    async def _idle_sweep_loop(self) -> None:
        """Close pages nobody used (or watched) for ``idle_timeout_s``.

        A watched page is never swept: someone has the panel open on it, and
        reading is not "using" it in the ``last_used`` sense.
        """
        while True:
            await asyncio.sleep(max(5.0, float(self.config["idle_sweep_interval_s"])))
            try:
                await self.sweep_idle_pages()
            except Exception:  # noqa: BLE001 - a failed sweep must not kill the loop
                logger.opt(exception=True).warning("browser idle sweep failed")

    async def sweep_idle_pages(self) -> list[str]:
        """Close the idle, unwatched pages; returns the ids that were closed."""
        timeout = float(self.config["idle_timeout_s"])
        if timeout <= 0:
            return []
        now = time.monotonic()
        stale = [
            page
            for page in list(self._pages.values())
            if not page.framers and now - page.last_used > timeout
        ]
        closed: list[str] = []
        for page in stale:
            try:
                await self.close_page(page.session_id, page.page_id)
                closed.append(page.page_id)
            except KeyError:
                continue
        if closed:
            logger.info("Browser idle sweep closed {}", closed)
        return closed

    def list_pages(self, session_id: str) -> list[dict[str, Any]]:
        """Every live page of one session, newest activity first."""
        pages = [page for page in self._pages.values() if page.session_id == session_id]
        pages.sort(key=lambda page: page.last_used, reverse=True)
        return [page.info() for page in pages]

    def page_for(self, session_id: str, page_id: str | None = None) -> BrowserPage:
        """Resolve a session's page: the named one, else its most recent.

        The DEFAULT resolution prefers ordinary pages: a devtools frontend is an
        auxiliary target (kind="devtools") and must never become the implicit
        subject of a navigate / snapshot / click. It is only reached by naming
        it or when nothing else exists.

        :raises KeyError: the session has no page (and none was named).
        """
        if page_id:
            page = self._pages.get(page_id)
            if page is None or page.session_id != session_id:
                raise KeyError(f"unknown page {page_id!r} for this session")
            return page
        candidates = [page for page in self._pages.values() if page.session_id == session_id]
        if not candidates:
            raise KeyError(
                f"session {session_id!r} has no browser page — call browser(action='navigate') first"
            )
        ordinary = [page for page in candidates if page.kind == "page"]
        return max(ordinary or candidates, key=lambda page: page.last_used)

    async def open_page(self, session_id: str, url: str = "about:blank") -> BrowserPage:
        """Create a page for a session (evicting the global LRU when full)."""
        await self.ensure_started()
        transport = self._require_transport()
        await self._evict_lru_if_needed()
        created = await transport.call(
            "Target.createTarget", url=url, timeout=float(self.config["op_timeout_s"])
        )
        attached = await transport.call(
            "Target.attachToTarget",
            targetId=created["targetId"],
            flatten=True,
            timeout=float(self.config["op_timeout_s"]),
        )
        self._counter += 1
        page = BrowserPage(
            page_id=f"p{self._counter}",
            target_id=created["targetId"],
            cdp_session=attached["sessionId"],
            session_id=session_id,
            url=url,
            created_at=time.monotonic(),
            last_used=time.monotonic(),
        )
        await transport.call("Page.enable", session=page.cdp_session)
        await self._enable_debug_capture(page)
        self._pages[page.page_id] = page
        return page

    async def close_page(self, session_id: str, page_id: str | None = None) -> dict[str, Any]:
        """Close one page (the session's default when ``page_id`` is omitted)."""
        page = self.page_for(session_id, page_id)
        target_id = page.target_id
        self._pages.pop(page.page_id, None)
        transport = self._transport
        if transport is not None and transport.connected:
            try:
                await transport.call("Target.closeTarget", targetId=target_id, timeout=3.0)
            except CdpError:
                logger.debug("browser: page close failed (best-effort)", exc_info=True)
                pass
        return {"page": page.page_id, "closed": True}

    async def close_session(self, session_id: str) -> dict[str, Any]:
        """Close every page of one session (session deletion / teardown).

        A no-op with the feature off or the browser never started: the registry
        is keyed by session and nothing else would ever close these pages (the
        LRU only caps the global count).
        """
        pages = [page for page in self._pages.values() if page.session_id == session_id]
        for page in pages:
            self._pages.pop(page.page_id, None)
        transport = self._transport
        if transport is not None and transport.connected:
            for page in pages:
                try:
                    await transport.call("Target.closeTarget", targetId=page.target_id, timeout=3.0)
                except CdpError:
                    logger.debug("browser: session page close failed (best-effort)", exc_info=True)
                    pass
        return {"session_id": session_id, "closed": len(pages)}

    async def _evict_lru_if_needed(self) -> None:
        """Keep the page count under ``max_pages`` by closing the stalest page."""
        while len(self._pages) >= int(self.config["max_pages"]):
            stalest = min(self._pages.values(), key=lambda page: page.last_used)
            self._pages.pop(stalest.page_id, None)
            transport = self._transport
            if transport is not None and transport.connected:
                try:
                    await transport.call(
                        "Target.closeTarget", targetId=stalest.target_id, timeout=3.0
                    )
                except CdpError:
                    logger.debug("browser: LRU evict failed (best-effort)", exc_info=True)
                    pass
