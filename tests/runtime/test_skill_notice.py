"""The one-shot skill-review notice queue (new/updated auto skills)."""

from __future__ import annotations

from typing import Any

import pytest

from runtime.session import skill_notice as notice

pytestmark = [pytest.mark.unit]


class _Register:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], Any] = {}

    def get_state(self, session_id: str, key: str, default: Any = None) -> Any:
        return self.data.get((session_id, str(key)), default)

    def set_state(self, session_id: str, key: str, value: Any) -> bool:
        self.data[(session_id, str(key))] = value
        return True

    def delete_state(self, session_id: str, key: str) -> bool:
        return self.data.pop((session_id, str(key)), None) is not None


@pytest.fixture()
def registers(monkeypatch):
    mem, db = _Register(), _Register()
    monkeypatch.setattr(notice, "state_register_mem", mem)
    monkeypatch.setattr(notice, "state_register_db", db)
    return mem, db


def test_queued_names_merge_dedupe_and_pop_once(registers):
    notice.queue_skill_notice("s1", ["alpha"])
    notice.queue_skill_notice("s1", ["beta", "alpha"])

    assert notice.pending_skill_notice("s1") == ["alpha", "beta"]
    assert notice.pop_skill_notice("s1") == ["alpha", "beta"]
    assert notice.pending_skill_notice("s1") == []
    assert notice.pop_skill_notice("s1") == []


def test_a_restart_reads_the_persistent_copy(registers):
    mem, db = registers
    db.set_state("s1", "skill_review_notice", {"names": ["gamma"], "at": 1.0})

    assert notice.pending_skill_notice("s1") == ["gamma"]
    assert notice.pop_skill_notice("s1") == ["gamma"]
    assert db.get_state("s1", "skill_review_notice", None) is None
    assert mem.get_state("s1", "skill_review_notice", None) is None


def test_an_empty_queue_is_a_no_op(registers):
    notice.queue_skill_notice("s1", ["  ", ""])
    assert notice.pending_skill_notice("s1") == []
    assert notice.pop_skill_notice("s1") == []


def test_the_reminder_builder_reads_and_consumes_the_queue(registers):
    from agent.middlewares.reminder_catalog.sources import _skill_notice_builder

    notice.queue_skill_notice("s1", ["demo"])
    text = _skill_notice_builder("s1", {})

    assert text is not None
    assert "`demo`" in text
    assert "skill_view" in text
    assert "skill_manage" in text
    assert _skill_notice_builder("s1", {}) is None


def test_the_source_is_inactive_once_the_notice_is_consumed(registers):
    from agent.middlewares.reminder_catalog.sources import (
        _skill_notice_active,
        _skill_notice_builder,
    )

    assert _skill_notice_active("s1", {}) is False
    notice.queue_skill_notice("s1", ["demo"])
    assert _skill_notice_active("s1", {}) is True

    _skill_notice_builder("s1", {})

    # One-shot: the pop leaves nothing pending, so the predicate is False for
    # every later turn (the source is not re-resolved).
    assert _skill_notice_active("s1", {}) is False
