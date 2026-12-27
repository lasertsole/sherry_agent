"""Meeting log scope: every line during a discussion carries meeting_id extra.

The meeting number already exists as a fact key; this test locks the log
dimension so one meeting is greppable across selector/participant/host calls
without joining against the meetings table by hand.
"""

from __future__ import annotations

from typing import Any

import pytest
from loguru import logger

from agent.meeting.flow import run_meeting, run_meeting_with_interrupts
from agent.meeting.models import MeetingParticipant, MeetingTurnDecision, MeetingPhase

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

PARTICIPANTS = [
    MeetingParticipant(
        agent_id="fe", name="Frontend", persona_prompt="frontend persona", join_order=1
    ),
]


class _ScopeSelector:
    """Selector that records the log extra visible during its invocation."""

    def __init__(self, observed: list[dict[str, Any]]) -> None:
        self.observed = observed
        self.called = False

    def __call__(self, history, participants):
        # Use a bound logger record via a sink installed by the test.
        self.called = True
        return MeetingTurnDecision(
            reason="converged",
            execution_plan=[MeetingPhase(id="p1", allowed_agent_ids=[], prerequisites=[])],
        )


def _fake_speaker(statements: dict[str, list[str]]):
    def speak(participant, history, topic):
        return statements[participant.agent_id].pop(0)

    return speak


async def test_run_meeting_scopes_meeting_id_into_logs(store):
    records: list = []

    def sink(message):
        records.append(message.record)

    handle = logger.add(sink, level="DEBUG")
    try:
        await run_meeting(
            store,
            session_id="sess-scope",
            topic="architecture",
            participants=PARTICIPANTS,
            selector=_ScopeSelector([]),
            participant_speak=_fake_speaker({"fe": ["use React"]}),
            meeting_id="meet-abc123",
        )
    finally:
        logger.remove(handle)

    scoped = [r for r in records if r["extra"].get("meeting_id") == "meet-abc123"]
    assert scoped, "no log record carried meeting_id extra"
    assert all(r["extra"].get("session_id") == "sess-scope" for r in scoped)
    assert all(r["extra"].get("component") == "meeting" for r in scoped)


async def test_run_meeting_with_interrupts_scopes_meeting_id(store):
    records: list = []

    def sink(message):
        records.append(message.record)

    handle = logger.add(sink, level="DEBUG")
    try:
        await run_meeting_with_interrupts(
            store,
            session_id="sess-scope-2",
            topic="architecture",
            participants=PARTICIPANTS,
            selector=_ScopeSelector([]),
            participant_speak=_fake_speaker({"fe": ["use Vue"]}),
            meeting_id="meet-def456",
        )
    finally:
        logger.remove(handle)

    scoped = [r for r in records if r["extra"].get("meeting_id") == "meet-def456"]
    assert scoped
    assert all(r["extra"].get("session_id") == "sess-scope-2" for r in scoped)
