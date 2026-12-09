"""The browser manager: page registry, bounded verbs, refs, screencast routing.

Everything runs against a fake transport (the slice of ``CdpConnection`` the
manager depends on), so these tests pin the manager's own contract: pages are
allocated per session with an LRU cap, a snapshot stores refs SERVER-side and
serves them without xpaths, click/type resolve refs through that map, every
bound (timeouts, element caps, screenshot size) is enforced, and the evaluate
escape hatch answers only when the config says so.
"""

from __future__ import annotations

import asyncio
import sys
import base64
import json
import struct
import zlib
from pathlib import Path

import pytest

from config.features.infra_side.browser_agent import _build_browser_agent
from server.service import browser_manager as bm
from server.service.browser_manager.cdp import CdpError, LaunchedBrowser

pytestmark = [pytest.mark.unit]


class _FakeTransport:
    """The ``BrowserTransport`` protocol over a dict of method handlers."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.handlers: dict = {}
        self.connected = True
        self.started = False
        self._listeners: list = []

    async def start(self, *, timeout: float = 10.0) -> None:
        self.started = True

    async def call(self, method, session=None, *, timeout=None, **params):
        self.calls.append({"method": method, "session": session, "params": params})
        handler = self.handlers.get(method)
        return handler(session, params) if handler else {}

    def add_listener(self, listener) -> None:
        self._listeners.append(listener)

    def remove_listener(self, listener) -> None:
        self._listeners.remove(listener)

    async def close(self) -> None:
        self.connected = False

    def emit(self, message: dict) -> None:
        for listener in list(self._listeners):
            listener(message)


class _FakeBrowser:
    """Handler set emulating the CDP surface the manager uses."""

    def __init__(self, transport: _FakeTransport) -> None:
        self.t = transport
        self.targets: list[str] = []
        self.closed: list[str] = []
        self.evals: list[str] = []
        self.screenshot = _tiny_png()
        transport.handlers.update(
            {
                "Target.createTarget": self._create_target,
                "Target.attachToTarget": lambda s, p: {"sessionId": "S-" + p["targetId"]},
                "Target.closeTarget": self._close_target,
                "Page.enable": lambda s, p: {},
                "Page.navigate": lambda s, p: {},
                "Page.reload": lambda s, p: {},
                "Page.getNavigationHistory": lambda s, p: {
                    "entries": [{"id": 1}, {"id": 2}, {"id": 3}],
                    "currentIndex": 2,
                },
                "Page.navigateToHistoryEntry": lambda s, p: {},
                "Page.stopScreencast": lambda s, p: {},
                "Runtime.evaluate": self._evaluate,
                "Input.dispatchMouseEvent": lambda s, p: {},
                "Input.dispatchKeyEvent": lambda s, p: {},
                "Input.insertText": lambda s, p: {},
                "Page.captureScreenshot": lambda s, p: {
                    "data": base64.b64encode(self.screenshot).decode()
                },
                "Browser.close": lambda s, p: {},
            }
        )

    def _create_target(self, session, params):
        target = f"T{len(self.targets) + 1}"
        self.targets.append(target)
        return {"targetId": target}

    def _close_target(self, session, params):
        self.closed.append(params["targetId"])
        return {}

    def _evaluate(self, session, params):
        expression = params["expression"]
        self.evals.append(expression)
        if expression == "document.readyState":
            return {"result": {"value": "complete"}}
        if "location.href" in expression:
            return {
                "result": {
                    "value": json.dumps({"url": "https://fake.test/page", "title": "Fake page"})
                }
            }
        if "window.innerWidth" in expression:
            return {"result": {"value": json.dumps({"w": 800, "h": 600})}}
        return {"result": {"value": None}}


def _tiny_png(width: int = 4, height: int = 3) -> bytes:
    """A real (tiny) PNG so the manager's IHDR reader has something to parse."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = struct.pack(">I", len(data)) + tag + data
        return body + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x00" * (width * 3) for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def rig():
    """(manager, transport, browser, launched) with a fake launcher."""
    transport = _FakeTransport()
    browser = _FakeBrowser(transport)
    launched: list[dict] = []

    async def launcher(**kwargs):
        launched.append(kwargs)
        return LaunchedBrowser(
            pid=4242, port=9, ws_url="ws://fake/devtools/browser/x", headless=False
        )

    config = _build_browser_agent(env={})
    config.update(
        {
            "enabled": 1,
            # The fake launcher never starts anything, but ensure_started still
            # resolves the executable first; a real path keeps this suite
            # independent of a host Chromium install (CI has none).
            "executable": sys.executable,
            "max_pages": 4,
            "op_timeout_s": 1.0,
            "nav_timeout_s": 1.0,
            "snapshot_max_elements": 50,
            "snapshot_max_text_chars": 200,
        }
    )
    manager = bm.BrowserManager(config, launcher=launcher, transport_factory=lambda url: transport)
    return manager, transport, browser, launched


