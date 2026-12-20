"""Event matrix for UserInputQueueStatus SQL predicates."""

from __future__ import annotations

import time
from itertools import product
from pathlib import Path

import aiosqlite
import pytest

from server.queue.user_input_queue import UserInputQueue, UserInputQueueStatus

pytestmark = [pytest.mark.module, pytest.mark.fsm]

STATES = [status.value for status in UserInputQueueStatus]
EVENTS = (
    "claim",
    "terminal_delivered",
    "terminal_failed",
    "terminal_voided",
    "cancel",
    "requeue",
    "recover_expired",
)
ACTIVE = {"QUEUED", "CLAIMED"}


async def _seed(db_path: Path, status: str, *, expired: bool = False) -> str:
    store = UserInputQueue(db_path=db_path)
    row, _position = await store.enqueue("matrix-session", "payload", "user")
    expires_at = time.time() - 1 if expired else time.time() + 3600
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "UPDATE user_input_queue SET status = ?, expires_at = ? WHERE id = ?",
            (status, expires_at, row.id),
        )
        await db.commit()
    return row.id


async def _status(db_path: Path, row_id: str) -> str:
    async with aiosqlite.connect(db_path) as db:
        async with db.execute(
            "SELECT status FROM user_input_queue WHERE id = ?", (row_id,)
        ) as cursor:
            row = await cursor.fetchone()
    assert row is not None
    return str(row[0])


def _expected(status: str, event: str) -> str:
    if event == "claim":
        return "CLAIMED" if status == "QUEUED" else status
    if event.startswith("terminal_"):
        target = event.removeprefix("terminal_").upper()
        return target if status in ACTIVE else status
    if event == "cancel":
        return "VOIDED" if status == "QUEUED" else status
    if event == "requeue":
        return "QUEUED" if status == "CLAIMED" else status
    return "VOIDED" if status in ACTIVE else status


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "event"), product(STATES, EVENTS))
async def test_input_queue_event_matrix(status, event, tmp_path, matrix_recorder):
    db_path = tmp_path / f"queue-{status}-{event}.db"
    row_id = await _seed(db_path, status, expired=event == "recover_expired")
    store = UserInputQueue(db_path=db_path)
    if event == "claim":
        await store.claim_next("matrix-session")
    elif event.startswith("terminal_"):
        target = event.removeprefix("terminal_").upper()
        await store.mark_terminal(row_id, target)
    elif event == "cancel":
        await store.cancel_queued(row_id)
    elif event == "requeue":
        await store.requeue_claimed("matrix-session")
    else:
        await store.recover("matrix-session")
    observed = await _status(db_path, row_id)
    expected = _expected(status, event)
    assert observed == expected
    matrix_recorder.record_state("UserInputQueueStatus", status)
    matrix_recorder.record(
        "UserInputQueueStatus",
        status,
        observed,
        event=event,
        accepted=observed != status,
    )


def test_event_matrix_is_complete(matrix_recorder):
    matrix_recorder.assert_covered(
        "UserInputQueueStatus",
        expected_states=STATES,
        expected_events=[
            (status, event, _expected(status, event)) for status, event in product(STATES, EVENTS)
        ],
    )
