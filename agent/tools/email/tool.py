"""``email`` action tool — IMAP/SMTP email with a local mock backend for evals.

Configuration comes from the environment (never from logs or memory):
``EMAIL_IMAP_HOST`` / ``EMAIL_IMAP_PORT`` / ``EMAIL_SMTP_HOST`` /
``EMAIL_SMTP_PORT`` / ``EMAIL_USER`` / ``EMAIL_PASS``. Set
``SHERRY_EMAIL_BACKEND=mock`` and ``SHERRY_EMAIL_MOCK_DIR=<dir>`` for the
deterministic local mailbox used by evals and tests.
"""

from __future__ import annotations

import email
import imaplib
import json
import os
import smtplib
import uuid
from datetime import UTC, datetime
from email.message import EmailMessage, Message
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Literal, override

from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from pydantic import BaseModel, Field

from agent.tools.pub_base import SessionId


class EmailInput(BaseModel):
    """Arguments for the ``email`` tool."""

    action: Literal["search", "read", "send", "status"] = Field(
        description="search: list matching messages; read: fetch one message by id; "
        "send: send a message; status: show active backend/account."
    )
    folder: str = Field(default="INBOX", description="Mailbox folder for search/read.")
    query: str = Field(default="", description="Substring filter for search (subject/from/body).")
    message_id: str = Field(default="", description="Message id returned by search (read).")
    to: str = Field(default="", description="Recipient address(es), comma-separated (send).")
    subject: str = Field(default="", description="Message subject (send).")
    body: str = Field(default="", description="Plain-text body (send).")
    limit: int = Field(default=10, description="Maximum messages returned by search.")
    session_id: SessionId = ""


def _backend() -> str:
    return os.getenv("SHERRY_EMAIL_BACKEND", "smtp").strip().lower() or "smtp"


def _mock_dir() -> Path:
    raw = os.getenv("SHERRY_EMAIL_MOCK_DIR", "").strip()
    if not raw:
        raise ValueError("email mock backend needs SHERRY_EMAIL_MOCK_DIR")
    return Path(raw).expanduser()


def _mock_path() -> Path:
    return _mock_dir() / "mailbox.json"


def _load_mock() -> dict[str, Any]:
    path = _mock_path()
    if not path.is_file():
        return {"folders": {"INBOX": [], "Sent": []}}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"invalid mock mailbox at {path}")
    payload.setdefault("folders", {"INBOX": [], "Sent": []})
    return payload


def _save_mock(payload: dict[str, Any]) -> None:
    path = _mock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _mock_search(
    payload: dict[str, Any], folder: str, query: str, limit: int
) -> list[dict[str, Any]]:
    messages = list(payload.get("folders", {}).get(folder, []))
    needle = query.strip().lower()
    if needle:
        messages = [
            item
            for item in messages
            if needle
            in " ".join(
                str(item.get(key) or "") for key in ("subject", "from", "to", "body")
            ).lower()
        ]
    return messages[: max(1, limit)]


def _imap_connection() -> imaplib.IMAP4_SSL:
    host = os.getenv("EMAIL_IMAP_HOST", "").strip()
    user = os.getenv("EMAIL_USER", "").strip()
    password = os.getenv("EMAIL_PASS", "")
    if not host or not user or not password:
        raise ValueError(
            "email is not configured: set EMAIL_IMAP_HOST, EMAIL_USER and EMAIL_PASS "
            "(or SHERRY_EMAIL_BACKEND=mock with SHERRY_EMAIL_MOCK_DIR)"
        )
    port = int(os.getenv("EMAIL_IMAP_PORT", "993") or "993")
    client = imaplib.IMAP4_SSL(host, port)
    client.login(user, password)
    return client


def _decode_header(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _imap_search(folder: str, query: str, limit: int) -> list[dict[str, Any]]:
    client = _imap_connection()
    try:
        client.select(folder, readonly=True)
        typ, data = client.search(None, "ALL")
        if typ != "OK":
            return []
        ids = _decode_header(data[0]).split()[-max(1, limit) :]
        results: list[dict[str, Any]] = []
        needle = query.strip().lower()
        for raw_id in reversed(ids):
            typ, fetched = client.fetch(raw_id, "(RFC822)")
            if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
                continue
            msg = email.message_from_bytes(fetched[0][1])
            body = _imap_body(msg)
            row = {
                "id": raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id),
                "from": str(msg.get("From") or ""),
                "to": str(msg.get("To") or ""),
                "subject": str(msg.get("Subject") or ""),
                "date": str(msg.get("Date") or ""),
                "body": body[:4000],
            }
            if needle and needle not in " ".join(row.values()).lower():
                continue
            results.append(row)
        return results
    finally:
        client.logout()


