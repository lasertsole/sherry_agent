"""Shared low-level verbs: ref resolution, transparent eval and mouse dispatch.

Split out of ``_interaction`` when its real (formatted) length crossed the
1,000-line gate after the 2026-12-07 package split. These helpers are shared by
every interaction verb, so they live on their own mixin in the same MRO chain.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from loguru import logger

from server.service.browser_manager.cdp import CdpError
from ._base import BrowserPage, _BrowserManagerBase
from ._js_templates import _DEEP_RESOLVE_JS, _ELEMENT_POINT_JS, _render_js


class _BrowserActionHelpersMixin(_BrowserManagerBase):
    """Ref lookup, element eval, raw eval, mouse dispatch and readiness."""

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
