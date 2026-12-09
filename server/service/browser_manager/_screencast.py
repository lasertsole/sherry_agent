"""Screencast frame/event fan-out for the panel."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from loguru import logger

from server.service.browser_manager.cdp import CdpError
from ._base import BrowserPage, _BrowserManagerBase


class _BrowserScreencastMixin(_BrowserManagerBase):
    """Frame/event fan-out: transport listeners, panel subscriptions, screencast.

    Owns what the panel SEES — the droppable frame channel, the ref-updated
    events, and the paint nudge that gets the first frame out.
    """

    def _on_event(self, message: dict[str, Any]) -> None:
        """Route one transport event to its page (screencast frames fan out)."""
        session = message.get("sessionId")
        if not session:
            return
        page = next(
            (candidate for candidate in self._pages.values() if candidate.cdp_session == session),
            None,
        )
        if page is None:
            return
        method = message.get("method", "")
        if method == "Page.screencastFrame":
            params = message.get("params", {})
            for framer in list(page.framers):
                try:
                    framer(page, params)
                except Exception:  # noqa: BLE001 - a bad subscriber must not kill the feed
                    logger.opt(exception=True).warning("screencast subscriber failed")
        elif method in ("Inspector.detached", "Target.detachedFromTarget"):
            page.alive = False
        for sink in list(page.event_sinks):
            try:
                sink(page, method, message.get("params") or {})
            except Exception:  # noqa: BLE001 - a bad subscriber must not kill the feed
                logger.opt(exception=True).warning("page event subscriber failed")

    def subscribe_frames(
        self, page: BrowserPage, framer: Callable[[BrowserPage, dict[str, Any]], None]
    ) -> None:
        """Register a screencast-frame subscriber for one page."""
        if framer not in page.framers:
            page.framers.append(framer)

    def unsubscribe_frames(
        self, page: BrowserPage, framer: Callable[[BrowserPage, dict[str, Any]], None]
    ) -> None:
        """Drop a screencast-frame subscriber (no-op when absent)."""
        if framer in page.framers:
            page.framers.remove(framer)

    def subscribe_events(
        self, page: BrowserPage, sink: Callable[[BrowserPage, str, dict[str, Any]], None]
    ) -> None:
        """Register a raw-page-event listener (``method`` + ``params``)."""
        if sink not in page.event_sinks:
            page.event_sinks.append(sink)

    def unsubscribe_events(
        self, page: BrowserPage, sink: Callable[[BrowserPage, str, dict[str, Any]], None]
    ) -> None:
        """Drop a raw-page-event listener (no-op when absent)."""
        if sink in page.event_sinks:
            page.event_sinks.remove(sink)

    async def start_screencast(self, session_id: str, page_id: str | None = None) -> dict[str, Any]:
        """Start JPEG frame streaming to subscribers (the panel's picture).

        A freshly loaded page paints nothing new, so no frame arrives until the
        page changes — measured on this host: a static page emitted zero frames
        in 15 s. One tiny DOM touch (:meth:`_nudge_paint`) forces the first
        frame, then real navigation/typing keeps the stream moving.
        """
        page = self.page_for(session_id, page_id)
        transport = self._require_transport()
        await transport.call(
            "Page.startScreencast",
            session=page.cdp_session,
            format="jpeg",
            quality=int(self.config["screencast_quality"]),
            maxWidth=int(self.config["screencast_max_width"]),
            maxHeight=int(self.config["screencast_max_height"]),
            everyNthFrame=1,
            timeout=float(self.config["op_timeout_s"]),
        )
        page.screencasting = True
        await self._nudge_paint(page)
        return {**page.info(), "screencasting": True}

    async def stop_screencast(self, session_id: str, page_id: str | None = None) -> dict[str, Any]:
        """Stop frame streaming for a page (safe when it was never started)."""
        page = self.page_for(session_id, page_id)
        if page.screencasting and self._transport is not None and self._transport.connected:
            try:
                await self._transport.call(
                    "Page.stopScreencast", session=page.cdp_session, timeout=3.0
                )
            except CdpError:
                logger.debug("browser: screencast stop failed (best-effort)", exc_info=True)
                pass
        page.screencasting = False
        return {**page.info(), "screencasting": False}

    async def _nudge_paint(self, page: BrowserPage) -> None:
        """Touch the DOM once so the compositor emits a fresh frame (best effort)."""
        try:
            await self._eval_raw(
                page,
                "void (document.body && (document.body.dataset.sherryPaint = String(Date.now())))",
                timeout=2.0,
            )
        except (CdpError, ValueError, TypeError):
            pass
