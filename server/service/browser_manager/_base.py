"""Transport protocol, page record and the shared manager-state declarations."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from config.features import BrowserAgentConfig


class BrowserTransport(Protocol):
    """The slice of :class:`CdpConnection` the manager depends on (fake-able)."""

    @property
    def connected(self) -> bool: ...

    async def start(self, *, timeout: float = ...) -> None: ...

    async def close(self) -> None: ...

    async def call(
        self, method: str, session: str | None = None, *, timeout: float | None = ..., **params: Any
    ) -> dict[str, Any]: ...

    def add_listener(self, listener: Callable[[dict[str, Any]], None]) -> None: ...

    def remove_listener(self, listener: Callable[[dict[str, Any]], None]) -> None: ...


@dataclass
class BrowserPage:
    """One live tab: its CDP session, its owner, its refs and its subscribers."""

    page_id: str
    target_id: str
    cdp_session: str
    session_id: str
    url: str = "about:blank"
    title: str = ""
    #: ref -> locator. A ``path`` chain (list of ``{tag, index, descend}``
    #: steps) walks shadow roots and same-origin frames; a plain string is
    #: the legacy xpath form tests and older callers use.
    refs: dict[str, Any] = field(default_factory=dict)
    nav_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    created_at: float = 0.0
    last_used: float = 0.0
    framers: list[Callable[[BrowserPage, dict[str, Any]], None]] = field(default_factory=list)
    #: Listeners for this page's raw CDP events (method + params), e.g. the
    #: panel following a user-initiated navigation with Page.frameNavigated.
    event_sinks: list[Callable[[BrowserPage, str, dict[str, Any]], None]] = field(
        default_factory=list
    )
    alive: bool = True
    screencasting: bool = False
    #: Passive debug capture (console / JS exceptions / failed requests).
    debug_capture: bool = False
    console_events: list[dict[str, Any]] = field(default_factory=list)
    network_events: list[dict[str, Any]] = field(default_factory=list)
    #: requestId -> {url, method}, so loadingFailed can name its URL.
    network_requests: dict[str, dict[str, str]] = field(default_factory=dict)
    #: requestId -> the live WebSocket entry, so handshake/frames/errors mutate
    #: ONE buffered row instead of appending a row per frame.
    websockets: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: "page" for an ordinary tab, "devtools" for a devtools frontend target.
    kind: str = "page"
    #: For kind="devtools": the target id this frontend inspects.
    devtools_for: str = ""

    def info(self) -> dict[str, Any]:
        """The JSON-safe shape routes and tools report for this page."""
        return {
            "page": self.page_id,
            "url": self.url,
            "title": self.title,
            "session_id": self.session_id,
            "kind": self.kind,
        }


#: The snapshot probe: interactive elements + a readable text excerpt.
#: ``__MAX_ELEMENTS__``/``__MAX_TEXT__`` are substituted before evaluation.
#:
#: The walk pierces OPEN shadow roots and SAME-ORIGIN iframes (a ``srcdoc`` or
#: same-host frame) — a component library's real controls live inside them, and
#: a top-document-only query would report an empty tree. Each element's locator
#: is a ``path`` chain (one step per root hop) instead of an xpath: an xpath
#: cannot cross a shadow boundary or a frame, and ``document.evaluate`` on the
#: top document would silently miss both. Cross-origin frames stay invisible
#: (their ``contentDocument`` is null), which is the documented boundary.


class _BrowserManagerBase:
    """Shared state and cross-mixin hooks — declarations only.

    The responsibilities are split across the mixins below, but they all operate
    on ONE manager's live CDP state. This class declares the attributes and the
    methods each mixin reaches for on the others, so the mixins type-check
    without a back-reference; every declaration is overridden by its real
    implementation (the concrete mixins precede this class in the MRO).
    """

    # Set by ``BrowserManager.__init__``.
    config: BrowserAgentConfig
    _transport: BrowserTransport | None
    _port: int | None
    _pages: dict[str, BrowserPage]

    # Implemented by the lifecycle class / the pool and screencast mixins.
    async def ensure_started(self) -> None: ...
    def page_for(self, session_id: str, page_id: str | None = None) -> BrowserPage: ...
    async def open_page(self, session_id: str, url: str = "about:blank") -> BrowserPage: ...
    def _require_transport(self) -> BrowserTransport: ...
    async def _nudge_paint(self, page: BrowserPage) -> None: ...
    async def _eval_raw(self, page: BrowserPage, expression: str, *, timeout: float) -> Any: ...
    def subscribe_events(
        self, page: BrowserPage, sink: Callable[[BrowserPage, str, dict[str, Any]], None]
    ) -> None: ...
    async def _enable_debug_capture(self, page: BrowserPage) -> None: ...
    def _clear_debug(self, page: BrowserPage) -> None: ...
