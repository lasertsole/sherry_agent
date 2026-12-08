"""Passive browser debug capture: console, exceptions, failed requests, buffers.

The manager is exercised directly (no Chromium): canned CDP events go through
the same sink the transport calls, so the wire shapes and filters are pinned
without a browser process.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from config.features import BROWSER_AGENT, BrowserAgentConfig
from server.service.browser_manager import BrowserManager, BrowserPage, BrowserTransport

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


def _manager(**overrides: Any) -> BrowserManager:
    config = {
        **BROWSER_AGENT,
        "enabled": 1,
        "debug_capture": 1,
        "debug_buffer_max": 5,
        "op_timeout_s": 0.05,
        **overrides,
    }
    # Overrides are dynamic; the base config is the real typed dict.
    return BrowserManager(config=cast(BrowserAgentConfig, config))


def _page(manager: BrowserManager, **overrides: Any) -> BrowserPage:
    page = BrowserPage(
        page_id="p1",
        target_id="t1",
        cdp_session="s1",
        session_id="sess",
        **overrides,
    )
    manager._pages[page.page_id] = page
    return page


def test_console_arguments_become_readable_text():
    manager = _manager()
    page = _page(manager)

    manager._debug_sink(
        page,
        "Runtime.consoleAPICalled",
        {
            "type": "error",
            "args": [
                {"type": "string", "value": "boom"},
                {"type": "object", "description": "Object"},
                {"type": "number", "unserializableValue": "NaN"},
            ],
        },
    )

    event = page.console_events[-1]
    assert event["level"] == "error"
    assert event["kind"] == "console"
    assert event["text"] == "boom Object NaN"


def test_uncaught_exception_carries_the_stack():
    manager = _manager()
    page = _page(manager)

    manager._debug_sink(
        page,
        "Runtime.exceptionThrown",
        {
            "exceptionDetails": {
                "text": "Uncaught",
                "url": "app.js",
                "lineNumber": 9,
                "columnNumber": 4,
                "exception": {"type": "object", "description": "ReferenceError: foo"},
                "stackTrace": {
                    "callFrames": [
                        {
                            "functionName": "handler",
                            "url": "app.js",
                            "lineNumber": 8,
                            "columnNumber": 1,
                        },
                        {"functionName": "", "url": "app.js", "lineNumber": 3, "columnNumber": 2},
                    ]
                },
            }
        },
    )

    event = page.console_events[-1]
    assert event["kind"] == "exception"
    assert event["level"] == "error"
    assert "ReferenceError: foo" in event["text"]
    assert event["line"] == 10 and event["column"] == 5
    assert event["stack"][0] == {"function": "handler", "url": "app.js", "line": 9, "column": 2}


def test_browser_log_entries_are_level_mapped():
    manager = _manager()
    page = _page(manager)

    manager._debug_sink(
        page,
        "Log.entryAdded",
        {
            "entry": {
                "level": "warning",
                "text": "deprecated",
                "source": "deprecation",
                "lineNumber": 2,
            }
        },
    )

    event = page.console_events[-1]
    assert event["kind"] == "log"
    assert event["level"] == "warn"
    assert event["line"] == 3


def test_only_failed_responses_are_buffered():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page,
        "Network.requestWillBeSent",
        {"requestId": "r1", "request": {"url": "https://x.test/api", "method": "POST"}},
    )

    manager._debug_sink(
        page,
        "Network.responseReceived",
        {
            "requestId": "r1",
            "type": "Fetch",
            "response": {
                "url": "https://x.test/api",
                "status": 200,
                "mimeType": "application/json",
            },
        },
    )
    assert page.network_events == []

    manager._debug_sink(
        page,
        "Network.responseReceived",
        {
            "requestId": "r1",
            "type": "Fetch",
            "response": {"url": "https://x.test/api", "status": 404, "mimeType": "text/html"},
        },
    )
    event = page.network_events[-1]
    assert event["status"] == 404
    assert event["method"] == "POST"
    assert event["url"] == "https://x.test/api"


def test_loading_failed_names_the_request_url():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page,
        "Network.requestWillBeSent",
        {"requestId": "r2", "request": {"url": "https://x.test/missing", "method": "GET"}},
    )

    manager._debug_sink(
        page,
        "Network.loadingFailed",
        {"requestId": "r2", "type": "Fetch", "errorText": "net::ERR_CONNECTION_REFUSED"},
    )

    event = page.network_events[-1]
    assert event["kind"] == "failure"
    assert event["url"] == "https://x.test/missing"
    assert "ERR_CONNECTION_REFUSED" in event["error"]


def test_buffers_are_capped():
    manager = _manager(debug_buffer_max=3)
    page = _page(manager)

    for index in range(10):
        manager._debug_sink(
            page,
            "Runtime.consoleAPICalled",
            {"type": "log", "args": [{"type": "string", "value": str(index)}]},
        )

    assert [event["text"] for event in page.console_events] == ["7", "8", "9"]


def test_main_frame_navigation_clears_but_a_subframe_does_not():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page,
        "Runtime.consoleAPICalled",
        {"type": "log", "args": [{"type": "string", "value": "x"}]},
    )

    manager._debug_sink(page, "Page.frameNavigated", {"frame": {"id": "child", "parentId": "root"}})
    assert len(page.console_events) == 1

    manager._debug_sink(page, "Page.frameNavigated", {"frame": {"id": "root"}})
    assert page.console_events == []
    assert page.network_events == []


def test_console_events_filter_and_cap():
    manager = _manager()
    page = _page(manager)
    for level, text in (("error", "e1"), ("info", "i1"), ("error", "e2")):
        manager._debug_sink(
            page,
            "Runtime.consoleAPICalled",
            {"type": level, "args": [{"type": "string", "value": text}]},
        )

    outcome = manager.console_events("sess", level="error")

    assert outcome["enabled"] is True
    assert [event["text"] for event in outcome["events"]] == ["e1", "e2"]
    assert outcome["buffered"] == 3


def test_network_events_filters():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page,
        "Network.responseReceived",
        {"requestId": "a", "response": {"url": "https://x.test/a", "status": 404}},
    )
    manager._debug_sink(
        page,
        "Network.responseReceived",
        {"requestId": "b", "response": {"url": "https://x.test/b", "status": 500}},
    )
    manager._debug_sink(page, "Network.loadingFailed", {"requestId": "c", "errorText": "refused"})

    only_500 = manager.network_events("sess", min_status=500, include_failures=False)
    assert [request["status"] for request in only_500["requests"]] == [500]

    without_failures = manager.network_events("sess", min_status=0, include_failures=False)
    assert [request["url"] for request in without_failures["requests"]] == [
        "https://x.test/a",
        "https://x.test/b",
    ]


def test_capture_disabled_reports_not_enabled(monkeypatch):
    # The LIVE switch is sherry.jsonc's browser.debug_capture, with the env as
    # an override; the manager config value is only the last-resort fallback.
    monkeypatch.setenv("SHERRY_BROWSER_DEBUG_CAPTURE", "0")
    manager = _manager()
    _page(manager)

    outcome = manager.console_events("sess")

    assert outcome["enabled"] is False
    assert outcome["events"] == []


def test_the_app_config_switch_is_read_live(monkeypatch):
    manager = _manager()

    monkeypatch.delenv("SHERRY_BROWSER_DEBUG_CAPTURE", raising=False)
    monkeypatch.setattr("config.sherry_settings.get_sherry_setting", lambda _key: False)
    assert manager._debug_capture_enabled() is False

    monkeypatch.setattr("config.sherry_settings.get_sherry_setting", lambda _key: True)
    assert manager._debug_capture_enabled() is True


def test_enable_debug_capture_calls_the_three_domains_once():
    class _FakeTransport:
        connected = True

        def __init__(self) -> None:
            self.calls: list[str] = []

        async def call(self, method: str, session: str | None = None, **params: Any):
            self.calls.append(method)
            return {}

    manager = _manager()
    page = _page(manager)
    transport = _FakeTransport()
    manager._transport = cast(BrowserTransport, transport)

    asyncio.run(manager._enable_debug_capture(page))
    asyncio.run(manager._enable_debug_capture(page))

    assert transport.calls == ["Runtime.enable", "Network.enable", "Log.enable"]
    assert page.debug_capture is True


# ---------------------------------------------------- WebSocket capture (one row)


def _ws_events() -> tuple[dict, dict, dict, dict]:
    return (
        {"requestId": "w1", "url": "wss://fake.test/ws"},
        {"requestId": "w1", "response": {"status": 101}},
        {"requestId": "w1"},
        {"requestId": "w1"},
    )


def test_a_websocket_is_one_row_with_frame_counts():
    manager = _manager()
    page = _page(manager)
    created, handshake, sent, received = _ws_events()

    manager._debug_sink(page, "Network.webSocketCreated", created)
    manager._debug_sink(page, "Network.webSocketHandshakeResponseReceived", handshake)
    for _ in range(3):
        manager._debug_sink(page, "Network.webSocketFrameSent", sent)
    for _ in range(5):
        manager._debug_sink(page, "Network.webSocketFrameReceived", received)

    rows = [event for event in page.network_events if event["kind"] == "websocket"]
    assert len(rows) == 1, "frame events must not append rows"
    row = rows[0]
    assert row["status"] == 101 and row["phase"] == "open"
    assert row["frames_sent"] == 3 and row["frames_received"] == 5
    assert row["url"] == "wss://fake.test/ws"


def test_a_failed_websocket_handshake_is_marked():
    manager = _manager()
    page = _page(manager)

    manager._debug_sink(
        page, "Network.webSocketCreated", {"requestId": "w2", "url": "wss://fake.test/bad"}
    )
    manager._debug_sink(
        page,
        "Network.webSocketHandshakeResponseReceived",
        {"requestId": "w2", "response": {"status": 403}},
    )

    row = next(event for event in page.network_events if event["kind"] == "websocket")
    assert row["phase"] == "handshake_failed"
    assert row["error"] == "handshake HTTP 403"


def test_a_websocket_frame_error_names_the_connection():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page, "Network.webSocketCreated", {"requestId": "w3", "url": "wss://fake.test/ws"}
    )
    manager._debug_sink(
        page,
        "Network.webSocketFrameError",
        {"requestId": "w3", "errorMessage": "Invalid frame header"},
    )

    row = next(event for event in page.network_events if event["kind"] == "websocket")
    assert row["phase"] == "error"
    assert row["error"] == "Invalid frame header"


def test_a_close_after_an_error_stays_a_failure():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page, "Network.webSocketCreated", {"requestId": "w6", "url": "wss://fake.test/down"}
    )
    manager._debug_sink(
        page,
        "Network.webSocketFrameError",
        {"requestId": "w6", "errorMessage": "Error in connection establishment"},
    )
    manager._debug_sink(page, "Network.webSocketClosed", {"requestId": "w6"})

    row = next(event for event in page.network_events if event["kind"] == "websocket")
    assert row["phase"] == "error"
    assert "connection establishment" in row["error"]


def test_network_events_can_exclude_or_include_websockets():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page, "Network.webSocketCreated", {"requestId": "w4", "url": "wss://fake.test/ws"}
    )

    included = manager.network_events("sess")
    excluded = manager.network_events("sess", include_websockets=False)

    assert any(row["kind"] == "websocket" for row in included["requests"])
    assert all(row["kind"] != "websocket" for row in excluded["requests"])


def test_navigation_clears_the_websocket_map():
    manager = _manager()
    page = _page(manager)
    manager._debug_sink(
        page, "Network.webSocketCreated", {"requestId": "w5", "url": "wss://fake.test/ws"}
    )
    assert page.websockets

    manager._debug_sink(page, "Page.frameNavigated", {"frame": {"id": "root", "parentId": None}})

    assert page.websockets == {}
    assert page.network_events == []