def _payload_text(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def _imap_body(msg: Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                return _payload_text(part)
        return ""
    return _payload_text(msg)


def _imap_read(folder: str, message_id: str) -> dict[str, Any] | None:
    client = _imap_connection()
    try:
        client.select(folder, readonly=True)
        typ, fetched = client.fetch(message_id, "(RFC822)")
        if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
            return None
        msg = email.message_from_bytes(fetched[0][1])
        return {
            "id": message_id,
            "from": str(msg.get("From") or ""),
            "to": str(msg.get("To") or ""),
            "subject": str(msg.get("Subject") or ""),
            "date": str(msg.get("Date") or ""),
            "body": _imap_body(msg),
        }
    finally:
        client.logout()


def _send_smtp(to: str, subject: str, body: str) -> str:
    host = os.getenv("EMAIL_SMTP_HOST", "").strip()
    user = os.getenv("EMAIL_USER", "").strip()
    password = os.getenv("EMAIL_PASS", "")
    if not host or not user or not password:
        raise ValueError("email SMTP is not configured: set EMAIL_SMTP_HOST/EMAIL_USER/EMAIL_PASS")
    port = int(os.getenv("EMAIL_SMTP_PORT", "465") or "465")
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    client = smtplib.SMTP_SSL(host, port, timeout=30)
    try:
        client.login(user, password)
        client.send_message(msg)
    finally:
        client.quit()
    return f"sent <{uuid.uuid4().hex[:8]}@{parseaddr(user)[1] or 'sherry'}>"


class EmailTool(BaseTool):
    name: str = "email"
    description: str = (
        "Search, read, and send email. Supports a real IMAP/SMTP account configured "
        "via EMAIL_IMAP_HOST/EMAIL_SMTP_HOST/EMAIL_USER/EMAIL_PASS, or a local mock "
        "mailbox for evals (SHERRY_EMAIL_BACKEND=mock, SHERRY_EMAIL_MOCK_DIR). "
        "Use action=status first if unsure which backend is active."
    )
    args_schema: ArgsSchema | None = EmailInput
    metadata: dict[str, Any] | None = {
        "scope": "main_only",
        "concurrent_safe": False,
        "idempotent": False,
        "idempotent_actions": ["search", "read", "status"],
        "high_risk": True,
        "side_effect_scope": "system",
    }

    @override
    def _run(
        self,
        action: str,
        folder: str = "INBOX",
        query: str = "",
        message_id: str = "",
        to: str = "",
        subject: str = "",
        body: str = "",
        limit: int = 10,
        session_id: str = "",
    ) -> str:
        backend = _backend()
        try:
            if action == "status":
                if backend == "mock":
                    path = _mock_path()
                    counts = {
                        name: len(items) for name, items in _load_mock().get("folders", {}).items()
                    }
                    return json.dumps(
                        {
                            "backend": "mock",
                            "mailbox": str(path),
                            "account": "mock@local",
                            "folders": counts,
                        },
                        ensure_ascii=False,
                    )
                if not os.getenv("EMAIL_IMAP_HOST", "").strip():
                    raise ValueError(
                        "email is not configured: set EMAIL_IMAP_HOST/EMAIL_SMTP_HOST/"
                        "EMAIL_USER/EMAIL_PASS or SHERRY_EMAIL_BACKEND=mock"
                    )
                return json.dumps(
                    {
                        "backend": "imap_smtp",
                        "account": os.getenv("EMAIL_USER", ""),
                        "imap_host": os.getenv("EMAIL_IMAP_HOST", ""),
                        "smtp_host": os.getenv("EMAIL_SMTP_HOST", ""),
                    },
                    ensure_ascii=False,
                )
            if action == "search":
                if backend == "mock":
                    messages = _mock_search(_load_mock(), folder, query, limit)
                else:
                    messages = _imap_search(folder, query, limit)
                rows = [
                    {key: item.get(key, "") for key in ("id", "from", "subject", "date")}
                    for item in messages
                ]
                return json.dumps({"folder": folder, "messages": rows}, ensure_ascii=False)
            if action == "read":
                if not message_id.strip():
                    return "Error: message_id is required for action=read"
                if backend == "mock":
                    messages = _load_mock().get("folders", {}).get(folder, [])
                    found = next(
                        (item for item in messages if str(item.get("id")) == message_id.strip()),
                        None,
                    )
                else:
                    found = _imap_read(folder, message_id.strip())
                if found is None:
                    return f"Error: message {message_id!r} not found in {folder}"
                return json.dumps(found, ensure_ascii=False)
            if action == "send":
                if not to.strip() or not subject.strip():
                    return "Error: to and subject are required for action=send"
                if backend == "mock":
                    payload = _load_mock()
                    message_id = uuid.uuid4().hex[:10]
                    sent = {
                        "id": message_id,
                        "from": os.getenv("EMAIL_USER", "mock@local"),
                        "to": to.strip(),
                        "subject": subject.strip(),
                        "body": body,
                        "date": datetime.now(UTC).isoformat(),
                    }
                    payload.setdefault("folders", {}).setdefault("Sent", []).append(sent)
                    _save_mock(payload)
                    return json.dumps({"sent": True, "id": message_id, "backend": "mock"})
                response = _send_smtp(to.strip(), subject.strip(), body)
                return json.dumps({"sent": True, "response": response, "backend": "imap_smtp"})
            return f"Error: unknown action {action!r}"
        except Exception as exc:  # noqa: BLE001 - tool error is returned to the model
            return f"Error: {type(exc).__name__}: {exc}"


def build_email_tool() -> BaseTool:
    """Build the main-agent email tool with its safety metadata."""
    return EmailTool()
