"""Board state machine tests."""

from __future__ import annotations

import pytest

from agent.tools.board.workflow import (
    BoardColumn,
    BoardTransitionError,
    is_ready,
    validate_transition,
)

pytestmark = [pytest.mark.unit]


def test_kernel_transitions():
    assert validate_transition("queued", "running", kernel=True) is None
    assert validate_transition("running", "done", kernel=True) is None
    assert validate_transition("running", "blocked", kernel=True) is None
    assert validate_transition("blocked", "queued", kernel=True) is None


def test_user_cannot_start_running_or_finish_done():
    with pytest.raises(BoardTransitionError):
        validate_transition("queued", "running")
    with pytest.raises(BoardTransitionError):
        validate_transition("running", "done")
    validate_transition("blocked", "queued")
    validate_transition("queued", "cancelled")


def test_terminal_columns_reject_moves():
    for col in (BoardColumn.DONE, BoardColumn.CANCELLED):
        with pytest.raises(BoardTransitionError):
            validate_transition(col, BoardColumn.QUEUED, kernel=True)


def test_ready_requires_queued_untouched_dependencies_done():
    task = {"column": "queued", "claim_owner": None, "run_id": None, "depends_on": ["a", "b"]}
    assert is_ready(task, {"a": "done", "b": "done"})
    assert not is_ready(task, {"a": "done", "b": "running"})
    assert not is_ready({**task, "claim_owner": "x"}, {"a": "done", "b": "done"})
    assert not is_ready({**task, "column": "running"}, {"a": "done", "b": "done"})
