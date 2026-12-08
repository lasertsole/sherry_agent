"""Tests for server/trigger/http/messages.py — history pagination validation.

Drives the handlers directly (no Robyn server started). Client-input errors are
returned as structured 400 responses at the boundary; ``turn_page_size`` is
capped there so an unbounded page request can never reach the store.
"""

import asyncio

import pytest

from tests.server.conftest import http_response

from server.trigger.http import messages as messages_http

pytestmark = [pytest.mark.module, pytest.mark.timeout(60)]


class _FakeRequest:
    def __init__(self, query_params: dict):
        self.query_params = query_params


def _call_handler(query: dict):
    return http_response(messages_http.get_history_by_turn_page(_FakeRequest(query)))


def _recording_stub(calls: list):
    def _stub(*args):
        calls.append(args)
        return []

    return _stub


def test_turn_page_size_over_cap_rejected(monkeypatch):
    calls: list = []
    monkeypatch.setattr(messages_http, "_get_history_by_turn_page", _recording_stub(calls))

    response = _call_handler(
        {
            "session_id": "s1",
            "min_turn_num": "1",
            "turn_page_size": "201",
            "turn_page_num": "1",
        }
    )

    assert calls == []
    assert int(response.status_code) == 400
    assert "turn_page_size must be <= 200" in response.description


def test_turn_page_size_at_cap_allowed(monkeypatch):
    calls: list = []
    monkeypatch.setattr(messages_http, "_get_history_by_turn_page", _recording_stub(calls))

    _call_handler(
        {
            "session_id": "s1",
            "min_turn_num": "1",
            "turn_page_size": "200",
            "turn_page_num": "1",
        }
    )

    assert calls == [("s1", "1", "200", "1")]


class _FakeJsonRequest:
    def __init__(self, payload: dict):
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def _stub_clear_session(calls: list):
    async def _stub(**kwargs):
        calls.append(kwargs)

    return _stub


def test_clear_session_rejects_traversal_session_id(monkeypatch):
    """The traversal id dies at the boundary; the DAO is never called."""
    calls: list = []
    monkeypatch.setattr(messages_http, "clear_session", _stub_clear_session(calls))

    response = http_response(
        messages_http.clear_session_handler(_FakeJsonRequest({"session_id": "../../workspace"}))
    )

    assert calls == []
    assert int(response.status_code) == 400
    assert "invalid session_id" in response.description


def test_clear_session_rejects_none_session_id(monkeypatch):
    calls: list = []
    monkeypatch.setattr(messages_http, "clear_session", _stub_clear_session(calls))

    response = http_response(messages_http.clear_session_handler(_FakeJsonRequest({})))

    assert calls == []
    assert int(response.status_code) == 400
    assert "session_id is required" in response.description


def test_clear_session_rejects_invalid_json(monkeypatch):
    calls: list = []
    monkeypatch.setattr(messages_http, "clear_session", _stub_clear_session(calls))

    class _BadRequest:
        def json(self):
            raise ValueError("bad json")

    response = http_response(messages_http.clear_session_handler(_BadRequest()))

    assert calls == []
    assert int(response.status_code) == 400
    assert "JSON body required" in response.description


def test_clear_session_passes_valid_session_id(monkeypatch):
    calls: list = []
    monkeypatch.setattr(messages_http, "clear_session", _stub_clear_session(calls))

    http_response(messages_http.clear_session_handler(_FakeJsonRequest({"session_id": "s1"})))

    assert calls == [{"session_id": "s1"}]


def test_history_read_runs_off_the_event_loop(monkeypatch):
    """The store read is blocking SQLite: the handler must offload it."""
    observed: dict = {}

    def probe(*args):
        try:
            asyncio.get_running_loop()
            observed["off_loop"] = False
        except RuntimeError:
            observed["off_loop"] = True
        observed["args"] = args
        return []

    monkeypatch.setattr(messages_http, "_get_history_by_turn_page", probe)

    _call_handler(
        {
            "session_id": "s1",
            "min_turn_num": "1",
            "turn_page_size": "20",
            "turn_page_num": "1",
        }
    )

    assert observed["off_loop"] is True
    assert observed["args"] == ("s1", "1", "20", "1")


def test_missing_history_session_answers_400():
    response = _call_handler({})

    assert int(response.status_code) == 400
    assert "session_id is required" in response.description


def test_pending_interrupt_without_session_answers_400():
    async def _stub(_sid):
        raise AssertionError("the service must not be called without a session")

    original = messages_http._get_pending_interrupt
    messages_http._get_pending_interrupt = _stub
    try:
        response = http_response(messages_http.get_pending_interrupt_handler(_FakeRequest({})))
    finally:
        messages_http._get_pending_interrupt = original

    assert int(response.status_code) == 400
    assert "session_id is required" in response.description
