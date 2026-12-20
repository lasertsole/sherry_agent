"""SQL-predicate matrix for PendingInjectionStatus."""

from __future__ import annotations

from itertools import product

import pytest

from agent.tools.subagent.registry.pending_injections import (
    PendingInjection,
    PendingInjectionStatus,
    PendingInjectionStore,
)

pytestmark = [pytest.mark.unit, pytest.mark.fsm]

STATES = [status.value for status in PendingInjectionStatus]


def _injection(run_id: str, status: str) -> PendingInjection:
    return PendingInjection(
        run_id=run_id,
        requester_session_key="parent",
        content="done",
        status=PendingInjectionStatus(status),
    )


async def _drive(store: PendingInjectionStore, run_id: str, target: str) -> tuple[str, bool]:
    if target == PendingInjectionStatus.CONSUMED.value:
        accepted = await store.mark_consumed(run_id)
    else:
        existing = await store.get(run_id)
        await store.enqueue(_injection(run_id, PendingInjectionStatus.PENDING.value))
        accepted = existing is not None and existing.status.value == target
    row = await store.get(run_id)
    assert row is not None
    return row.status.value, accepted


@pytest.mark.asyncio
@pytest.mark.parametrize(("frm", "to"), product(STATES, repeat=2))
async def test_transition_matrix(frm, to, tmp_path, matrix_recorder):
    store = PendingInjectionStore(db_path=tmp_path / f"pair-{frm}-{to}.db")
    run_id = f"run-{frm}-{to}"
    await store.enqueue(_injection(run_id, frm))
    observed, accepted = await _drive(store, run_id, to)
    matrix_recorder.record("PendingInjectionStatus", frm, to, accepted=accepted)


@pytest.mark.asyncio
@pytest.mark.parametrize(("s0", "s1", "s2"), product(STATES, repeat=3))
async def test_pair_matrix(s0, s1, s2, tmp_path, matrix_recorder):
    store = PendingInjectionStore(db_path=tmp_path / f"triple-{s0}-{s1}-{s2}.db")
    run_id = f"run-{s0}-{s1}-{s2}"
    await store.enqueue(_injection(run_id, s1))
    observed, accepted = await _drive(store, run_id, s2)
    matrix_recorder.record("PendingInjectionStatus", s1, s2, previous=s0, accepted=accepted)


def test_matrix_is_complete(matrix_recorder):
    matrix_recorder.assert_covered(
        "PendingInjectionStatus",
        expected_states=STATES,
        expected_transitions=list(product(STATES, repeat=2)),
        expected_pairs=list(product(STATES, repeat=3)),
    )