def _run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ lifecycle


def test_ensure_started_launches_once_and_status_hides_the_port(rig):
    manager, transport, _browser, launched = rig

    async def scenario():
        await manager.ensure_started()
        await manager.ensure_started()
        return manager.status()

    status = _run(scenario())

    assert len(launched) == 1
    assert transport.started is True
    assert status == {"enabled": True, "running": True, "pid": 4242, "pages": 0, "sessions": 0}
    assert "port" not in status


def test_status_before_start_is_not_running(rig):
    manager, _t, _b, _l = rig
    assert manager.status()["running"] is False
    assert manager.status()["pid"] is None


def test_shutdown_closes_the_browser_and_the_transport(rig):
    manager, transport, _browser, _launched = rig

    async def scenario():
        await manager.ensure_started()
        await manager.shutdown()

    _run(scenario())

    assert any(call["method"] == "Browser.close" for call in transport.calls)
    assert transport.connected is False
    assert manager.running is False


# ---------------------------------------------------------------------- pages


def test_open_page_registers_and_the_newest_is_the_default(rig):
    manager, transport, _browser, _launched = rig

    async def scenario():
        first = await manager.open_page("s1", "https://a.test")
        second = await manager.open_page("s1", "https://b.test")
        return first, second, manager.page_for("s1"), manager.list_pages("s1")

    first, second, default, listing = _run(scenario())

    assert first.page_id == "p1" and second.page_id == "p2"
    assert default.page_id == second.page_id
    assert [entry["page"] for entry in listing] == ["p2", "p1"]
    assert any(
        call["method"] == "Page.enable" and call["session"] == "S-T1" for call in transport.calls
    )


def test_page_for_raises_without_a_page(rig):
    manager, _t, _b, _l = rig
    with pytest.raises(KeyError, match="browser\\(action='navigate'\\)"):
        manager.page_for("s1")


def test_max_pages_evicts_the_least_recently_used(rig):
    manager, _t, browser, _l = rig
    manager.config["max_pages"] = 2

    async def scenario():
        first = await manager.open_page("s1", "https://a.test")
        second = await manager.open_page("s2", "https://b.test")
        # Make the first the stalest, then open a third page.
        first.last_used = 0.0
        third = await manager.open_page("s3", "https://c.test")
        return first, second, third

    first, _second, third = _run(scenario())

    assert browser.closed == [first.target_id]  # only the LRU went
    with pytest.raises(KeyError):
        manager.page_for("s1")
    assert manager.page_for("s3").page_id == "p3"


def test_close_page_removes_it_and_closes_the_target(rig):
    manager, _t, browser, _l = rig

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        outcome = await manager.close_page("s1", page.page_id)
        return page, outcome

    page, outcome = _run(scenario())

    assert outcome == {"page": "p1", "closed": True}
    assert browser.closed == [page.target_id]
    with pytest.raises(KeyError):
        manager.page_for("s1")


def test_close_session_closes_only_that_sessions_pages(rig):
    manager, _t, browser, _l = rig

    async def scenario():
        first = await manager.open_page("s1", "about:blank")
        second = await manager.open_page("s1", "about:blank")
        other = await manager.open_page("s2", "about:blank")
        outcome = await manager.close_session("s1")
        return first, second, other, outcome

    first, second, other, outcome = _run(scenario())

    assert outcome == {"session_id": "s1", "closed": 2}
    assert browser.closed == [first.target_id, second.target_id]
    assert manager.page_for("s2").page_id == other.page_id
    with pytest.raises(KeyError):
        manager.page_for("s1")


# ---------------------------------------------------------------------- verbs


