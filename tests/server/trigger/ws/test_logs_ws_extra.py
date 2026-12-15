"""P2-6: the /logs/ws frame carries a whitelisted subset of ``record.extra``.

The browser log panel used to receive no identity fields, so a live stream
could not be filtered by session. Only the six explicit keys cross the wire.
"""

from __future__ import annotations

import json

from server.trigger.ws.logs import _serialize_record


def test_serialize_record_forwards_whitelist_and_filters_rest():
    record = {
        "time": "2026-01-01T00:00:00",
        "level": type("L", (), {"name": "INFO"})(),
        "name": "mod",
        "function": "fn",
        "line": 42,
        "message": "hello",
        "extra": {
            "session_id": "s1",
            "turn_id": "t1",
            "parent_session_id": "p1",
            "agent": "subagent",
            "component": "curator",
            "job_id": "j1",
            "secret_token": "must-not-cross",
            "middleware": "m1",
        },
    }

    frame = json.loads(_serialize_record(record))
    extra = frame["data"]["extra"]

    assert extra["session_id"] == "s1"
    assert extra["turn_id"] == "t1"
    assert extra["parent_session_id"] == "p1"
    assert extra["agent"] == "subagent"
    assert extra["component"] == "curator"
    assert extra["job_id"] == "j1"
    assert "secret_token" not in extra
    assert "middleware" not in extra
    assert set(extra) == {
        "session_id",
        "turn_id",
        "parent_session_id",
        "agent",
        "component",
        "job_id",
    }


def test_serialize_record_without_extra_is_safe():
    record = {
        "time": "t",
        "level": type("L", (), {"name": "INFO"})(),
        "name": "mod",
        "function": "fn",
        "line": 1,
        "message": "x",
        "extra": None,
    }
    frame = json.loads(_serialize_record(record))
    assert frame["data"]["extra"] == {}
