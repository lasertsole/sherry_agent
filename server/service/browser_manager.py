"""The browser manager: one Chromium, pages per session, the agent's verbs.

Process singleton (the server runs single-process): ``get_browser_manager()``
returns the one instance, which launches Chromium lazily on the first use and
keeps the pages in a registry keyed by ``page_id``. A page belongs to a SHERRY
session; the newest page of a session is its default handle, so the agent's
tools can omit the ``page`` argument.

Design points:

* one Chromium per process; ``status()`` reports the page count, never the
  debug port.
* the panel is a SECOND independent CDP client; nothing here locks reads,
  only navigation (a per-page ``asyncio.Lock``), so a person can keep using the
  page while the agent works.
* every operation is bounded (timeouts, element/text caps, screenshot size
  cap) and reports ``truncated`` instead of hanging.
* Refs — a snapshot assigns ``eN`` handles and stores ``ref -> locator`` on the
  SERVER (cleared on navigation). A locator is a ``{tag, index, descend}``
  chain (one step per root hop, so it walks open shadow roots and same-origin
  frames); a bare xpath string is the legacy form. ``browser(action='click',
  ref=...)`` resolves through that map, so a click is a plain typed call, not an
  opaque script.
"""

from __future__ import annotations

import asyncio
import threading
import contextlib
import base64
import json
import os
import signal
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from collections.abc import Callable

from loguru import logger

from pub.func.message.text_limits import MAX_INLINE_TEXT_CHARS
from config.features import BROWSER_AGENT, BrowserAgentConfig
from config.path import SESSIONS_DIR, TEMP_DIR
from runtime.session.project_dir import current_project_dir
from server.service.browser_cdp import (
    CdpConnection,
    CdpError,
    launch_browser,
    resolve_executable,
)

__all__ = ["BrowserManager", "BrowserPage", "get_browser_manager", "reset_browser_manager"]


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
_SNAPSHOT_JS = r"""
(() => {
  const MAX = __MAX_ELEMENTS__;
  const MAXTEXT = __MAX_TEXT__;
  const winOf = (el) => (el.ownerDocument && el.ownerDocument.defaultView) || null;
  const visible = (el) => {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    const win = winOf(el);
    const style = win ? win.getComputedStyle(el) : null;
    if (!style) return true;
    return style.visibility !== 'hidden' && style.display !== 'none';
  };
  // One step per root hop: ``root.querySelectorAll(tag)[index]`` reproduces the
  // element inside that root; ``descend`` is how to enter the NEXT root (the
  // host's shadowRoot, or a same-origin frame's contentDocument).
  const deepPathOf = (el) => {
    const chain = [];
    let node = el;
    let descend = null;
    while (node && node.nodeType === 1) {
      const root = node.getRootNode();
      const tag = node.tagName.toLowerCase();
      const pool = root.querySelectorAll ? root.querySelectorAll(tag) : null;
      const index = pool ? Array.prototype.indexOf.call(pool, node) : -1;
      if (index < 0) return null;
      chain.push({tag, index, descend});
      descend = null;
      if (root.nodeType === 11 && root.host) {
        node = root.host;
        descend = 'shadow';
      } else if (root.nodeType === 9 && root.defaultView && root.defaultView.frameElement) {
        node = root.defaultView.frameElement;
        descend = 'frame';
      } else {
        break;
      }
    }
    return chain.reverse();
  };
  const nameOf = (el) => String(
    el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
    el.getAttribute('alt') || el.innerText || el.value ||
    el.getAttribute('title') || ''
  ).trim().replace(/\s+/g, ' ').slice(0, 140);
  const SELECTOR = 'a,button,input,select,textarea,summary,' +
    '[role="button"],[role="link"],[role="tab"],[role="menuitem"],' +
    '[contenteditable="true"],[onclick]';
  const elements = [];
  let truncated = false;
  let count = 0;
  // Breadth-first over the accessible roots: the top document first (so a
  // plain page's refs keep their order), then each same-origin frame and each
  // open shadow root in document order.
  const roots = [document];
  const seen = new Set();
  for (let i = 0; i < roots.length && !truncated; i += 1) {
    const root = roots[i];
    if (!root || seen.has(root)) continue;
    seen.add(root);
    for (const el of root.querySelectorAll(SELECTOR)) {
      if (!visible(el)) continue;
      const path = deepPathOf(el);
      if (!path) continue;
      if (count >= MAX) { truncated = true; break; }
      count += 1;
      elements.push({
        ref: 'e' + count,
        path,
        tag: el.tagName.toLowerCase(),
        type: el.type || null,
        role: el.getAttribute('role') || null,
        name: nameOf(el),
        value: (typeof el.value === 'string') ? el.value.slice(0, 140) : null,
        href: el.href ? String(el.href).slice(0, 300) : null,
        checked: (typeof el.checked === 'boolean') ? el.checked : null,
      });
    }
    if (truncated) break;
    for (const frame of root.querySelectorAll('iframe,frame')) {
      let doc = null;
      try { doc = frame.contentDocument; } catch (e) { doc = null; }
      if (doc) roots.push(doc);
    }
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot && !seen.has(node.shadowRoot)) roots.push(node.shadowRoot);
    }
  }
  const text = String(document.body ? document.body.innerText : '')
    .replace(/\n{3,}/g, '\n\n').slice(0, MAXTEXT);
  return JSON.stringify({
    url: location.href,
    title: document.title,
    text,
    elements,
    truncated,
  });
})()
"""

#: Resolves a snapshot ref's ``path`` chain to its element. Used by every
#: element verb and by ``drag``'s target, so a ref works across an open shadow
#: boundary and a same-origin frame exactly like one in the top document.
_DEEP_RESOLVE_JS = (
    "(function(chain){ let root = document; let el = null;"
    " for (const step of chain) {"
    "   if (!root || !root.querySelectorAll) return null;"
    "   const pool = root.querySelectorAll(step.tag);"
    "   el = pool[step.index] || null;"
    "   if (!el) return null;"
    "   if (step.descend === 'shadow') root = el.shadowRoot;"
    "   else if (step.descend === 'frame') {"
    "     try { root = el.contentDocument; } catch (e) { root = null; }"
    "   } else root = null;"
    " }"
    " return el; })"
)