def test_navigate_sets_the_location_and_clears_refs(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": "//div[1]"}
        outcome = await manager.navigate("s1", "https://fake.test/page")
        return page, outcome

    page, outcome = _run(scenario())

    assert outcome["url"] == "https://fake.test/page"
    assert outcome["title"] == "Fake page"
    assert outcome["loaded"] is True
    assert page.refs == {}
    assert any(
        call["method"] == "Page.navigate" and call["params"]["url"] == "https://fake.test/page"
        for call in transport.calls
    )


def test_navigate_requires_a_url(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="url is required"):
            await manager.navigate("s1", "   ")

    _run(scenario())


def test_snapshot_stores_refs_server_side_and_strips_paths(rig):
    manager, transport, _browser, _l = rig
    button_path = [{"tag": "button", "index": 0, "descend": None}]
    input_path = [
        {"tag": "div", "index": 0, "descend": "shadow"},
        {"tag": "input", "index": 0, "descend": None},
    ]
    payload = {
        "url": "https://fake.test/page",
        "title": "Fake page",
        "text": "hello",
        "elements": [
            {"ref": "e1", "path": button_path, "tag": "button", "name": "Go"},
            {"ref": "e2", "path": input_path, "tag": "input", "name": "Name"},
        ],
        "truncated": True,
    }

    def evaluate(session, params):
        return {"result": {"value": json.dumps(payload)}}

    transport.handlers["Runtime.evaluate"] = evaluate

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        outcome = await manager.snapshot("s1")
        return page, outcome

    page, outcome = _run(scenario())

    assert page.refs == {"e1": button_path, "e2": input_path}
    assert all("path" not in element for element in outcome["elements"])
    assert outcome["truncated"] is True
    assert outcome["text"] == "hello"
    assert outcome["url"] == "https://fake.test/page"


def test_click_resolves_a_ref_through_the_server_side_map(rig):
    manager, transport, _browser, _l = rig

    def evaluate(session, params):
        if "singleNodeValue" in params["expression"]:
            assert json.dumps("//button[1]") in params["expression"]
            return {"result": {"value": json.dumps({"ok": True, "tag": "button", "text": "Go"})}}
        return {"result": {"value": json.dumps({"url": "u", "title": "t"})}}

    transport.handlers["Runtime.evaluate"] = evaluate

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": "//button[1]"}
        return await manager.click("s1", ref="e1")

    outcome = _run(scenario())

    assert outcome["clicked"] == "e1"
    assert outcome["tag"] == "button"


def test_click_with_an_unknown_ref_is_refused(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="unknown ref"):
            await manager.click("s1", ref="e9")

    _run(scenario())


def test_click_needs_a_ref_or_coordinates(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="x/y"):
            await manager.click("s1")

    _run(scenario())


def test_click_by_coordinates_dispatches_real_input_events(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.click("s1", x=10, y=20, double=True)

    outcome = _run(scenario())

    assert outcome["clicked"] == "10,20"
    kinds = [
        call["params"]["type"]
        for call in transport.calls
        if call["method"] == "Input.dispatchMouseEvent"
    ]
    assert kinds == ["mousePressed", "mouseReleased"]
    assert all(
        call["params"]["clickCount"] == 2
        for call in transport.calls
        if call["method"] == "Input.dispatchMouseEvent"
    )


def test_type_text_focuses_the_ref_then_inserts_text(rig):
    manager, transport, _browser, _l = rig

    def evaluate(session, params):
        if "singleNodeValue" in params["expression"]:
            return {"result": {"value": "ok"}}
        return {"result": {"value": json.dumps({"url": "u", "title": "t"})}}

    transport.handlers["Runtime.evaluate"] = evaluate

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e2": '//*[@id="q"]'}
        return await manager.type_text("s1", "hello", ref="e2")

    outcome = _run(scenario())

    assert outcome == {"page": "p1", "typed": 5, "submitted": False}
    assert any(call["method"] == "Input.insertText" for call in transport.calls)
    assert any(
        call["method"] == "Runtime.evaluate" and "setSelectionRange" in call["params"]["expression"]
        for call in transport.calls
    )


def test_press_rejects_an_unknown_key_and_sends_enter(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="unsupported key"):
            await manager.press("s1", "F13")
        return await manager.press("s1", "Enter")

    outcome = _run(scenario())

    assert outcome == {"page": "p1", "pressed": "Enter"}
    down = [
        call
        for call in transport.calls
        if call["method"] == "Input.dispatchKeyEvent" and call["params"]["type"] == "keyDown"
    ]
    assert down and down[0]["params"]["windowsVirtualKeyCode"] == 13


def test_scroll_dispatches_a_wheel_at_the_viewport_centre(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.scroll("s1", delta_y=400)

    outcome = _run(scenario())

    wheel = [c for c in transport.calls if c["params"].get("type") == "mouseWheel"]
    assert outcome["scrolled"] == [0.0, 400.0]
    assert wheel and wheel[0]["params"]["x"] == 400 and wheel[0]["params"]["y"] == 300


def test_screenshot_writes_a_png_and_reports_its_size(rig, monkeypatch, tmp_path):
    manager, _t, _b, _l = rig
    monkeypatch.setattr(bm, "TEMP_DIR", tmp_path)

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.screenshot("s1")

    outcome = _run(scenario())

    assert outcome["width"] == 4 and outcome["height"] == 3
    path = Path(outcome["path"])
    assert path.exists() and path.suffix == ".png"
    assert path.read_bytes().startswith(b"\x89PNG")


def test_screenshot_over_the_limit_is_refused(rig, monkeypatch, tmp_path):
    manager, _t, _b, _l = rig
    monkeypatch.setattr(bm, "TEMP_DIR", tmp_path)
    manager.config["screenshot_max_bytes"] = 4

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="limit"):
            await manager.screenshot("s1")

    _run(scenario())


def test_evaluate_is_gated_by_the_config(rig):
    manager, transport, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(PermissionError, match="browser_evaluate is disabled"):
            await manager.evaluate("s1", "1 + 1")
        manager.config["allow_evaluate"] = 1
        transport.handlers["Runtime.evaluate"] = lambda s, p: {"result": {"value": [1, 2]}}
        return await manager.evaluate("s1", "1 + 1")

    outcome = _run(scenario())

    assert outcome["result"] == "[1, 2]"
    assert outcome["truncated"] is False


def test_a_page_script_exception_becomes_a_cdp_error(rig):
    manager, transport, _b, _l = rig
    transport.handlers["Runtime.evaluate"] = lambda s, p: {
        "result": {},
        "exceptionDetails": {"text": "Uncaught", "exception": {"description": "boom"}},
    }

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(CdpError, match="page script failed"):
            await manager.snapshot("s1")

    _run(scenario())


# --------------------------------------------------------------------- events


def test_start_and_stop_screencast_plus_the_first_frame_nudge(rig):
    manager, transport, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        started = await manager.start_screencast("s1")
        stopped = await manager.stop_screencast("s1")
        return started, stopped

    started, stopped = _run(scenario())

    assert started["screencasting"] is True and stopped["screencasting"] is False
    methods = [call["method"] for call in transport.calls]
    assert "Page.startScreencast" in methods and "Page.stopScreencast" in methods
    # The nudge is what forces the first frame on a static page.
    assert any("sherryPaint" in call["params"].get("expression", "") for call in transport.calls)


def test_set_viewport_drives_the_emulation_override(rig):
    manager, transport, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.set_viewport("s1", width=393, height=852, device_scale_factor=2)

    outcome = _run(scenario())

    emulation = [c for c in transport.calls if c["method"] == "Emulation.setDeviceMetricsOverride"]
    assert outcome["viewport"] == [393, 852]
    assert emulation[0]["params"]["deviceScaleFactor"] == 2


def test_screencast_frames_reach_only_their_page_subscribers(rig):
    manager, transport, _b, _l = rig
    seen: list = []

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        other = await manager.open_page("s2", "about:blank")
        manager.subscribe_frames(page, lambda p, params: seen.append((p.page_id, params)))
        transport.emit(
            {"method": "Page.screencastFrame", "sessionId": page.cdp_session, "params": {"n": 1}}
        )
        transport.emit(
            {"method": "Page.screencastFrame", "sessionId": other.cdp_session, "params": {"n": 2}}
        )
        manager.unsubscribe_frames(page, page.framers[0])
        transport.emit(
            {"method": "Page.screencastFrame", "sessionId": page.cdp_session, "params": {"n": 3}}
        )

    _run(scenario())

    assert seen == [("p1", {"n": 1})]


def test_unknown_events_are_ignored(rig):
    manager, transport, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        transport.emit({"method": "Page.frameNavigated", "sessionId": "S-unknown", "params": {}})

    _run(scenario())  # must not raise


def test_a_detached_page_is_marked_dead(rig):
    manager, transport, _b, _l = rig

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        transport.emit({"method": "Target.detachedFromTarget", "sessionId": page.cdp_session})
        return page

    page = _run(scenario())

    assert page.alive is False


def test_reload_waits_and_reports_the_location(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        page = await manager.open_page("s1", "https://fake.test/one")
        page.refs = {"e1": "//a[1]"}
        outcome = await manager.reload("s1")
        return page, outcome

    page, outcome = _run(scenario())

    assert page.refs == {}
    assert outcome["loaded"] is True
    assert outcome["url"] == "https://fake.test/page"
    assert any(call["method"] == "Page.reload" for call in transport.calls)


def test_history_step_walks_the_pages_own_history(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        moved = await manager.history_step("s1", -1)
        return moved

    moved = _run(scenario())

    assert moved["moved"] is True
    assert moved["can_back"] is True  # 2 -> 1
    assert moved["can_forward"] is True
    entries = [c for c in transport.calls if c["method"] == "Page.navigateToHistoryEntry"]
    assert entries and entries[0]["params"]["entryId"] == 2


def test_history_step_out_of_range_does_not_move(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.history_step("s1", 1)  # already at the newest entry

    outcome = _run(scenario())

    assert outcome["moved"] is False
    assert not any(c["method"] == "Page.navigateToHistoryEntry" for c in transport.calls)


def test_page_history_reports_forward_only(rig):
    manager, _t, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.page_history("s1")

    history = _run(scenario())

    assert history["can_back"] is True  # currentIndex 2 of 3
    assert history["can_forward"] is False


def test_open_devtools_creates_a_target_without_leaking_the_port(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        first = await manager.open_devtools("s1")
        again = await manager.open_devtools("s1")  # reused, not re-created
        return first, again

    first, again = _run(scenario())

    assert first["kind"] == "devtools"
    assert again["page"] == first["page"]
    # The URL the CLIENT sees carries no port (C3)…
    assert "127.0.0.1" not in first["url"] and "9" not in first["url"].split("//")[1][:4]
    # …while the target really was pointed at the page's CDP endpoint.
    created = [c for c in transport.calls if c["method"] == "Target.createTarget"]
    assert any(
        "devtools://devtools/bundled/inspector.html?ws=127.0.0.1:9/devtools/page/"
        in str(c["params"].get("url", ""))
        for c in created
    )


def test_open_devtools_refuses_a_devtools_page(rig):
    manager, _t, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        await manager.open_devtools("s1")
        with pytest.raises(ValueError, match="ordinary page"):
            await manager.open_devtools("s1", page_id="p2")

    _run(scenario())


def test_send_input_drops_unknown_fields_and_coerces_numbers(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.send_input(
            "s1",
            "mouse",
            {
                "type": "mousePressed",
                "x": "12.5",
                "y": 20,
                "button": "left",
                "clickCount": "1",
                "bogus": "ignored",
            },
        )

    outcome = _run(scenario())

    assert outcome["kind"] == "mouse"
    dispatch = [c for c in transport.calls if c["method"] == "Input.dispatchMouseEvent"]
    assert dispatch and dispatch[0]["params"]["x"] == 12.5
    assert dispatch[0]["params"]["clickCount"] == 1
    assert "bogus" not in dispatch[0]["params"]


def test_send_input_wheel_forces_the_wheel_type_and_text_inserts(rig):
    manager, transport, _browser, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        await manager.send_input("s1", "wheel", {"x": 5, "y": 6, "deltaY": 120})
        await manager.send_input("s1", "text", {"text": "hello"})
        with pytest.raises(ValueError, match="unknown input kind"):
            await manager.send_input("s1", "gesture", {})
        with pytest.raises(ValueError, match="needs a 'type'"):
            await manager.send_input("s1", "key", {"key": "a"})

    _run(scenario())

    wheel = [c for c in transport.calls if c["method"] == "Input.dispatchMouseEvent"]
    assert wheel and wheel[0]["params"]["type"] == "mouseWheel"
    # CDP refuses a wheel event missing either delta: the missing one defaults to 0.
    assert wheel[0]["params"]["deltaX"] == 0 and wheel[0]["params"]["deltaY"] == 120
    assert any(
        c["method"] == "Input.insertText" and c["params"]["text"] == "hello"
        for c in transport.calls
    )


# --------------------------------------------------------------- idle reclaim


def test_sweep_closes_only_the_idle_unwatched_pages(rig):
    manager, _t, browser, _l = rig
    manager.config["idle_timeout_s"] = 60.0

    async def scenario():
        old = await manager.open_page("s1", "about:blank")
        watched = await manager.open_page("s2", "about:blank")
        fresh = await manager.open_page("s3", "about:blank")
        # A watcher (the panel) keeps a page alive no matter how old it is.
        manager.subscribe_frames(watched, lambda page, params: None)
        now = __import__("time").monotonic()
        old.last_used = now - 3600
        watched.last_used = now - 3600
        return await manager.sweep_idle_pages(), old, watched, fresh

    closed, old, watched, fresh = _run(scenario())

    assert closed == [old.page_id]
    with pytest.raises(KeyError):
        manager.page_for("s1")
    assert manager.page_for("s2", watched.page_id).page_id == watched.page_id
    assert manager.page_for("s3", fresh.page_id).page_id == fresh.page_id


def test_sweep_is_disabled_by_a_zero_timeout(rig):
    manager, _t, _b, _l = rig
    manager.config["idle_timeout_s"] = 0.0

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.last_used = 0.0
        return await manager.sweep_idle_pages(), page

    closed, page = _run(scenario())

    assert closed == []
    assert manager.page_for("s1").page_id == page.page_id


def test_shutdown_stops_the_sweeper(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.ensure_started()
        await manager.shutdown()
        return manager._sweeper

    assert _run(scenario()) is None


# ------------------------------------------------------------ element verbs
#
# hover / select / check / drag / upload / wait / get / check_state are one JS
# round trip over the snapshot's xpath plus (for drag) real input events, the
# same contract click/type already had. The replies below are the shapes the
# browser-side probe returns.


def _element_reply(rig, reply: dict) -> tuple:
    """Point Runtime.evaluate at one canned element-probe reply."""
    manager, transport, _browser, _launched = rig
    payload = json.dumps(reply)

    def evaluate(session, params):
        if params.get("returnByValue") is False:
            return {"result": {"objectId": "obj-1"}}
        return {"result": {"value": payload}}

    transport.handlers["Runtime.evaluate"] = evaluate
    return manager, transport


def test_hover_by_ref_moves_the_mouse_to_the_element_centre(rig):
    manager, transport = _element_reply(rig, {"ok": True, "x": 12.5, "y": 34.0, "tag": "button"})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e5": '//*[@id="b"]'}
        return await manager.hover("s1", ref="e5")

    outcome = _run(scenario())

    assert outcome["hovered"] == "e5"
    move = next(call for call in transport.calls if call["method"] == "Input.dispatchMouseEvent")
    assert move["params"] == {**move["params"], "type": "mouseMoved", "x": 12.5, "y": 34.0}


def test_hover_needs_a_ref_or_coordinates(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="x/y"):
            await manager.hover("s1")

    _run(scenario())


def test_select_reports_the_chosen_value(rig):
    manager, _t = _element_reply(rig, {"ok": True, "value": "opt1", "label": "Option 1"})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e5": '//*[@id="sel"]'}
        return await manager.select_option("s1", ref="e5", value="opt1")

    outcome = _run(scenario())

    assert outcome["selected"] == "opt1"
    assert outcome["label"] == "Option 1"


def test_select_refuses_an_unknown_option(rig):
    manager, _t = _element_reply(rig, {"ok": False, "reason": "no matching option", "count": 3})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e5": '//*[@id="sel"]'}
        with pytest.raises(ValueError, match="no matching option"):
            await manager.select_option("s1", ref="e5", value="nope")

    _run(scenario())


def test_check_reports_the_resulting_state(rig):
    manager, _t = _element_reply(rig, {"ok": True, "checked": True, "changed": True})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e2": '//*[@id="cb"]'}
        return await manager.set_checked("s1", ref="e2", checked=True)

    outcome = _run(scenario())

    assert outcome["checked"] is True and outcome["changed"] is True


def test_check_refuses_a_non_checkbox(rig):
    manager, _t = _element_reply(rig, {"ok": False, "reason": "not a checkbox or radio"})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e2": '//*[@id="txt"]'}
        with pytest.raises(ValueError, match="not a checkbox"):
            await manager.set_checked("s1", ref="e2")

    _run(scenario())


def test_drag_dispatches_press_moves_and_release(rig):
    manager, transport = _element_reply(rig, {"ok": True, "sx": 10, "sy": 20, "tx": 100, "ty": 200})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": '//*[@id="src"]', "e4": '//*[@id="dst"]'}
        return await manager.drag("s1", ref="e1", target_ref="e4", steps=3)

    outcome = _run(scenario())

    assert outcome["dragged"] == ["e1", "e4"]
    kinds = [
        call["params"]["type"]
        for call in transport.calls
        if call["method"] == "Input.dispatchMouseEvent"
    ]
    assert kinds[0] == "mouseMoved"
    assert kinds.count("mousePressed") == 1
    assert kinds[-1] == "mouseReleased"
    assert len(kinds) == 1 + 1 + 3 + 1  # move + press + 3 interpolated moves + release
    release = [c for c in transport.calls if c["method"] == "Input.dispatchMouseEvent"][-1]
    assert (release["params"]["x"], release["params"]["y"]) == (100, 200)


def test_upload_sets_files_on_the_resolved_object(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(bm, "current_project_dir", lambda session_id: tmp_path)
    manager, transport = _element_reply(rig, {})
    target = tmp_path / "doc.pdf"
    target.write_bytes(b"%PDF-1.4")

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": '//*[@id="file"]'}
        return await manager.upload_file("s1", ref="e1", files=[str(target)])

    outcome = _run(scenario())

    assert outcome["uploaded"] == 1
    set_call = next(call for call in transport.calls if call["method"] == "DOM.setFileInputFiles")
    assert set_call["params"] == {"files": [str(target)], "objectId": "obj-1"}


def test_upload_refuses_a_file_outside_the_session_roots(rig, tmp_path, monkeypatch):
    """An upload sends CONTENT to a page — a home/secret path is not a source."""
    monkeypatch.setattr(bm, "current_project_dir", lambda session_id: tmp_path / "project")
    (tmp_path / "project").mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("hunter2")
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="outside the session"):
            await manager.upload_file("s1", ref="e1", files=[str(outside)])

    _run(scenario())


def test_upload_refuses_a_missing_file(rig, tmp_path):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="file not found"):
            await manager.upload_file("s1", ref="e1", files=[str(tmp_path / "nope.pdf")])

    _run(scenario())


def test_wait_returns_when_the_condition_holds(rig):
    manager, transport, _b, _l = rig
    transport.handlers["Runtime.evaluate"] = lambda s, p: {"result": {"value": True}}

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e5": '//*[@id="done"]'}
        return await manager.wait_for("s1", ref="e5", timeout=1.0)

    outcome = _run(scenario())

    assert outcome["matched"] == "ref e5"
    assert outcome["waited_s"] >= 0


def test_wait_times_out_with_a_readable_error(rig):
    manager, transport, _b, _l = rig
    transport.handlers["Runtime.evaluate"] = lambda s, p: {"result": {"value": False}}

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="timed out"):
            await manager.wait_for("s1", text="Done", timeout=0.1)

    _run(scenario())


def test_get_reads_the_requested_property(rig):
    manager, _t = _element_reply(
        rig,
        {
            "ok": True,
            "text": "a link",
            "html": "<a href='/x'>a link</a>",
            "value": None,
            "attr": "/x",
            "rect": {"x": 1, "y": 2, "width": 3, "height": 4},
            "tag": "a",
        },
    )

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e3": '//*[@id="link"]'}
        return await manager.get_element_info("s1", ref="e3", target="attr", attr="href")

    outcome = _run(scenario())

    assert outcome["attr"] == "/x"
    assert outcome["tag"] == "a"
    assert "text" not in outcome


def test_get_attr_requires_the_attribute_name(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        with pytest.raises(ValueError, match="attr"):
            await manager.get_element_info("s1", ref="e3", target="attr")

    _run(scenario())


def test_check_state_returns_the_boolean(rig):
    manager, _t = _element_reply(rig, {"ok": True, "value": True})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e3": '//*[@id="x"]'}
        return await manager.check_state("s1", ref="e3", state="visible")

    outcome = _run(scenario())

    assert outcome["state"] == "visible" and outcome["value"] is True


def test_auto_screenshot_is_off_by_default(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.auto_screenshot_block("s1")

    assert _run(scenario()) is None


def test_auto_screenshot_returns_an_image_block_when_enabled(rig):
    manager, _t, _b, _l = rig
    manager.config["auto_screenshot"] = 1

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.auto_screenshot_block("s1")

    block = _run(scenario())

    assert block["type"] == "image_url"
    assert block["image_url"]["url"].startswith("data:image/png;base64,")


def test_auto_screenshot_skips_an_oversized_capture(rig):
    manager, _t, _b, _l = rig
    manager.config["auto_screenshot"] = 1
    manager.config["auto_screenshot_max_bytes"] = 5

    async def scenario():
        await manager.open_page("s1", "about:blank")
        return await manager.auto_screenshot_block("s1")

    assert _run(scenario()) is None


# --------------------------------------------------- deep refs (shadow/iframe)


def _deep_path() -> list[dict]:
    """A shadow-DOM locator: host div → its shadow root → button."""
    return [
        {"tag": "div", "index": 0, "descend": "shadow"},
        {"tag": "button", "index": 0, "descend": None},
    ]


def test_a_chain_ref_emits_the_shared_resolver(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": _deep_path()}
        return manager._ref_expression(page, "e1")

    expression = _run(scenario())

    assert "shadowRoot" in expression
    assert '"descend": "shadow"' in expression
    assert "document.evaluate" not in expression


def test_a_legacy_string_ref_still_uses_document_evaluate(rig):
    manager, _t, _b, _l = rig

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": "//button[1]"}
        return manager._ref_expression(page, "e1")

    assert "document.evaluate" in _run(scenario())


def test_click_resolves_a_chain_ref_through_the_resolver(rig):
    manager, transport = _element_reply(rig, {"ok": True, "tag": "button", "text": "Deep"})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": _deep_path()}
        return await manager.click("s1", ref="e1")

    outcome = _run(scenario())

    assert outcome["clicked"] == "e1"
    expression = next(
        call["params"]["expression"]
        for call in transport.calls
        if call["method"] == "Runtime.evaluate"
    )
    assert "shadowRoot" in expression


def test_drag_resolves_both_chain_refs(rig):
    manager, transport = _element_reply(rig, {"ok": True, "sx": 1, "sy": 2, "tx": 30, "ty": 40})

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": _deep_path(), "e4": [{"tag": "div", "index": 1, "descend": None}]}
        return await manager.drag("s1", ref="e1", target_ref="e4", steps=1)

    _run(scenario())
    expression = next(
        call["params"]["expression"]
        for call in transport.calls
        if call["method"] == "Runtime.evaluate"
    )
    assert expression.count("shadowRoot") >= 2 or expression.count("querySelectorAll") >= 2


def test_wait_for_a_chain_ref_uses_the_resolver(rig):
    manager, transport, _b, _l = rig
    transport.handlers["Runtime.evaluate"] = lambda s, p: {"result": {"value": True}}

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e1": _deep_path()}
        return await manager.wait_for("s1", ref="e1", timeout=1.0)

    _run(scenario())
    expression = next(
        call["params"]["expression"]
        for call in transport.calls
        if call["method"] == "Runtime.evaluate"
    )
    assert "shadowRoot" in expression


def test_type_into_a_chain_ref_uses_the_resolver(rig):
    manager, transport, _b, _l = rig
    transport.handlers["Runtime.evaluate"] = lambda s, p: {"result": {"value": "ok"}}

    async def scenario():
        page = await manager.open_page("s1", "about:blank")
        page.refs = {"e2": _deep_path()}
        return await manager.type_text("s1", "hello", ref="e2")

    outcome = _run(scenario())

    assert outcome["typed"] == 5
    expression = next(
        call["params"]["expression"]
        for call in transport.calls
        if call["method"] == "Runtime.evaluate"
    )
    assert "shadowRoot" in expression
