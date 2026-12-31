"""Regression: a cancelled turn must be visible — and must invalidate the run.

Measured on the DeepSWE L1 rerun of 2026-11-27: pest's turn was cancelled at
981.8 s. The driver's ``stopped`` frame (content ``Request cancelled``, no
``done``) was consumed as ordinary text, so the run looked like a completed turn
that simply produced nothing and was graded as a normal failure
(``failure_kind=""``). ``error`` frames were dropped the same way.
"""

from __future__ import annotations

from typing import Any

import pytest

from evals.coding_capability import suite as harness
from evals.deepswe import suite as deepswe

pytestmark = [pytest.mark.regression, pytest.mark.timeout(30)]


async def _drive_with_frames(monkeypatch: pytest.MonkeyPatch, frames: list[dict[str, Any]]):
    import agent.state_port
    import server.service.stream.messages as messages

    async def fake_generate(
        session_id: str,
        message: Any,
        is_stream: bool = True,  # noqa: ARG001
    ):
        for frame in frames:
            yield frame

    async def no_interrupt(session_id: str) -> None:  # noqa: ARG001
        return None

    monkeypatch.setattr(messages, "async_generate", fake_generate)
    monkeypatch.setattr(agent.state_port, "read_interrupt", no_interrupt)
    return await harness._drive("eval-session", "do the task")


@pytest.mark.asyncio
async def test_a_stopped_frame_marks_the_drive_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = await _drive_with_frames(
        monkeypatch,
        [
            {"event": "tool_start", "content": "terminal"},
            {"event": "text", "content": "Request cancelled"},
            {"event": "stopped", "content": "Request cancelled"},
        ],
    )

    assert drive["cancelled"] is True
    assert drive["tool_calls"] == 1
    assert harness._failure_kind(False, drive) == "cancelled"


@pytest.mark.asyncio
async def test_an_error_frame_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    drive = await _drive_with_frames(
        monkeypatch,
        [{"event": "error", "content": "APIStatusError: Error code: 402 - no balance"}],
    )

    assert drive["error"].startswith("APIStatusError")
    assert harness._failure_kind(False, drive) == "provider"


def test_invalid_kinds_cover_provider_cancel_and_harness() -> None:
    assert deepswe._INVALID_FAILURE_KINDS == {"provider", "cancelled", "harness"}


def test_timeout_and_a_plain_miss_stay_real_outcomes() -> None:
    timed_out: dict[str, Any] = {"timeout": True, "cancelled": False, "error": ""}
    completed: dict[str, Any] = {"timeout": False, "cancelled": False, "error": ""}

    assert harness._failure_kind(False, timed_out) == "timeout"
    assert harness._failure_kind(False, completed) == ""
    assert "timeout" not in deepswe._INVALID_FAILURE_KINDS


@pytest.mark.asyncio
async def test_drive_uses_custom_resume_message_on_hitl(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.state_port
    import server.service.stream.messages as messages

    async def fake_generate(session_id: str, message: Any, is_stream: bool = True):
        yield {"event": "text", "content": "working"}

    calls = {"interrupt": 0}

    async def pending_once(session_id: str) -> object:
        calls["interrupt"] += 1
        return object() if calls["interrupt"] == 1 else None

    captured: list[str] = []

    async def fake_resume(session_id: str, decision: str, message: str):
        captured.append(message)
        assert decision == "reject"
        yield {"event": "text", "content": "resumed"}

    monkeypatch.setattr(messages, "async_generate", fake_generate)
    monkeypatch.setattr(messages, "resume_agent", fake_resume)
    monkeypatch.setattr(agent.state_port, "read_interrupt", pending_once)
    drive = await harness._drive(
        "eval-session", "read the report", resume_message="neutral resume note"
    )
    assert captured == ["neutral resume note"]
    assert drive["resumes"] == 1
    assert drive["interrupted"] == 1
    assert drive["text"].endswith("resumed")
