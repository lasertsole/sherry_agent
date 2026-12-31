"""Tests for the IMAP/SMTP email tool and its deterministic mock backend."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.tools import _MAIN_TOOLS_BUILDERS
from agent.tools.email.tool import (
    EmailTool,
    _decode_header,
    _imap_body,
    _imap_connection,
    _imap_read,
    _imap_search,
    _send_smtp,
    build_email_tool,
)

pytestmark = [pytest.mark.unit]


def _tool() -> EmailTool:
    tool = build_email_tool()
    assert isinstance(tool, EmailTool)
    return tool


def test_email_tool_registered_and_metadata() -> None:
    assert build_email_tool in _MAIN_TOOLS_BUILDERS
    tool = _tool()
    assert tool.name == "email"
    assert tool.metadata["scope"] == "main_only"
    assert tool.metadata["high_risk"] is True
    assert "search" in tool.metadata["idempotent_actions"]


def test_mock_backend_send_search_read_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHERRY_EMAIL_BACKEND", "mock")
    monkeypatch.setenv("SHERRY_EMAIL_MOCK_DIR", str(tmp_path))
    monkeypatch.setenv("EMAIL_USER", "ops@example.com")
    monkeypatch.setenv("EMAIL_PASS", "secret-should-not-leak")
    tool = _tool()
    status = json.loads(tool._run(action="status"))
    assert status["backend"] == "mock" and status["folders"]["Sent"] == 0

    sent = json.loads(
        tool._run(action="send", to="a@example.com", subject="Q4", body="Revenue 125000")
    )
    assert sent["sent"] is True
    found = json.loads(tool._run(action="search", folder="Sent", query="revenue"))
    assert [row["id"] for row in found["messages"]] == [sent["id"]]
    assert "Revenue" in found["messages"][0]["subject"] or found["messages"][0]["id"]
    read = json.loads(tool._run(action="read", folder="Sent", message_id=sent["id"]))
    assert read["body"] == "Revenue 125000"
    assert "secret-should-not-leak" not in json.dumps(read)

    # Seed an INBOX message and filter it with the query.
    payload = json.loads((tmp_path / "mailbox.json").read_text(encoding="utf-8"))
    payload["folders"]["INBOX"] = [
        {"id": "m1", "from": "x@y", "to": "ops@example.com", "subject": "Hello", "body": "Hi"},
        {"id": "m2", "from": "x@y", "to": "ops@example.com", "subject": "Other", "body": "Nope"},
    ]
    (tmp_path / "mailbox.json").write_text(json.dumps(payload), encoding="utf-8")
    rows = json.loads(tool._run(action="search", folder="INBOX", query="hello"))["messages"]
    assert [row["id"] for row in rows] == ["m1"]
    assert "Error: message_id" in tool._run(action="read")
    assert "Error: message" in tool._run(action="read", message_id="nope")
    assert "Error: to and subject" in tool._run(action="send", to="x@y")


def test_email_tool_requires_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SHERRY_EMAIL_BACKEND", raising=False)
    monkeypatch.delenv("EMAIL_IMAP_HOST", raising=False)
    monkeypatch.delenv("EMAIL_USER", raising=False)
    monkeypatch.delenv("EMAIL_PASS", raising=False)
    tool = _tool()
    assert "not configured" in tool._run(action="status")
    assert "not configured" in tool._run(action="search")

    monkeypatch.setenv("SHERRY_EMAIL_BACKEND", "mock")
    monkeypatch.delenv("SHERRY_EMAIL_MOCK_DIR", raising=False)
    assert "SHERRY_EMAIL_MOCK_DIR" in tool._run(action="search")

    monkeypatch.setenv("SHERRY_EMAIL_BACKEND", "mock")
    monkeypatch.setenv("SHERRY_EMAIL_MOCK_DIR", str(tmp_path))
    (tmp_path / "mailbox.json").write_text("[]", encoding="utf-8")
    assert "invalid mock mailbox" in tool._run(action="status")


def test_imap_and_smtp_paths_with_fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMAIL_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("EMAIL_USER", "u@example.com")
    monkeypatch.setenv("EMAIL_PASS", "pw")
    monkeypatch.setenv("EMAIL_SMTP_HOST", "smtp.example.com")

    class FakeIMAP:
        def __init__(self, host: str, port: int) -> None:
            self.host, self.port, self.selected, self.logged_out = host, port, None, False

        def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
            assert (user, password) == ("u@example.com", "pw")
            return "OK", [b"logged in"]

        def select(self, folder: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            self.selected = (folder, readonly)
            return "OK", [b"1"]

        def search(self, charset: str, query: str) -> tuple[str, list[bytes]]:
            assert query == "ALL"
            return "OK", [b"1 2"]

        def fetch(self, message_id: object, spec: str) -> tuple[str, list[object]]:
            raw = (
                b"From: send@example.com\r\nTo: u@example.com\r\nSubject: Report\r\n"
                b"Date: today\r\n\r\nBody text"
            )
            if str(message_id) == "2":
                return "OK", [(b"1 (RFC822)", raw)]
            return "NO", [b"missing"]

        def logout(self) -> None:
            self.logged_out = True

    monkeypatch.setattr("agent.tools.email.tool.imaplib.IMAP4_SSL", FakeIMAP)
    mono = _tool()
    assert json.loads(
        _imap_connection().__class__.__name__ == "FakeIMAP" and mono._run(action="status")
    )
    assert mono._run(action="status").find("imap.example.com") >= 0
    results = _imap_search("INBOX", "report", 5)
    assert len(results) == 1 and "Body text" in results[0]["body"]
    assert _imap_search("INBOX", "nomatch", 5) == []
    read = _imap_read("INBOX", "2")
    assert read is not None and read["subject"] == "Report"
    assert _imap_read("INBOX", "1") is None
    assert _decode_header(b"abc") == "abc"
    assert _decode_header(None) == ""

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int) -> None:
            self.host, self.port, self.sent, self.quit_called = host, port, [], False

        def login(self, user: str, password: str) -> tuple[int, bytes]:
            assert (user, password) == ("u@example.com", "pw")
            return 235, b"ok"

        def send_message(self, msg: object) -> dict:
            self.sent.append(msg)
            return {}

        def quit(self) -> None:
            self.quit_called = True

    monkeypatch.setattr("agent.tools.email.tool.smtplib.SMTP_SSL", FakeSMTP)
    sent = json.loads(mono._run(action="send", to="b@example.com", subject="Hi", body="Body"))
    assert sent["sent"] is True and sent["backend"] == "imap_smtp"
    assert _send_smtp("b@example.com", "Hi", "Body").startswith("sent <")
    assert mono._run(action="read", folder="INBOX", message_id="").startswith("Error:")


def test_imap_body_handles_multipart() -> None:
    import email as email_mod

    msg = email_mod.message_from_string(
        "MIME-Version: 1.0\nContent-Type: multipart/alternative; boundary=b\n\n"
        "--b\nContent-Type: text/plain; charset=utf-8\n\nhello\n--b--\n"
    )
    assert _imap_body(msg) == "hello"