#: Element-verb JS bodies. Each runs inside ``_eval_element``'s wrapper with
#: ``el`` bound to the snapshot ref's element; ``__TOKEN__`` placeholders are
#: filled by :func:`_render_js` (JSON-encoded) and every body returns ONE JSON
#: string. Keeping them here (instead of inline f-strings per verb) is what
#: makes the per-verb code readable and reviewable.
_ELEMENT_CLICK_JS = (
    " el.scrollIntoView({block:'center', inline:'center'}); el.click();"
    " return JSON.stringify({ok:true, tag: String(el.tagName).toLowerCase(),"
    " text: String(el.innerText || el.value || '').trim().slice(0,120)});"
)
#: Centre of a node in the TOP document's viewport coordinates. Scrolling runs
#: OUTERMOST frame first (scrolling an outer frame moves the inner frame's rect)
#: and every frame rect is measured AFTER all scrolling, so the accumulated
#: offset can never be stale. Shadow content needs no offset (it shares its
#: host's viewport). Returns ``{x, y}`` from inside a ``(node) => { … }`` body.
_TOP_VIEWPORT_POINT_JS = (
    " const frames = [];"
    " let win = node.ownerDocument && node.ownerDocument.defaultView;"
    " while (win && win.frameElement) {"
    "   frames.push(win.frameElement);"
    "   win = win.frameElement.ownerDocument.defaultView;"
    " }"
    " for (let i = frames.length - 1; i >= 0; i -= 1)"
    "   frames[i].scrollIntoView({block:'center', inline:'center'});"
    " node.scrollIntoView({block:'center', inline:'center'});"
    " const r = node.getBoundingClientRect();"
    " let x = r.left + r.width / 2, y = r.top + r.height / 2;"
    " for (const fr of frames) {"
    "   const frr = fr.getBoundingClientRect();"
    "   x += frr.left + fr.clientLeft; y += frr.top + fr.clientTop;"
    " }"
    " return {x, y};"
)
_ELEMENT_POINT_JS = (
    " const vp = (node) => {" + _TOP_VIEWPORT_POINT_JS + " };"
    " const p = vp(el);"
    " return JSON.stringify({ok:true, x: p.x, y: p.y,"
    " tag: String(el.tagName).toLowerCase()});"
)
_ELEMENT_SELECT_JS = (
    " if (String(el.tagName).toLowerCase() !== 'select')"
    "   return JSON.stringify({ok:false, reason:'not a <select> element'});"
    " el.scrollIntoView({block:'center', inline:'center'});"
    " const wanted = __VALUE__;"
    " const wantedLabel = __LABEL__;"
    " const wantedIndex = __INDEX__;"
    " const options = Array.from(el.options || []);"
    " let hit = null;"
    " if (wantedIndex !== null) hit = options[wantedIndex] || null;"
    " else if (wanted !== null) hit = options.find(o => o.value === wanted) || null;"
    " else if (wantedLabel !== null)"
    "   hit = options.find(o => String(o.label || o.text || '').trim() === wantedLabel)"
    "      || null;"
    " if (!hit) return JSON.stringify({ok:false, reason:'no matching option',"
    " count: options.length});"
    " if (!el.multiple) for (const o of options) o.selected = false;"
    " hit.selected = true;"
    " el.dispatchEvent(new Event('input', {bubbles:true}));"
    " el.dispatchEvent(new Event('change', {bubbles:true}));"
    " return JSON.stringify({ok:true, value: hit.value,"
    " label: String(hit.label || hit.text || '').trim()});"
)
_ELEMENT_CHECK_JS = (
    " const tag = String(el.tagName).toLowerCase();"
    " const type = String(el.type || '').toLowerCase();"
    " if (tag !== 'input' || (type !== 'checkbox' && type !== 'radio'))"
    "   return JSON.stringify({ok:false, reason:'not a checkbox or radio'});"
    " const want = __CHECKED__;"
    " if (el.checked === want) return JSON.stringify({ok:true, checked: el.checked,"
    " changed: false});"
    " if (type === 'radio' && !want)"
    "   return JSON.stringify({ok:false, reason:'a radio cannot be unchecked directly'});"
    " el.scrollIntoView({block:'center', inline:'center'});"
    " el.click();"
    " return JSON.stringify({ok:true, checked: el.checked, changed: true});"
)
_ELEMENT_DRAG_JS = (
    " const vp = (node) => {" + _TOP_VIEWPORT_POINT_JS + " };"
    " const tgt = __TARGET_EXPR__;"
    " if (!tgt) return JSON.stringify({ok:false, reason:'target missing'});"
    " const a = vp(el);"
    " const b = vp(tgt);"
    " const visible = a.x >= 0 && a.y >= 0 && a.x <= innerWidth && a.y <= innerHeight;"
    " if (!visible) return JSON.stringify({ok:false,"
    "   reason:'the drag source is outside the viewport'});"
    " return JSON.stringify({ok:true, sx: a.x, sy: a.y, tx: b.x, ty: b.y});"
)
_ELEMENT_INFO_JS = (
    " const r = el.getBoundingClientRect();"
    " const limit = __LIMIT__;"
    " const attrName = __ATTR__;"
    " return JSON.stringify({ok:true, url: location.href,"
    " text: String(el.innerText || el.textContent || '').slice(0, limit),"
    " html: String(el.outerHTML || '').slice(0, limit),"
    " value: el.value === undefined ? null : String(el.value),"
    " attr: attrName === null ? null : el.getAttribute(attrName),"
    " rect: {x: r.left, y: r.top, width: r.width, height: r.height},"
    " tag: String(el.tagName).toLowerCase()});"
)
_ELEMENT_STATE_JS = (
    " const r = el.getBoundingClientRect();"
    " const win = el.ownerDocument && el.ownerDocument.defaultView;"
    " const cs = win ? win.getComputedStyle(el) : getComputedStyle(el);"
    " const visible = !!(r.width && r.height)"
    "   && cs.visibility !== 'hidden' && cs.display !== 'none';"
    " const tag = String(el.tagName).toLowerCase();"
    " const editable = !el.disabled && !el.readOnly"
    "   && (tag === 'input' || tag === 'textarea' || el.isContentEditable);"
    " const states = {visible: visible, hidden: !visible,"
    "   enabled: !el.disabled, disabled: !!el.disabled,"
    "   checked: !!el.checked, unchecked: !el.checked,"
    "   editable: editable,"
    "   focused: !!(el.ownerDocument && el.ownerDocument.activeElement === el)};"
    " const wanted = __STATE__;"
    " return JSON.stringify({ok:true, value: !!states[wanted]});"
)

#: Wait conditions, evaluated through ``_eval_raw`` (no element ref binding).
#: A ref-based wait; ``__REF_EXPR__`` is the ref's expression (a chain resolver
#: or a legacy xpath), so it works on deep elements like every other verb.
_WAIT_VISIBLE_JS = (
    "(() => { const el = __REF_EXPR__;"
    " if (!el) return false; const r = el.getBoundingClientRect();"
    " const win = el.ownerDocument && el.ownerDocument.defaultView;"
    " const cs = win ? win.getComputedStyle(el) : getComputedStyle(el);"
    " return !!(r.width && r.height) && cs.visibility !== 'hidden'"
    "   && cs.display !== 'none'; })()"
)
_WAIT_SELECTOR_JS = (
    "(() => { const el = document.querySelector(__SELECTOR__);"
    " if (!el) return false; const r = el.getBoundingClientRect();"
    " const cs = getComputedStyle(el);"
    " return !!(r.width && r.height) && cs.visibility !== 'hidden'"
    "   && cs.display !== 'none'; })()"
)
_WAIT_TEXT_JS = "(() => document.body && document.body.innerText.includes(__TEXT__))()"


def _render_js(template: str, **values: Any) -> str:
    """Fill ``__TOKEN__`` placeholders with JSON-encoded values.

    JSON encoding (not ``str``) is what keeps a user-supplied selector, label
    or text from breaking out of its JS string literal.
    """
    for key, value in values.items():
        template = template.replace(f"__{key.upper()}__", json.dumps(value))
    return template


#: Key name -> (code, windowsVirtualKeyCode). Enough for the form/scroll verbs.
_KEY_TABLE: dict[str, tuple[str, int]] = {
    "Enter": ("Enter", 13),
    "Tab": ("Tab", 9),
    "Escape": ("Escape", 27),
    "Backspace": ("Backspace", 8),
    "Delete": ("Delete", 46),
    "ArrowUp": ("ArrowUp", 38),
    "ArrowDown": ("ArrowDown", 40),
    "ArrowLeft": ("ArrowLeft", 37),
    "ArrowRight": ("ArrowRight", 39),
    "PageUp": ("PageUp", 33),
    "PageDown": ("PageDown", 34),
    "Home": ("Home", 36),
    "End": ("End", 35),
    "Space": ("Space", 32),
}

#: Payload keys each raw input kind may carry (anything else is dropped).
_INPUT_KEYS: dict[str, tuple[str, ...]] = {
    "mouse": ("type", "x", "y", "button", "clickCount", "modifiers", "buttons", "pointerType"),
    "wheel": ("x", "y", "deltaX", "deltaY", "modifiers"),
    "key": (
        "type",
        "key",
        "code",
        "text",
        "windowsVirtualKeyCode",
        "nativeVirtualKeyCode",
        "modifiers",
        "autoRepeat",
    ),
}

