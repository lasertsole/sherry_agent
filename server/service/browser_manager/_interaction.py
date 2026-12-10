"""The agent's bounded browser verbs (navigation, input, refs, IO)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from typing import Any

from loguru import logger

from config.path import SESSIONS_DIR
from server.service.browser_manager.cdp import CdpError
from ._actions import _BrowserActionHelpersMixin
from ._base import BrowserPage
from ._js_templates import (
    _ELEMENT_CHECK_JS,
    _ELEMENT_CLICK_JS,
    _ELEMENT_DRAG_JS,
    _ELEMENT_INFO_JS,
    _ELEMENT_SELECT_JS,
    _ELEMENT_STATE_JS,
    _EVALUATE_MAX_CHARS,
    _INPUT_KEYS,
    _KEY_TABLE,
    _SNAPSHOT_JS,
    _WAIT_SELECTOR_JS,
    _WAIT_TEXT_JS,
    _WAIT_VISIBLE_JS,
    _png_size,
    _render_js,
)
from ._paths import project_dir, temp_dir


class _BrowserInteractionMixin(_BrowserActionHelpersMixin):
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
            project = project_dir(session_id or None)
        except Exception as exc:  # noqa: BLE001 - a refusal beats a guess
            raise ValueError(
                f"upload refused: the session's project directory cannot be resolved ({exc})"
            ) from exc
        roots = [project.resolve(), temp_dir().resolve()]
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
        directory = temp_dir() / "browser" / str(session_id)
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
        """Reload a page and wait for the new load (the panel's Refresh)."""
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
