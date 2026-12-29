"""The meeting discussion loop: convergence, recovery and the round cap.

The selector and the participants are FAKES: the spike verifies the loop's
stage machine, the persistence calls and the round budget, not the model.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent.meeting.flow import run_meeting
from agent.meeting.models import MeetingParticipant, MeetingPhase, MeetingTurnDecision

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


PARTICIPANTS = [
    MeetingParticipant(
        agent_id="fe", name="Frontend", persona_prompt="frontend persona", join_order=1
    ),
    MeetingParticipant(
        agent_id="be", name="Backend", persona_prompt="backend persona", join_order=2
    ),
]


class _FakeSelector:
    """A selector that walks a scripted speaker list, then converges."""

    def __init__(self, order: list[str | None]) -> None:
        self.order = order
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, history: list[dict[str, Any]], participants: list[dict[str, Any]]
    ) -> MeetingTurnDecision:
        self.calls.append({"history_len": len(history), "participants": len(participants)})
        if not self.order:
            return MeetingTurnDecision(reason="converged")
        return MeetingTurnDecision(
            next_speaker_id=self.order.pop(0),
            reason=f"turn {len(self.calls)}",
            execution_plan=[
                MeetingPhase(
                    id="p1",
                    allowed_agent_ids=[s for s in self.order if s is not None],
                    prerequisites=[],
                )
            ],
        )


def _fake_selector(order: list[str | None]) -> _FakeSelector:
    return _FakeSelector(order)


def _fake_speaker(statements: dict[str, list[str]]):
    def speak(participant, history, topic):
        return statements[participant.agent_id].pop(0)

    return speak


async def test_converged_meeting_persists_full_flow(store):
    selector = _fake_selector(["fe", "be", None])
    speaker = _fake_speaker({"fe": ["use React"], "be": ["use FastAPI"]})

    result = await run_meeting(
        store,
        session_id="sess",
        topic="architecture",
        participants=PARTICIPANTS,
        selector=selector,
        participant_speak=speaker,
    )

    assert result["rounds"] == 2
    assert result["meeting"]["status"] == "ended"
    assert result["meeting"]["flow_stage"] == "end_confirmation"
    messages = await store.list_messages(result["meeting_id"])
    kinds = [(m["speaker_kind"], m["speaker_id"], m["message_role"]) for m in messages]
    assert kinds[0] == ("host", "main", "normal")
    assert ("agent", "fe", "normal") in kinds
    assert ("agent", "be", "normal") in kinds
    assert kinds[-1] == ("host", "main", "summary")
    # the selector saw the growing history and the execution plan was persisted
    assert [call["history_len"] for call in selector.calls] == [1, 2, 3]
    meeting = await store.get_meeting(result["meeting_id"])
    assert meeting["execution_plan"][0]["id"] == "p1"
    assert "React" in "".join(m["content"] for m in messages)


async def test_round_cap_forces_the_summary(store):
    selector = _fake_selector(["fe"] * 50)
    speaker = _fake_speaker({"fe": ["still working"] * 50})

    result = await run_meeting(
        store,
        session_id="sess",
        topic="endless",
        participants=PARTICIPANTS,
        selector=selector,
        participant_speak=speaker,
        max_rounds=3,
    )

    assert result["rounds"] == 3
    messages = await store.list_messages(result["meeting_id"])
    assert any("round budget of 3" in m["content"] for m in messages)
    assert result["meeting"]["status"] == "ended"


async def test_unknown_speaker_enters_recovery_then_recovers(store):
    selector = _fake_selector(["ghost", "fe", None])
    speaker = _fake_speaker({"fe": ["recovered statement"]})

    result = await run_meeting(
        store,
        session_id="sess",
        topic="t",
        participants=PARTICIPANTS,
        selector=selector,
        participant_speak=speaker,
    )

    assert result["rounds"] >= 2
    messages = await store.list_messages(result["meeting_id"])
    assert any("not seated" in m["content"] for m in messages)
    assert any("recovered statement" in m["content"] for m in messages)
    meeting = await store.get_meeting(result["meeting_id"])
    assert meeting["status"] == "ended"


async def test_selector_failure_degrades_to_convergence(store):
    def broken_selector(history, participants):
        raise RuntimeError("provider down")

    result = await run_meeting(
        store,
        session_id="sess",
        topic="t",
        participants=PARTICIPANTS,
        selector=broken_selector,
        participant_speak=_fake_speaker({"fe": ["x"]}),
    )

    assert result["meeting"]["status"] == "ended"


async def test_meeting_holds_meeting_lane(store):
    """LANE P1-2: meeting discussion holds a MEETING slot for its whole loop.

    Without the wrapper the discussion loop (N participants x up to 40 rounds,
    possibly concurrent meetings) is the one LLM entry point with no cap at all.
    """
    from runtime.lane import LaneType, get_lane_manager

    lane = get_lane_manager().get_lane(LaneType.MEETING)
    before = lane.active_count
    observed: list[int] = []
    base_selector = _fake_selector(["fe", None])

    def observing_selector(history, participants):
        observed.append(lane.active_count)
        return base_selector(history, participants)

    speaker = _fake_speaker({"fe": ["use React"]})
    await run_meeting(
        store,
        session_id="sess-lane",
        topic="architecture",
        participants=PARTICIPANTS,
        selector=observing_selector,
        participant_speak=speaker,
    )

    assert observed and all(n == before + 1 for n in observed)  # slot held during rounds
    assert lane.active_count == before  # released on exit


async def test_meeting_lane_decorator_caps_concurrency():
    """LANE P1-2: the shared decorator caps concurrent discussions at the lane limit.

    Uses a fake coroutine decorated with the same ``_meeting_lane`` so the test
    exercises the decorator/concurrency contract without invoking real models.
    """
    import asyncio

    from agent.meeting.flow import _meeting_lane
    from runtime.lane import LaneType, get_lane_manager

    lane = get_lane_manager().get_lane(LaneType.MEETING)
    assert lane.max_concurrent == 2
    before = lane.active_count
    entered = asyncio.Event()
    release = asyncio.Event()
    observed: list[int] = []
    cap = before + lane.max_concurrent

    @_meeting_lane
    async def _fake_discussion():
        observed.append(lane.active_count)
        if len(observed) >= lane.max_concurrent:
            entered.set()
        await release.wait()

    tasks = [asyncio.create_task(_fake_discussion()) for _ in range(lane.max_concurrent + 1)]
    await asyncio.wait_for(entered.wait(), timeout=2)
    assert lane.active_count == cap  # two in, one parked
    assert all(n <= cap for n in observed)

    release.set()
    await asyncio.gather(*tasks)
    assert lane.active_count == before  # all slots released
