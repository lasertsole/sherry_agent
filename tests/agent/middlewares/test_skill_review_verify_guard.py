"""skill_review must not fire for a plan whose acceptance was skipped.

A cancelled SYSTEM verify todo means the whole plan was abandoned without
passing acceptance. A completed verify is the caller's own verdict; the
detector no longer consults any reviewer outcome. Extracting/upgrading a
skill from an abandoned plan would teach from failure.
"""

from __future__ import annotations


import pytest

from agent.middlewares.summarization import background_reviews as br
from agent.tools.todolist.registry import store_sqlite as todo_store

pytestmark = [pytest.mark.unit]

_SID = "sess-skill-review-guard"


class _FakeState:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], object] = {}

    def get_state(self, session_id: str, key: str, default: object = None) -> object:
        return self.values.get((session_id, key), default)

    def set_state(self, session_id: str, key: str, value: object) -> bool:
        self.values[(session_id, key)] = value
        return True


@pytest.fixture()
def state(monkeypatch: pytest.MonkeyPatch) -> _FakeState:
    fake = _FakeState()
    monkeypatch.setattr(br, "state_register_db", fake)
    return fake


def _seed(monkeypatch: pytest.MonkeyPatch, todos: list[dict]) -> None:
    monkeypatch.setattr(todo_store, "get_todos_sync", lambda _sid: list(todos))


def _verify(status: str) -> dict:
    return {
        "content": "[VERIFY] run acceptance",
        "status": status,
        "metadata": {"kind": "verify", "auto_inserted": True},
    }


def _work(status: str) -> dict:
    return {"content": "work", "status": status, "metadata": {}}


def test_a_completed_verify_allows_skill_review(monkeypatch, state):
    _seed(monkeypatch, [_work("completed"), _work("completed"), _verify("completed")])

    assert br._detect_todo_all_complete(_SID) is True


def test_a_cancelled_verify_blocks_skill_review(monkeypatch, state):
    _seed(monkeypatch, [_work("completed"), _work("completed"), _verify("cancelled")])

    assert br._detect_todo_all_complete(_SID) is False
    assert state.get_state(_SID, br._SKILL_REVIEW_FIRED_KEY, False) is False


def test_a_plan_without_a_verify_keeps_the_old_behavior(monkeypatch, state):
    _seed(monkeypatch, [_work("completed"), _work("completed")])

    assert br._detect_todo_all_complete(_SID) is True


def test_an_open_work_todo_still_blocks(monkeypatch, state):
    _seed(monkeypatch, [_work("pending"), _verify("completed")])

    assert br._detect_todo_all_complete(_SID) is False


def test_a_completed_verify_no_longer_depends_on_any_reviewer_outcome(monkeypatch, state):
    """A completed verify is the caller's verdict: no reviewer run is consulted."""
    from agent.middlewares.summarization import skill_review_runner as srr

    assert not hasattr(srr, "_verify_reviewer_outcome")
    # A legacy row may still carry a subagent_id; it is irrelevant now.
    linked = {**_verify("completed"), "subagent_id": "legacy-reviewer"}
    _seed(monkeypatch, [_work("completed"), linked])

    assert br._detect_todo_all_complete(_SID) is True


def test_an_old_cancelled_verify_does_not_poison_a_later_plan(monkeypatch, state):
    _seed(
        monkeypatch,
        [
            _work("completed"),
            _verify("cancelled"),  # an earlier abandoned plan
            _work("completed"),
            _verify("completed"),  # the current plan passed
        ],
    )

    assert br._detect_todo_all_complete(_SID) is True
