"""CAS matrix for TaskFlowStatus at the store layer."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.taskflow.config import TaskFlowStatus
from agent.tools.taskflow.registry import store_sqlite

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = [status.value for status in TaskFlowStatus]


async def _seed(flow_id: str, status: str) -> dict:
    return await store_sqlite.create_flow(flow_id, {}, session_id="matrix-session", status=status)


@pytest.mark.asyncio
@pytest.mark.parametrize(("frm", "to"), product(STATES, repeat=2))
async def test_cas_transition_matrix(frm, to, isolated_db, matrix_recorder):
    flow_id = f"flow-{frm}-{to}"
    flow = await _seed(flow_id, frm)
    moved = await store_sqlite.update_flow(
        flow_id,
        flow["expected_revision"],
        session_id="matrix-session",
        status=to,
    )
    assert moved["status"] == to
    matrix_recorder.record("TaskFlowStatus", frm, to, event="cas_update")


@pytest.mark.asyncio
@pytest.mark.parametrize(("s0", "s1", "s2"), product(STATES, repeat=3))
async def test_cas_pair_matrix(s0, s1, s2, isolated_db, matrix_recorder):
    flow_id = f"flow-{s0}-{s1}-{s2}"
    flow = await _seed(flow_id, s0)
    mid = await store_sqlite.update_flow(
        flow_id,
        flow["expected_revision"],
        session_id="matrix-session",
        status=s1,
    )
    moved = await store_sqlite.update_flow(
        flow_id,
        mid["expected_revision"],
        session_id="matrix-session",
        status=s2,
    )
    assert moved["status"] == s2
    matrix_recorder.record("TaskFlowStatus", s1, s2, previous=s0, event="cas_update")


def test_matrix_is_complete(matrix_recorder):
    matrix_recorder.assert_covered(
        "TaskFlowStatus",
        expected_states=STATES,
        expected_transitions=list(product(STATES, repeat=2)),
        expected_pairs=list(product(STATES, repeat=3)),
        expected_events=[(frm, "cas_update", to) for frm, to in product(STATES, repeat=2)],
    )
