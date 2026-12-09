"""The concrete manager: MRO assembly, lazy launch, shutdown."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any

from loguru import logger

from config.features import BROWSER_AGENT, BrowserAgentConfig
from server.service.browser_manager.cdp import (
    CdpConnection,
    CdpError,
    launch_browser,
    resolve_executable,
)
from ._base import BrowserPage, BrowserTransport
from ._debug_capture import _BrowserDebugCaptureMixin
from ._interaction import _BrowserInteractionMixin
from ._pool import _BrowserPagePoolMixin
from ._screencast import _BrowserScreencastMixin


class BrowserManager(
    _BrowserDebugCaptureMixin,
    _BrowserInteractionMixin,
    _BrowserScreencastMixin,
    _BrowserPagePoolMixin,
):
    """The process-wide browser: lazy launch, per-session pages, bounded verbs."""

    def __init__(
        self,
        config: BrowserAgentConfig | None = None,
        *,
        launcher: Callable[..., Any] = launch_browser,
        transport_factory: Callable[..., BrowserTransport] = CdpConnection,
    ) -> None:
        self.config = config if config is not None else BROWSER_AGENT
        self._launcher = launcher
        self._transport_factory = transport_factory
        self._transport: BrowserTransport | None = None
        self._pid: int | None = None
        #: Debug port, kept in-process: only devtools frontend URLs are built from it.
        self._port: int | None = None
        self._start_lock = asyncio.Lock()
        self._pages: dict[str, BrowserPage] = {}
        self._counter = 0
        self._sweeper: asyncio.Task | None = None

    @property
    def enabled(self) -> bool:
        """True when the feature is switched on (tools/routes exist)."""
        return bool(self.config["enabled"])

    @property
    def running(self) -> bool:
        """True while a transport is connected to a live browser."""
        return self._transport is not None and self._transport.connected

    def status(self) -> dict[str, Any]:
        """The panel's / the tools' view: never the debug port."""
        return {
            "enabled": self.enabled,
            "running": self.running,
            "pid": self._pid,
            "pages": len(self._pages),
            "sessions": len({page.session_id for page in self._pages.values()}),
        }

    async def ensure_started(self) -> None:
        """Launch Chromium and connect on first use (idempotent, serialized)."""
        if self.running:
            return
        async with self._start_lock:
            if self.running:
                return
            started = time.monotonic()
            executable = resolve_executable(
                self.config["executable"], self.config["executable_candidates"]
            )
            launched = await self._launcher(
                executable=executable,
                headless=bool(self.config["headless"]),
                user_data_dir=self.config["user_data_dir"],
                timeout_s=float(self.config["launch_timeout_s"]),
            )
            transport = self._transport_factory(launched.ws_url)
            await transport.start(timeout=float(self.config["launch_timeout_s"]))
            transport.add_listener(self._on_event)
            self._transport = transport
            self._pid = launched.pid
            if self._sweeper is None or self._sweeper.done():
                self._sweeper = asyncio.create_task(self._idle_sweep_loop())
            self._port = launched.port
            logger.info(
                "browser launched: pid={} executable={} headless={} in {:.0f}ms",
                launched.pid,
                executable,
                bool(self.config["headless"]),
                (time.monotonic() - started) * 1000.0,
            )

    async def shutdown(self) -> None:
        """Close every page, the browser and the transport (idempotent)."""
        if self._sweeper is not None:
            self._sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._sweeper
            self._sweeper = None
        transport = self._transport
        pid = self._pid
        self._transport = None
        self._pid = None
        self._port = None
        self._pages.clear()
        if transport is None:
            return
        logger.info("browser shutdown: closing pid={}", pid)
        try:
            await transport.call("Browser.close", timeout=3.0)
        except Exception:  # noqa: BLE001 - a dead browser is already the goal
            logger.debug("Browser.close failed during shutdown (already gone?)")
        await transport.close()

    def _require_transport(self) -> BrowserTransport:
        if self._transport is None or not self._transport.connected:
            raise CdpError("the browser is not running — the feature may be disabled")
        return self._transport


# ------------------------------------------------------------------ singleton

_manager: BrowserManager | None = None
#: Guards the first construction (see get_browser_manager).
