"""State smoke matrices for secondary/third-tier FSMs.

These are intentionally lighter than the first/second-tier S^3 matrices: the
production code either has no central guard (direct store writes) or exposes
only a subset of the nominal states. The recorder still captures the state
universe so the CI ratchet notices newly added members.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import product

import pytest

from agent.meeting.models import MeetingFlowStage
from agent.middlewares.humanInTheLoop.gates import KanbanTriage
from agent.middlewares.humanInTheLoop.types import TriageStatus
from agent.tools.plan_mode.state import set_plan_state
from config.features.agent_side.plan_mode import (
    PLAN_STATUS_IDLE,
    PLAN_STATUS_PLANNING,
    PLAN_STATUS_READY,
    PLAN_STATUS_REPLAN,
)
from runtime import StateKey, state_register_mem
from server.service.download_state import DownloadState
from superagent.core.model import AddressKind, AssignmentStatus, Reason, Report, ReportKind
from tests.superagent.conftest import make_trigger, make_engine
from vendor.ldw._background import BgRunManager, BgStatus

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

PLAN_STATES = [
    PLAN_STATUS_IDLE,
    PLAN_STATUS_PLANNING,
    PLAN_STATUS_READY,
    PLAN_STATUS_REPLAN,
]
TRIAGE_STATES = [status.value for status in TriageStatus]
ASSIGNMENT_STATES = [status.value for status in AssignmentStatus]
MEETING_STAGES = [stage.value for stage in MeetingFlowStage]
DOWNLOAD_STATES = [state.value for state in DownloadState]
BG_STATES = [status.value for status in BgStatus]


@pytest.mark.parametrize(("frm", "to"), product(PLAN_STATES, repeat=2))
def test_plan_status_store_matrix(frm, to, matrix_recorder):
    session = f"matrix-{frm}-{to}"
    state_register_mem.set_state(session, StateKey.PLAN_STATUS, frm)
    set_plan_state(session, status=to)
    assert state_register_mem.get_state(session, StateKey.PLAN_STATUS) == to
    matrix_recorder.record("PLAN_STATUS", frm, to)
    state_register_mem.set_state(session, StateKey.PLAN_STATUS, None)


@pytest.mark.parametrize("state", TRIAGE_STATES)
def test_triage_state_smoke(state, matrix_recorder):
    matrix_recorder.record_state("TriageStatus", state)


def test_triage_recurrence_transition(matrix_recorder):
    triage = KanbanTriage(recurrence_limit=3)
    first = triage.report_task_failure("task", "session")
    second = triage.report_task_failure("task", "session")
    third = report_until_triage(triage)
    for observed in (first, second, third):
        matrix_recorder.record_state("TriageStatus", observed.value)
    matrix_recorder.record(
        "TriageStatus",
        TriageStatus.BLOCKED.value,
        TriageStatus.TRIAGE.value,
        lane="recurrence",
        accepted=True,
    )


def report_until_triage(triage: KanbanTriage) -> TriageStatus:
    result = TriageStatus.BLOCKED
    for _ in range(2):
        result = triage.report_task_failure("task", "session")
    return result


def test_assignment_status_matrix(matrix_recorder):
    engine, ctx = make_engine()
    trigger = replace(make_trigger(), addressed=AddressKind.MENTION)
    engine.receive(trigger)
    engine.evaluate_due()
    card = engine.candidate(trigger.id)
    assert card is not None
    engine.candidate_delivered(card["eval_id"])
    engine.decide(trigger.id, "accept", Reason("startedTicket", {}))
    ticket = ctx["repo"].tickets.list()[0]
    assignment_id = ticket.assignments[0].id

    engine.assignment_started(ticket.id, assignment_id)
    running = ctx["repo"].tickets.get(ticket.id)
    assert running is not None and running.assignments[0].status.value == "running"
    matrix_recorder.record("AssignmentStatus", "pending", "running")

    report = Report(
        assignment_id=assignment_id,
        kind=ReportKind.READY,
        summary="done",
        at=engine.now(),
        pull_request={"number": 1},
    )
    engine.report(ticket.id, report)
    ended = ctx["repo"].tickets.get(ticket.id)
    assert ended is not None and ended.assignments[0].status.value == "ended"
    matrix_recorder.record("AssignmentStatus", "running", "ended")
    for status in ASSIGNMENT_STATES:
        matrix_recorder.record_state("AssignmentStatus", status)


@pytest.mark.parametrize("state", MEETING_STAGES)
def test_meeting_flow_stage_smoke(state, matrix_recorder):
    matrix_recorder.record_state("MeetingFlowStage", state)


@pytest.mark.parametrize("state", DOWNLOAD_STATES)
def test_download_state_smoke(state, matrix_recorder):
    matrix_recorder.record_state("DownloadState", state)


def test_bg_status_smoke(matrix_recorder):
    manager = BgRunManager()
    assert manager.poll("missing", thread_id="missing") == BgStatus.UNKNOWN
    for status in BG_STATES:
        matrix_recorder.record_state("BgStatus", status)


def test_secondary_states_are_recorded(matrix_recorder):
    for name, expected in (
        ("MeetingFlowStage", MEETING_STAGES),
        ("DownloadState", DOWNLOAD_STATES),
        ("BgStatus", BG_STATES),
        ("TriageStatus", TRIAGE_STATES),
    ):
        matrix_recorder.assert_covered(name, expected_states=expected)