#: Longest JSON-serialized evaluate result served back (BROWSER_AGENT cap).
_EVALUATE_MAX_CHARS = MAX_INLINE_TEXT_CHARS


def _png_size(png: bytes) -> tuple[int, int] | None:
    """Width/height from a PNG IHDR, or ``None`` when the bytes are not a PNG."""
    if len(png) < 24 or png[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", png[16:24])
    return width, height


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


class _BrowserDebugCaptureMixin(_BrowserManagerBase):
    """Passive debugging: console, JS exceptions and failed network requests.

    The CDP domains (``Runtime`` / ``Network`` / ``Log``) are enabled per page
    and the events land in per-page ring buffers. Only failures are kept on the
    network side (status >= 400 or ``loadingFailed``) and headers/body are never
    read, so the buffer cannot become a cookie/credential sink.

    The capture is fail-open and switchable: a domain that refuses to enable, a
    malformed event or a page that navigates away only costs buffered entries.
    """

    def _debug_capture_enabled(self) -> bool:
        """Live switch: sherry.jsonc App Config, with the env as an override.

        Read per call (the file is tiny) so the 应用配置 entry applies without a
        restart; an explicit ``SHERRY_BROWSER_DEBUG_CAPTURE`` still wins for a
        single launch. The built-in config value is only the last-resort
        fallback (tests / a broken settings file).
        """
        raw = os.environ.get("SHERRY_BROWSER_DEBUG_CAPTURE", "").strip().lower()
        if raw:
            return raw not in ("0", "false", "no", "off")
        try:
            from config.sherry_settings import get_sherry_setting

            return bool(get_sherry_setting("browser.debug_capture"))
        except Exception:  # noqa: BLE001 - a broken config must not kill capture
            return bool(self.config.get("debug_capture", 1))

    def _debug_limit(self) -> int:
        return max(1, int(self.config.get("debug_buffer_max", 200)))

    async def _enable_debug_capture(self, page: BrowserPage) -> None:
        """Enable the CDP domains for one ordinary page (once)."""
        if page.kind != "page" or page.debug_capture or not self._debug_capture_enabled():
            return
        page.debug_capture = True
        self.subscribe_events(page, self._debug_sink)
        transport = self._require_transport()
        for method in ("Runtime.enable", "Network.enable", "Log.enable"):
            try:
                await transport.call(
                    method,
                    session=page.cdp_session,
                    timeout=float(self.config["op_timeout_s"]),
                )
            except Exception:  # noqa: BLE001 - capture is advisory, the page is not
                logger.debug("browser: {} failed (capture continues)", method, exc_info=True)

    def _clear_debug(self, page: BrowserPage) -> None:
        page.console_events.clear()
        page.network_events.clear()
        page.network_requests.clear()
        page.websockets.clear()

    @staticmethod
    def _push(buffer: list[dict[str, Any]], item: dict[str, Any], limit: int) -> None:
        buffer.append(item)
        if len(buffer) > limit:
            del buffer[: len(buffer) - limit]

    @staticmethod
    def _remote_text(value: object, *, limit: int = 500) -> str:
        """A console argument's readable text (``RemoteObject`` shapes)."""
        if not isinstance(value, dict):
            return str(value)[:limit]
        raw = value.get("value")
        if raw is not None:
            return str(raw)[:limit]
        special = value.get("unserializableValue")
        if special is not None:
            return str(special)[:limit]
        description = value.get("description")
        if description:
            return str(description)[:limit]
        preview = value.get("preview")
        if isinstance(preview, dict):
            properties = preview.get("properties") or []
            rendered = ", ".join(
                f"{item.get('name')}: {item.get('value')}"
                for item in properties[:20]
                if isinstance(item, dict)
            )
            if rendered:
                return rendered[:limit]
        return str(value.get("type") or "")[:limit]

    def _debug_sink(self, page: BrowserPage, method: str, params: dict[str, Any]) -> None:
        """Buffer one raw CDP event (called on the server loop)."""
        try:
            limit = self._debug_limit()
            if method == "Runtime.consoleAPICalled":
                raw_type = str(params.get("type") or "log")
                level = {
                    "warning": "warn",
                    "assert": "error",
                    "error": "error",
                    "debug": "debug",
                }.get(raw_type, "info")
                text = " ".join(
                    self._remote_text(arg) for arg in (params.get("args") or [])[:30]
                ).strip()
                self._push(
                    page.console_events,
                    {
                        "kind": "console",
                        "level": level,
                        "type": raw_type,
                        "text": text[:2000],
                    },
                    limit,
                )
            elif method == "Runtime.exceptionThrown":
                details = params.get("exceptionDetails") or {}
                if not isinstance(details, dict):
                    return
                exception = details.get("exception") or {}
                description = (
                    self._remote_text(exception, limit=1000)
                    if isinstance(exception, dict)
                    else str(exception)[:1000]
                )
                text = str(details.get("text") or "Uncaught exception")
                if description and description not in text:
                    text = f"{text}: {description}"
                stack = []
                trace = details.get("stackTrace") or {}
                for frame in (trace.get("callFrames") or [])[:10]:
                    if not isinstance(frame, dict):
                        continue
                    stack.append(
                        {
                            "function": str(frame.get("functionName") or ""),
                            "url": str(frame.get("url") or ""),
                            "line": int(frame.get("lineNumber") or 0) + 1,
                            "column": int(frame.get("columnNumber") or 0) + 1,
                        }
                    )
                self._push(
                    page.console_events,
                    {
                        "kind": "exception",
                        "level": "error",
                        "type": "exception",
                        "text": text[:2000],
                        "url": str(details.get("url") or ""),
                        "line": int(details.get("lineNumber") or 0) + 1,
                        "column": int(details.get("columnNumber") or 0) + 1,
                        "stack": stack,
                    },
                    limit,
                )
            elif method == "Log.entryAdded":
                entry = params.get("entry") or {}
                if not isinstance(entry, dict):
                    return
                raw_level = str(entry.get("level") or "info")
                level = "warn" if raw_level == "warning" else raw_level
                self._push(
                    page.console_events,
                    {
                        "kind": "log",
                        "level": "info" if level == "verbose" else level,
                        "type": str(entry.get("source") or "log"),
                        "text": str(entry.get("text") or "")[:2000],
                        "url": str(entry.get("url") or ""),
                        "line": int(entry.get("lineNumber") or 0) + 1,
                    },
                    limit,
                )
            elif method == "Network.requestWillBeSent":
                request_id = str(params.get("requestId") or "")
                request = params.get("request") or {}
                if request_id and isinstance(request, dict):
                    page.network_requests[request_id] = {
                        "url": str(request.get("url") or ""),
                        "method": str(request.get("method") or "GET"),
                    }
                    while len(page.network_requests) > self._debug_limit() * 3:
                        page.network_requests.pop(next(iter(page.network_requests)))
            elif method == "Network.responseReceived":
                response = params.get("response") or {}
                if not isinstance(response, dict):
                    return
                status = int(response.get("status") or 0)
                if status < 400:
                    return
                request_id = str(params.get("requestId") or "")
                meta = page.network_requests.get(request_id, {})
                self._push(
                    page.network_events,
                    {
                        "kind": "response",
                        "url": str(response.get("url") or meta.get("url") or ""),
                        "method": str(meta.get("method") or "GET"),
                        "status": status,
                        "resource_type": str(params.get("type") or ""),
                        "mime_type": str(response.get("mimeType") or ""),
                        "from_cache": bool(response.get("fromDiskCache")),
                    },
                    limit,
                )
            elif method == "Network.loadingFailed":
                request_id = str(params.get("requestId") or "")
                meta = page.network_requests.get(request_id, {})
                self._push(
                    page.network_events,
                    {
                        "kind": "failure",
                        "url": str(meta.get("url") or ""),
                        "method": str(meta.get("method") or "GET"),
                        "status": 0,
                        "resource_type": str(params.get("type") or ""),
                        "error": str(params.get("errorText") or "request failed"),
                        "blocked_reason": str(params.get("blockedReason") or ""),
                        "canceled": bool(params.get("canceled")),
                    },
                    limit,
                )
            elif method == "Network.webSocketCreated":
                request_id = str(params.get("requestId") or "")
                if not request_id:
                    return
                entry: dict[str, Any] = {
                    "kind": "websocket",
                    "url": str(params.get("url") or ""),
                    "method": "WS",
                    "status": None,
                    "phase": "connecting",
                    "frames_sent": 0,
                    "frames_received": 0,
                    "error": "",
                }
                page.websockets[request_id] = entry
                while len(page.websockets) > self._debug_limit() * 3:
                    page.websockets.pop(next(iter(page.websockets)))
                # The buffered row IS the live entry (same dict), so later
                # handshake/frame events update what the tool reads.
                self._push(page.network_events, entry, limit)
            elif method == "Network.webSocketHandshakeResponseReceived":
                request_id = str(params.get("requestId") or "")
                entry = page.websockets.get(request_id)
                response = params.get("response") or {}
                if entry is None or not isinstance(response, dict):
                    return
                status = int(response.get("status") or 0)
                entry["status"] = status
                if status == 101:
                    entry["phase"] = "open"
                else:
                    entry["phase"] = "handshake_failed"
                    entry["error"] = f"handshake HTTP {status}"
            elif method == "Network.webSocketFrameSent":
                entry = page.websockets.get(str(params.get("requestId") or ""))
                if entry is not None:
                    entry["frames_sent"] = int(entry.get("frames_sent") or 0) + 1
            elif method == "Network.webSocketFrameReceived":
                entry = page.websockets.get(str(params.get("requestId") or ""))
                if entry is not None:
                    entry["frames_received"] = int(entry.get("frames_received") or 0) + 1
            elif method in (
                "Network.webSocketFrameError",
                "Network.webSocketError",
            ):
                entry = page.websockets.get(str(params.get("requestId") or ""))
                if entry is not None:
                    entry["phase"] = "error"
                    entry["error"] = str(
                        params.get("errorMessage") or params.get("error") or "websocket error"
                    )[:500]
            elif method == "Network.webSocketClosed":
                entry = page.websockets.get(str(params.get("requestId") or ""))
                if entry is not None:
                    # A close AFTER an error is still a failure; Chrome emits
                    # frameError before closed on a refused connection.
                    entry["phase"] = "error" if entry.get("error") else "closed"
            elif method == "Page.frameNavigated":
                frame = params.get("frame") or {}
                if isinstance(frame, dict) and not frame.get("parentId"):
                    self._clear_debug(page)
        except Exception:  # noqa: BLE001 - one malformed event must not break the feed
            logger.opt(exception=True).debug("browser: debug capture event failed")

    def console_events(
        self,
        session_id: str,
        page_id: str | None = None,
        *,
        level: str = "all",
        limit: int = 100,
    ) -> dict[str, Any]:
        """The page's buffered console/exceptions, newest LAST."""
        page = self.page_for(session_id, page_id)
        wanted = str(level or "all").strip().lower()
        events = page.console_events
        if wanted not in ("", "all"):
            if wanted in ("warn", "warning"):
                wanted = "warn"
            events = [event for event in events if event.get("level") == wanted]
        cap = max(1, min(int(limit or 100), self._debug_limit()))
        return {
            **page.info(),
            "enabled": page.kind == "page" and self._debug_capture_enabled(),
            "events": events[-cap:],
            "buffered": len(page.console_events),
        }

    def network_events(
        self,
        session_id: str,
        page_id: str | None = None,
        *,
        min_status: int = 400,
        include_failures: bool = True,
        include_websockets: bool = True,
        limit: int = 100,
    ) -> dict[str, Any]:
        """The page's buffered failed requests and WebSockets, newest LAST.

        HTTP rows are failures only; a WebSocket row is ONE per connection
        (handshake status + frame COUNTS, never frame payloads) and is included
        whole — its handshake/failure state is exactly what a debug read wants.
        """
        page = self.page_for(session_id, page_id)
        minimum = max(0, int(min_status))
        events = [
            event
            for event in page.network_events
            if (event.get("kind") == "response" and int(event.get("status") or 0) >= minimum)
            or (include_failures and event.get("kind") == "failure")
            or (include_websockets and event.get("kind") == "websocket")
        ]
        cap = max(1, min(int(limit or 100), self._debug_limit()))
        return {
            **page.info(),
            "enabled": page.kind == "page" and self._debug_capture_enabled(),
            "requests": events[-cap:],
            "buffered": len(page.network_events),
        }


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


class _BrowserInteractionMixin(_BrowserManagerBase):
    """Bounded verbs: navigation, page interaction, DOM/eval helpers.

    Each verb resolves its page through the pool mixin and bounds its own CDP
    call; the exceptions they raise are the routes' contract.
    """

    async def set_viewport(
        self,
        session_id: str,
        *,
        width: int,
        height: int,
        device_scale_factor: float = 1,
        mobile: bool = False,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Apply the free-size device frame (the panel's width/height/zoom)."""
        page = self.page_for(session_id, page_id)
        await self._require_transport().call(
            "Emulation.setDeviceMetricsOverride",
            session=page.cdp_session,
            width=int(width),
            height=int(height),
            deviceScaleFactor=float(device_scale_factor),
            mobile=bool(mobile),
            timeout=float(self.config["op_timeout_s"]),
        )
        await self._nudge_paint(page)
        return {**page.info(), "viewport": [int(width), int(height)]}

    async def navigate(
        self, session_id: str, url: str, page_id: str | None = None
    ) -> dict[str, Any]:
        """Navigate a page and wait for its load (bounded by ``nav_timeout_s``).

        A session without a page gets one on the first navigate: the tool's and
        the panel's address bars both treat "open the browser here" as one step.
        """
        target = str(url or "").strip()
        if not target:
            raise ValueError("url is required")
        if page_id is not None:
            page = self.page_for(session_id, page_id)
        else:
            try:
                page = self.page_for(session_id)
            except KeyError:
                page = await self.open_page(session_id, "about:blank")
        async with page.nav_lock:
            transport = self._require_transport()
            await transport.call(
                "Page.navigate",
                session=page.cdp_session,
                url=target,
                timeout=float(self.config["op_timeout_s"]),
            )
            page.refs.clear()
            self._clear_debug(page)
            finished = await self._wait_ready(page, float(self.config["nav_timeout_s"]))
        location = await self._page_location(page)
        page.url = location.get("url") or target
        page.title = location.get("title") or ""
        page.last_used = time.monotonic()
        return {**page.info(), "loaded": finished}

    async def snapshot(
        self,
        session_id: str,
        page_id: str | None = None,
        *,
        max_elements: int | None = None,
    ) -> dict[str, Any]:
        """Read the page: interactive elements (with refs) plus a text excerpt."""
        page = self.page_for(session_id, page_id)
        limit = int(max_elements or self.config["snapshot_max_elements"])
        script = _SNAPSHOT_JS.replace("__MAX_ELEMENTS__", str(limit)).replace(
            "__MAX_TEXT__", str(int(self.config["snapshot_max_text_chars"]))
        )
        raw = await self._eval_raw(page, script, timeout=float(self.config["op_timeout_s"]))
        data = json.loads(raw) if isinstance(raw, str) else {}
        elements = data.get("elements") or []
        page.refs = {str(item["ref"]): item["path"] for item in elements}
        for item in elements:
            item.pop("path", None)
        page.url = str(data.get("url") or page.url)
        page.title = str(data.get("title") or page.title)
        page.last_used = time.monotonic()
        return {
            **page.info(),
            "text": data.get("text") or "",
            "elements": elements,
            "truncated": bool(data.get("truncated")),
        }

    async def click(
        self,
        session_id: str,
        *,
        ref: str | None = None,
        x: float | None = None,
        y: float | None = None,
        button: str = "left",
        double: bool = False,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Click by snapshot ref (``eN``) or by viewport coordinates."""
        page = self.page_for(session_id, page_id)
        if ref:
            outcome = self._require_element(
                await self._eval_element(page, str(ref), _ELEMENT_CLICK_JS), str(ref)
            )
            page.last_used = time.monotonic()
            return {"page": page.page_id, "clicked": str(ref), **outcome}
        if x is None or y is None:
            raise ValueError("browser(action='click') needs a ref, or an x/y pair")
        clicks = 2 if double else 1
        for kind in ("mousePressed", "mouseReleased"):
            await self._mouse(page, kind, x=x, y=y, button=button, click_count=clicks)
        page.last_used = time.monotonic()
        return {"page": page.page_id, "clicked": f"{x},{y}"}

    async def type_text(
        self,
        session_id: str,
        text: str,
        *,
        ref: str | None = None,
        submit: bool = False,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Type into the page — the focused element, or the one a ref names."""
        page = self.page_for(session_id, page_id)
        transport = self._require_transport()
        if ref:
            focus = (
                "(() => { const el = " + self._ref_expression(page, str(ref)) + ";"
                " if (!el) return 'missing';"
                " el.scrollIntoView({block:'center', inline:'center'}); el.focus();"
                # Select the existing text so Input.insertText REPLACES it — a
                # direct ``el.value = ''`` fights React's value tracker; a
                # selection change is plain user behaviour.
                " if (typeof el.setSelectionRange === 'function') {"
                "   el.setSelectionRange(0, String(el.value || '').length);"
                " } else if (el.isContentEditable && document.execCommand) {"
                "   document.execCommand('selectAll', false, null);"
                " }"
                " return 'ok'; })()"
            )
            focused = await self._eval_raw(page, focus, timeout=float(self.config["op_timeout_s"]))
            if focused == "missing":
                raise ValueError(f"ref {ref!r} no longer resolves — take a fresh snapshot")
        if text:
            await transport.call(
                "Input.insertText",
                session=page.cdp_session,
                text=str(text),
                timeout=float(self.config["op_timeout_s"]),
            )
        if submit:
            await self.press(session_id, "Enter", page_id=page.page_id)
        page.last_used = time.monotonic()
        return {"page": page.page_id, "typed": len(str(text)), "submitted": bool(submit)}

    async def press(self, session_id: str, keys: str, page_id: str | None = None) -> dict[str, Any]:
        """Press one named key (Enter / Tab / Escape / arrows / …)."""
        page = self.page_for(session_id, page_id)
        name = str(keys or "").strip()
        entry = _KEY_TABLE.get(name)
        if entry is None:
            raise ValueError(f"unsupported key {name!r}; supported: {', '.join(_KEY_TABLE)}")
        code, virtual = entry
        transport = self._require_transport()
        for kind in ("keyDown", "keyUp"):
            await transport.call(
                "Input.dispatchKeyEvent",
                session=page.cdp_session,
                type=kind,
                key=name,
                code=code,
                windowsVirtualKeyCode=virtual,
                nativeVirtualKeyCode=virtual,
                timeout=float(self.config["op_timeout_s"]),
            )
        page.last_used = time.monotonic()
        return {"page": page.page_id, "pressed": name}

    async def scroll(
        self,
        session_id: str,
        *,
        delta_y: float = 0,
        delta_x: float = 0,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Scroll the page by a wheel delta at the viewport centre."""
        page = self.page_for(session_id, page_id)
        size = await self._eval_raw(
            page,
            "JSON.stringify({w: window.innerWidth, h: window.innerHeight})",
            timeout=float(self.config["op_timeout_s"]),
        )
        try:
            viewport = json.loads(size)
        except (TypeError, ValueError):
            viewport = {"w": 800, "h": 600}
        await self._mouse(
            page,
            "mouseWheel",
            x=float(viewport.get("w", 800)) / 2,
            y=float(viewport.get("h", 600)) / 2,
            delta_x=delta_x,
            delta_y=delta_y,
        )
        page.last_used = time.monotonic()
        return {"page": page.page_id, "scrolled": [float(delta_x), float(delta_y)]}

    # ── element verbs (hover / select / check / drag / upload / wait / get) ──

    def _ref_value(self, page: BrowserPage, ref: str) -> Any:
        """The locator a snapshot stored for *ref*, or a readable refusal."""
        value = page.refs.get(str(ref))
        if not value:
            raise ValueError(
                f"unknown ref {ref!r} — take a fresh snapshot (refs die on navigation)"
            )
        return value

    def _ref_expression(self, page: BrowserPage, ref: str) -> str:
        """A JS expression resolving *ref* to its element in the top frame.

        A ``path`` chain goes through the shared resolver (shadow roots and
        same-origin frames); a legacy xpath string is evaluated against the top
        document exactly as before.
        """
        value = self._ref_value(page, ref)
        if isinstance(value, str):
            return (
                "document.evaluate("
                + json.dumps(value)
                + ", document, null, XPathResult.FIRST_ORDERED_NODE_TYPE,"
                " null).singleNodeValue"
            )
        return f"({_DEEP_RESOLVE_JS})({json.dumps(value)})"

    async def _eval_element(
        self,
        page: BrowserPage,
        ref: str,
        template: str,
        **substitutions: Any,
    ) -> dict[str, Any]:
        """Run *template* with ``el`` bound to the ref's element; JSON reply.

        Every element verb is one JS round trip over the snapshot's locator (the
        same resolution ``click`` and ``type`` use). ``template`` is a ``_ELEMENT_*_JS``
        constant; its ``__TOKEN__`` placeholders are filled here. A missing
        element answers ``{ok:false, reason:"missing"}`` — the caller turns that
        into the re-snapshot message instead of guessing at a coordinate.
        """
        body = _render_js(template, **substitutions)
        script = (
            "(() => { const el = " + self._ref_expression(page, ref) + ";"
            " if (!el) return JSON.stringify({ok:false, reason:'missing'});"
            f"{body}"
            " })()"
        )
        raw = await self._eval_raw(page, script, timeout=float(self.config["op_timeout_s"]))
        try:
            return json.loads(raw) if isinstance(raw, str) else {}
        except (TypeError, ValueError):
            return {}

    async def _element_center(self, page: BrowserPage, ref: str) -> tuple[float, float]:
        """The viewport centre of the ref's element (after scrolling it in)."""
        outcome = self._require_element(
            await self._eval_element(page, str(ref), _ELEMENT_POINT_JS), str(ref)
        )
        return float(outcome["x"]), float(outcome["y"])

    def _require_element(self, outcome: dict[str, Any], ref: str) -> dict[str, Any]:
        if not outcome.get("ok"):
            reason = str(outcome.get("reason") or "unresolved")
            if reason == "missing":
                raise ValueError(f"ref {ref!r} no longer resolves — take a fresh snapshot")
            raise ValueError(f"ref {ref!r}: {reason}")
        return outcome

    async def hover(
        self,
        session_id: str,
        *,
        ref: str | None = None,
        x: float | None = None,
        y: float | None = None,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Move the mouse over an element (ref) or a viewport point."""
        page = self.page_for(session_id, page_id)
        if ref:
            x, y = await self._element_center(page, str(ref))
            label = str(ref)
        elif x is None or y is None:
            raise ValueError("browser(action='hover') needs a ref, or an x/y pair")
        else:
            label = f"{x},{y}"
        await self._mouse(page, "mouseMoved", x=x, y=y)
        page.last_used = time.monotonic()
        return {"page": page.page_id, "hovered": label}

    async def select_option(
        self,
        session_id: str,
        *,
        ref: str,
        value: str | None = None,
        label: str | None = None,
        option_index: int | None = None,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Choose an option of a native ``<select>`` (by value, label or index)."""
        if value is None and label is None and option_index is None:
            raise ValueError("browser(action='select') needs value, label, or option_index")
        page = self.page_for(session_id, page_id)
        outcome = self._require_element(
            await self._eval_element(
                page,
                str(ref),
                _ELEMENT_SELECT_JS,
                value=value,
                label=label,
                index=option_index,
            ),
            str(ref),
        )
        page.last_used = time.monotonic()
        return {
            "page": page.page_id,
            "selected": outcome.get("value"),
            "label": outcome.get("label") or "",
        }

    async def set_checked(
        self,
        session_id: str,
        *,
        ref: str,
        checked: bool = True,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Check or uncheck a checkbox/radio (a click, so events fire)."""
        page = self.page_for(session_id, page_id)
        outcome = self._require_element(
            await self._eval_element(page, str(ref), _ELEMENT_CHECK_JS, checked=checked),
            str(ref),
        )
        page.last_used = time.monotonic()
        return {
            "page": page.page_id,
            "checked": bool(outcome.get("checked")),
            "changed": bool(outcome.get("changed")),
        }

    async def drag(
        self,
        session_id: str,
        *,
        ref: str,
        target_ref: str,
        steps: int = 6,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Drag the element named by *ref* onto *target_ref* (mouse events)."""
        page = self.page_for(session_id, page_id)
        # The target needs its own resolver expression; the source is bound as
        # ``el`` by the wrapper.
        template = _ELEMENT_DRAG_JS.replace(
            "__TARGET_EXPR__", self._ref_expression(page, str(target_ref))
        )
        outcome = self._require_element(
            await self._eval_element(page, str(ref), template), str(ref)
        )
        sx, sy = float(outcome["sx"]), float(outcome["sy"])
        tx, ty = float(outcome["tx"]), float(outcome["ty"])
        await self._mouse(page, "mouseMoved", x=sx, y=sy)
        await self._mouse(page, "mousePressed", x=sx, y=sy, button="left", buttons=1, click_count=1)
        for step in range(1, max(int(steps), 1) + 1):
            ratio = step / (max(int(steps), 1) + 1)
            await self._mouse(
                page,
                "mouseMoved",
                x=sx + (tx - sx) * ratio,
                y=sy + (ty - sy) * ratio,
                button="left",
                buttons=1,
            )
        await self._mouse(
            page, "mouseReleased", x=tx, y=ty, button="left", buttons=0, click_count=1
        )
        page.last_used = time.monotonic()
        return {"page": page.page_id, "dragged": [str(ref), str(target_ref)]}

    def _upload_roots(self, session_id: str) -> list[Path]:
        """The resolved roots an upload may read from (fail closed).

        ``TEMP_DIR`` is included because the browser's own scratch files (and a
        freshly decoded upload) live there; the session directory holds the
        session's private runtime files. Anything else — home, credentials,
        another session — is not an upload source.
        """
        try:
            project = Path(current_project_dir(session_id or None))
        except Exception as exc:  # noqa: BLE001 - a refusal beats a guess
            raise ValueError(
                f"upload refused: the session's project directory cannot be resolved ({exc})"
            ) from exc
        roots = [project.resolve(), Path(TEMP_DIR).resolve()]
        if session_id:
            roots.append((Path(SESSIONS_DIR) / session_id).resolve())
        return roots

    async def upload_file(
        self,
        session_id: str,
        *,
        ref: str,
        files: list[str],
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Attach local files to a file input (``DOM.setFileInputFiles``).

        The file surface is the session's OWN: its project directory, its
        session directory and ``TEMP_DIR``. An upload sends file CONTENT to a
        web page, so an arbitrary path would be an exfiltration channel the
        path gates never see — anything outside those roots is refused rather
        than silently attached.
        """
        paths = [str(item).strip() for item in files if str(item).strip()]
        if not paths:
            raise ValueError("browser(action='upload') needs at least one file path")
        if len(paths) > 20:
            raise ValueError("at most 20 files may be uploaded at once")
        roots = self._upload_roots(session_id)
        missing = [path for path in paths if not Path(path).is_file()]
        if missing:
            raise ValueError(f"file not found: {', '.join(missing)}")
        outside = [
            path
            for path in paths
            if not any(Path(path).resolve().is_relative_to(root) for root in roots)
        ]
        if outside:
            raise ValueError(
                "upload refused: these files are outside the session's project and session "
                f"directories: {', '.join(outside)}"
            )
        page = self.page_for(session_id, page_id)
        transport = self._require_transport()
        timeout = float(self.config["op_timeout_s"])
        located = await transport.call(
            "Runtime.evaluate",
            session=page.cdp_session,
            expression=self._ref_expression(page, str(ref)),
            returnByValue=False,
            timeout=timeout,
        )
        object_id = (located.get("result") or {}).get("objectId")
        if not object_id:
            raise ValueError(f"ref {ref!r} no longer resolves — take a fresh snapshot")
        await transport.call("DOM.enable", session=page.cdp_session, timeout=timeout)
        await transport.call(
            "DOM.setFileInputFiles",
            session=page.cdp_session,
            files=paths,
            objectId=object_id,
            timeout=timeout,
        )
        page.last_used = time.monotonic()
        return {"page": page.page_id, "uploaded": len(paths), "files": paths}

    async def wait_for(
        self,
        session_id: str,
        *,
        ref: str | None = None,
        text: str | None = None,
        selector: str | None = None,
        timeout: float | None = None,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Poll until the element/text/selector appears, or the timeout expires."""
        if ref is None and not text and not selector:
            raise ValueError("browser(action='wait') needs ref, wait_text, or wait_selector")
        page = self.page_for(session_id, page_id)
        budget = float(timeout or self.config["wait_default_timeout_s"])
        budget = max(min(budget, 120.0), 0.1)
        started = time.monotonic()
        if ref is not None:
            condition = _WAIT_VISIBLE_JS.replace(
                "__REF_EXPR__", self._ref_expression(page, str(ref))
            )
            label = f"ref {ref}"
        elif selector:
            condition = _render_js(_WAIT_SELECTOR_JS, selector=str(selector))
            label = f"selector {selector}"
        else:
            condition = _render_js(_WAIT_TEXT_JS, text=str(text))
            label = f"text {text!r}"
        while True:
            value = await self._eval_raw(
                page, condition, timeout=float(self.config["op_timeout_s"])
            )
            if value is True or value == "true":
                page.last_used = time.monotonic()
                return {
                    "page": page.page_id,
                    "waited_s": round(time.monotonic() - started, 2),
                    "matched": label,
                }
            if time.monotonic() - started >= budget:
                raise ValueError(f"wait timed out after {budget:.1f}s waiting for {label}")
            await asyncio.sleep(0.1)

    async def get_element_info(
        self,
        session_id: str,
        *,
        ref: str,
        target: str = "text",
        attr: str | None = None,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Read one property of an element: text / html / value / attr / rect / all."""
        wanted = str(target or "text").strip().lower()
        if wanted not in {"text", "html", "value", "attr", "rect", "all"}:
            raise ValueError("target must be one of: text, html, value, attr, rect, all")
        if wanted == "attr" and not attr:
            raise ValueError("target='attr' needs the attribute name (attr=…)")
        page = self.page_for(session_id, page_id)
        outcome = self._require_element(
            await self._eval_element(
                page,
                str(ref),
                _ELEMENT_INFO_JS,
                limit=int(self.config["snapshot_max_text_chars"]),
                attr=attr,
            ),
            str(ref),
        )
        page.url = str(outcome.get("url") or page.url)
        page.last_used = time.monotonic()
        result: dict[str, Any] = {
            "page": page.page_id,
            "ref": str(ref),
            "tag": outcome.get("tag"),
            "url": page.url,
        }
        if wanted in ("text", "all"):
            result["text"] = outcome.get("text") or ""
        if wanted in ("html", "all"):
            result["html"] = outcome.get("html") or ""
        if wanted in ("value", "all"):
            result["value"] = outcome.get("value")
        if wanted == "attr":
            result["attr"] = outcome.get("attr")
        if wanted in ("rect", "all"):
            result["rect"] = outcome.get("rect")
        return result

    async def check_state(
        self,
        session_id: str,
        *,
        ref: str,
        state: str = "visible",
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Report one boolean state of an element."""
        wanted = str(state or "visible").strip().lower()
        allowed = {
            "visible",
            "hidden",
            "enabled",
            "disabled",
            "checked",
            "unchecked",
            "editable",
            "focused",
        }
        if wanted not in allowed:
            raise ValueError(f"state must be one of: {', '.join(sorted(allowed))}")
        page = self.page_for(session_id, page_id)
        outcome = self._require_element(
            await self._eval_element(page, str(ref), _ELEMENT_STATE_JS, state=wanted),
            str(ref),
        )
        page.last_used = time.monotonic()
        return {
            "page": page.page_id,
            "ref": str(ref),
            "state": wanted,
            "value": bool(outcome.get("value")),
        }

    async def auto_screenshot_block(
        self, session_id: str, page_id: str | None = None
    ) -> dict | None:
        """A PNG image block for the tool result, or ``None`` (off / too big / error).

        ``auto_screenshot`` is an opt-in: when on, a PAGE-CHANGING verb's answer
        carries what the page looks like now, so the model does not need a
        separate screenshot call after every click. Bounded by
        ``auto_screenshot_max_bytes``; any failure is silent (the verb's own text
        is the answer).
        """
        if not int(self.config.get("auto_screenshot", 0) or 0):
            return None
        try:
            page = self.page_for(session_id, page_id)
            captured = await self._require_transport().call(
                "Page.captureScreenshot",
                session=page.cdp_session,
                format="png",
                timeout=float(self.config["op_timeout_s"]),
            )
            png = base64.b64decode(captured.get("data") or "")
            if not png or len(png) > int(self.config["auto_screenshot_max_bytes"]):
                return None
            encoded = base64.b64encode(png).decode("ascii")
            return {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{encoded}"},
            }
        except Exception:  # noqa: BLE001 - an extra screenshot never fails the verb
            logger.debug("browser: auto screenshot failed", exc_info=True)
            return None

    async def screenshot(
        self,
        session_id: str,
        *,
        full_page: bool = False,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Capture a PNG to the scratch dir; return its path, size and dimensions.

        The file (not the bytes) is the answer: the agent views it through the
        existing image path, so page pixels never enter the message store.
        """
        page = self.page_for(session_id, page_id)
        transport = self._require_transport()
        # The tool re-checks this URL before returning pixels: a page can move
        # via a click/redirect/script, so the cached value may be stale.
        location = await self._page_location(page)
        page.url = str(location.get("url") or page.url)
        captured = await transport.call(
            "Page.captureScreenshot",
            session=page.cdp_session,
            format="png",
            captureBeyondViewport=bool(full_page),
            timeout=float(self.config["op_timeout_s"]),
        )
        png = base64.b64decode(captured["data"])
        limit = int(self.config["screenshot_max_bytes"])
        if len(png) > limit:
            raise ValueError(
                f"screenshot is {len(png)} bytes (limit {limit}) — try full_page=False"
            )
        directory = Path(TEMP_DIR) / "browser" / str(session_id)
        directory.mkdir(parents=True, exist_ok=True)
        file_path = directory / f"{page.page_id}-{int(time.time() * 1000)}.png"
        file_path.write_bytes(png)
        page.last_used = time.monotonic()
        size = _png_size(png)
        return {
            "page": page.page_id,
            "url": page.url,
            "path": str(file_path),
            "bytes": len(png),
            "width": size[0] if size else None,
            "height": size[1] if size else None,
            "full_page": bool(full_page),
        }

    async def evaluate(
        self, session_id: str, expression: str, page_id: str | None = None
    ) -> dict[str, Any]:
        """Run one JS expression in the page (gated by ``allow_evaluate``).

        :raises PermissionError: the escape hatch is switched off.
        """
        if not self.config["allow_evaluate"]:
            raise PermissionError(
                "browser_evaluate is disabled (set "
                f"{self.config['allow_evaluate_env_var']}=1 to enable it)"
            )
        script = str(expression or "").strip()
        if not script:
            raise ValueError("expression is required")
        page = self.page_for(session_id, page_id)
        raw = await self._eval_raw(page, script, timeout=float(self.config["op_timeout_s"]))
        # The expression may have navigated the page; the tool's read gate needs
        # where it ENDED, not where it started.
        location = await self._page_location(page)
        page.url = str(location.get("url") or page.url)
        text = json.dumps(raw, ensure_ascii=False, default=str)
        page.last_used = time.monotonic()
        return {
            "page": page.page_id,
            "url": page.url,
            "result": text[:_EVALUATE_MAX_CHARS],
            "truncated": len(text) > _EVALUATE_MAX_CHARS,
        }

    async def reload(self, session_id: str, page_id: str | None = None) -> dict[str, Any]:
        """Reload a page and wait for the new load (the panel's 刷新)."""
        page = self.page_for(session_id, page_id)
        async with page.nav_lock:
            await self._require_transport().call(
                "Page.reload", session=page.cdp_session, timeout=float(self.config["op_timeout_s"])
            )
            page.refs.clear()
            self._clear_debug(page)
            finished = await self._wait_ready(page, float(self.config["nav_timeout_s"]))
        location = await self._page_location(page)
        page.url = location.get("url") or page.url
        page.title = location.get("title") or ""
        page.last_used = time.monotonic()
        return {**page.info(), "loaded": finished}

    async def page_history(self, session_id: str, page_id: str | None = None) -> dict[str, Any]:
        """The page's own back/forward state (drives the panel's nav buttons)."""
        page = self.page_for(session_id, page_id)
        try:
            history = await self._require_transport().call(
                "Page.getNavigationHistory",
                session=page.cdp_session,
                timeout=float(self.config["op_timeout_s"]),
            )
        except CdpError:
            logger.debug("browser: page history failed (best-effort)", exc_info=True)
            return {**page.info(), "can_back": False, "can_forward": False}
        entries = history.get("entries") or []
        index = int(history.get("currentIndex") or 0)
        return {
            **page.info(),
            "can_back": index > 0,
            "can_forward": index < len(entries) - 1,
        }

    async def history_step(
        self, session_id: str, step: int, page_id: str | None = None
    ) -> dict[str, Any]:
        """Walk the page's own navigation history by ``step`` entries (+1 / -1)."""
        page = self.page_for(session_id, page_id)
        transport = self._require_transport()
        timeout = float(self.config["op_timeout_s"])
        history = await transport.call(
            "Page.getNavigationHistory", session=page.cdp_session, timeout=timeout
        )
        entries = history.get("entries") or []
        current = int(history.get("currentIndex") or 0)
        target_index = current + int(step)
        if not 0 <= target_index < len(entries):
            return {
                **page.info(),
                "moved": False,
                "can_back": current > 0,
                "can_forward": current < len(entries) - 1,
            }
        async with page.nav_lock:
            await transport.call(
                "Page.navigateToHistoryEntry",
                session=page.cdp_session,
                entryId=entries[target_index]["id"],
                timeout=timeout,
            )
            page.refs.clear()
            self._clear_debug(page)
            finished = await self._wait_ready(page, float(self.config["nav_timeout_s"]))
        location = await self._page_location(page)
        page.url = location.get("url") or page.url
        page.title = location.get("title") or ""
        page.last_used = time.monotonic()
        return {
            **page.info(),
            "moved": True,
            "loaded": finished,
            "can_back": target_index > 0,
            "can_forward": target_index < len(entries) - 1,
        }

    async def open_devtools(self, session_id: str, page_id: str | None = None) -> dict[str, Any]:
        """Open (or reuse) a devtools frontend target for the session's page.

        The frontend is an ordinary target pointed at the page's CDP endpoint;
        the debug port never leaves this process — the frontend's own URL is
        reported without it, and only its screencast ever reaches a client.
        Chrome 153 accepts this form and ``Target.openDevTools`` alike; the
        target form is used because the panel can then show AND drive it like
        any other page.
        """
        page = self.page_for(session_id, page_id)
        if page.kind != "page":
            raise ValueError("devtools can only be opened for an ordinary page")
        existing = next(
            (
                candidate
                for candidate in self._pages.values()
                if candidate.session_id == session_id
                and candidate.kind == "devtools"
                and candidate.devtools_for == page.target_id
            ),
            None,
        )
        if existing is not None:
            existing.last_used = time.monotonic()
            return existing.info()
        await self.ensure_started()
        if self._port is None:
            raise CdpError("the browser has no debug port (not launched?)")
        transport = self._require_transport()
        timeout = float(self.config["op_timeout_s"])
        frontend = (
            "devtools://devtools/bundled/inspector.html?ws=127.0.0.1:"
            f"{self._port}/devtools/page/{page.target_id}"
        )
        created = await transport.call("Target.createTarget", url=frontend, timeout=timeout)
        attached = await transport.call(
            "Target.attachToTarget", targetId=created["targetId"], flatten=True, timeout=timeout
        )
        self._counter += 1
        devtools_page = BrowserPage(
            page_id=f"p{self._counter}",
            target_id=created["targetId"],
            cdp_session=attached["sessionId"],
            session_id=session_id,
            url="devtools://devtools/bundled/inspector.html",
            title="DevTools",
            kind="devtools",
            devtools_for=page.target_id,
            created_at=time.monotonic(),
            last_used=time.monotonic(),
        )
        await transport.call("Page.enable", session=devtools_page.cdp_session)
        self._pages[devtools_page.page_id] = devtools_page
        return devtools_page.info()

    async def send_input(
        self,
        session_id: str,
        kind: str,
        payload: dict[str, Any],
        page_id: str | None = None,
    ) -> dict[str, Any]:
        """Forward one raw input event from the panel to the page.

        The panel computes coordinates in the page's own CSS pixels (it divides
        by its render scale), so no mapping happens here; every numeric field is
        coerced and every unknown field is dropped.
        """
        page = self.page_for(session_id, page_id)
        transport = self._require_transport()
        timeout = float(self.config["op_timeout_s"])
        if kind == "text":
            text = str(payload.get("text") or "")
            if text:
                await transport.call(
                    "Input.insertText", session=page.cdp_session, text=text, timeout=timeout
                )
        elif kind in _INPUT_KEYS:
            params: dict[str, Any] = {}
            for key in _INPUT_KEYS[kind]:
                if key in payload:
                    params[key] = payload[key]
            if kind == "wheel":
                # CDP insists on BOTH deltas for a wheel event; a client that only
                # scrolls vertically would otherwise be refused outright.
                params["type"] = "mouseWheel"
                params.setdefault("deltaX", 0)
                params.setdefault("deltaY", 0)
            if not params.get("type"):
                raise ValueError(f"input kind {kind!r} needs a 'type'")
            for field in ("x", "y", "deltaX", "deltaY"):
                if field in params:
                    params[field] = float(params[field])
            for field in (
                "clickCount",
                "modifiers",
                "buttons",
                "windowsVirtualKeyCode",
                "nativeVirtualKeyCode",
            ):
                if field in params:
                    params[field] = int(params[field])
            await transport.call(
                "Input.dispatchMouseEvent"
                if kind in ("mouse", "wheel")
                else "Input.dispatchKeyEvent",
                session=page.cdp_session,
                timeout=timeout,
                **params,
            )
        else:
            raise ValueError(f"unknown input kind {kind!r}")
        page.last_used = time.monotonic()
        return {"page": page.page_id, "kind": kind}

    async def _eval_raw(self, page: BrowserPage, expression: str, *, timeout: float) -> Any:
        """Evaluate one expression and return its JSON value."""
        result = await self._require_transport().call(
            "Runtime.evaluate",
            session=page.cdp_session,
            expression=expression,
            returnByValue=True,
            awaitPromise=True,
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            detail = result["exceptionDetails"]
            text = detail.get("text") or detail.get("exception", {}).get("description")
            raise CdpError(f"page script failed: {text}")
        return result.get("result", {}).get("value")

    async def _mouse(
        self,
        page: BrowserPage,
        kind: str,
        *,
        x: float,
        y: float,
        button: str | None = None,
        buttons: int | None = None,
        click_count: int | None = None,
        delta_x: float | None = None,
        delta_y: float | None = None,
    ) -> None:
        """Dispatch ONE mouse event at a viewport point — the single CDP site.

        ``kind`` is ``mousePressed`` / ``mouseReleased`` / ``mouseMoved`` /
        ``mouseWheel``. Only the fields a caller passes are sent, so a click's
        ``Input.dispatchMouseEvent`` payload stays exactly what it was before
        the verbs were consolidated here.
        """
        params: dict[str, Any] = {"type": kind, "x": float(x), "y": float(y)}
        if button is not None:
            params["button"] = button
        if buttons is not None:
            params["buttons"] = int(buttons)
        if click_count is not None:
            params["clickCount"] = int(click_count)
        if delta_x is not None:
            params["deltaX"] = float(delta_x)
        if delta_y is not None:
            params["deltaY"] = float(delta_y)
        await self._require_transport().call(
            "Input.dispatchMouseEvent",
            session=page.cdp_session,
            timeout=float(self.config["op_timeout_s"]),
            **params,
        )

    async def _page_location(self, page: BrowserPage) -> dict[str, Any]:
        """The page's current URL and title (best effort — never raises)."""
        try:
            raw = await self._eval_raw(
                page,
                "JSON.stringify({url: location.href, title: document.title})",
                timeout=float(self.config["op_timeout_s"]),
            )
            return json.loads(raw) if isinstance(raw, str) else {}
        except (CdpError, ValueError, TypeError):
            return {}

    async def _wait_ready(self, page: BrowserPage, timeout: float) -> bool:
        """Poll ``document.readyState`` until complete (bounded)."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                state = await self._eval_raw(page, "document.readyState", timeout=2.0)
            except CdpError:
                logger.debug("browser: wait-ready eval failed (best-effort)", exc_info=True)
                state = None
            if state == "complete":
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.1)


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
_MANAGER_LOCK = threading.Lock()


def get_browser_manager() -> BrowserManager:
    """The process-wide manager (created on first use; lazy launch on first op).

    Double-checked under a module lock: two threads racing the first call must
    share one manager — one Chromium, one page registry.
    """
    global _manager
    if _manager is None:
        with _MANAGER_LOCK:
            if _manager is None:
                _manager = BrowserManager()
    return _manager


def reset_browser_manager() -> None:
    """Drop the singleton (tests / process teardown)."""
    global _manager
    _manager = None


def shutdown_browser_blocking(timeout_s: float = 3.0) -> None:
    """Best-effort teardown for interpreter exit (atexit).

    The async :meth:`BrowserManager.shutdown` needs the server's event loop; at
    exit that loop is gone, so this signals the Chromium child directly — the
    exact PID this process spawned, never a pattern match.
    """
    manager = _manager
    if manager is None or manager._pid is None:
        return
    pid = manager._pid
    manager._pid = None
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
