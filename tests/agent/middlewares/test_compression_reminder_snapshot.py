"""Compression reminder snapshot: rebuild LIVE state, not stale copies.

A mid-turn compression replaces the cutoff window — and every reminder inside
it — with a summary pair. The old implementation copied the last reminder out
of the window, so a todo marked done DURING the window was re-injected as
pending. The new two-phase API rebuilds every active source from live state
(:func:`build_reminder_snapshot`) and records its hash AFTER the throttle reset
(:func:`commit_reminder_snapshot`).

Hermetic: the pure helpers are exercised directly, with no compression harness
or DB, by monkeypatching the source registry and throttle table.
"""

from __future__ import annotations

from tests.agent.middlewares._typing import as_any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import agent.middlewares.reminder_catalog.core as core_mod
import agent.middlewares.reminder_catalog.dynamic as dynamic_mod
from agent.middlewares.reminder_catalog import (
    ReminderChannel,
    ReminderSource,
    always_active,
    build_reminder_snapshot,
    commit_reminder_snapshot,
)
from agent.middlewares.summarization.compression import _insert_reminder_snapshot

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    real_sources = dict(core_mod._SOURCES)
    real_throttle = dict(core_mod._THROTTLE_STATE)
    monkeypatch.setattr(core_mod, "_SOURCES", {})
    monkeypatch.setattr(core_mod, "_THROTTLE_STATE", {})
    monkeypatch.setattr(dynamic_mod, "_THROTTLE_STATE", {})
    yield
    core_mod._SOURCES.clear()
    core_mod._SOURCES.update(real_sources)
    core_mod._THROTTLE_STATE.clear()
    core_mod._THROTTLE_STATE.update(real_throttle)


def _register(sid="s-snap", text="live text", *, transient=False, priority=50, active=None):
    core_mod._SOURCES[sid] = ReminderSource(
        source_id=sid,
        channel=ReminderChannel.CURRENT_TURN,
        builder=lambda _sid, _state: text,
        is_active=active or always_active,
        priority=priority,
        transient=transient,
    )


def test_rebuild_uses_live_builder_text():
    _register("todo_block", "1 pending, 1 done", priority=80)
    messages, hashes = build_reminder_snapshot("s1", {"messages": []})
    assert len(messages) == 1
    assert "1 pending, 1 done" in messages[0].content
    assert messages[0].metadata["origin"] == "todo_block"
    assert list(hashes) == ["todo_block"]


def test_completed_todo_source_is_not_rebuilt_when_inactive():
    # is_active=False models "all todos completed": the source has no builder value.
    _register("todo_block", "finished plan", priority=80, active=lambda _sid, _s: False)
    messages, hashes = build_reminder_snapshot("s1", {"messages": []})
    assert messages == []
    assert hashes == {}


def test_transient_sources_skipped():
    _register("todo_block", "plan", priority=80)
    _register("current_time", "2026-01-01", priority=10, transient=True)
    messages, hashes = build_reminder_snapshot("s1", {"messages": []})
    assert list(hashes) == ["todo_block"]
    assert all(m.metadata["origin"] != "current_time" for m in messages)


def test_rebuild_bypasses_cooldown_and_hash_gate():
    core_mod._SOURCES["todo_block"] = ReminderSource(
        source_id="todo_block",
        channel=ReminderChannel.CURRENT_TURN,
        builder=lambda _sid, _state: "same text",
        is_active=always_active,
        priority=80,
        cooldown_turns=5,
        only_if_changed=True,
    )
    # Pre-seed a throttle entry as if just shown at turn 1 with cooldown 5.
    core_mod._THROTTLE_STATE["s1"] = {
        "todo_block": {"turn": 1, "hash": dynamic_mod._content_hash("same text")}
    }
    messages, hashes = build_reminder_snapshot("s1", {"messages": []})
    # A normal resolve would skip (cooldown + identical hash); the rebuild does not.
    assert "todo_block" in hashes
    assert any("same text" in m.content for m in messages)


def test_rebuild_does_not_touch_throttle():
    _register("todo_block", "plan", priority=80)
    build_reminder_snapshot("s1", {"messages": []})
    # build must be side-effect free; commit happens later.
    assert core_mod._THROTTLE_STATE.get("s1", {}) == {}


def test_commit_records_turn_zero_hash():
    digest = dynamic_mod._content_hash("plan")
    commit_reminder_snapshot("s1", {"todo_block": digest})
    assert dynamic_mod._THROTTLE_STATE["s1"]["todo_block"] == {"turn": 0, "hash": digest}


def test_commit_fail_open():
    class _BadMap:
        def items(self):
            raise RuntimeError("bad map")

    commit_reminder_snapshot("s1", as_any(_BadMap()))  # must not raise


def test_rebuild_fail_open(monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("builder exploded")

    monkeypatch.setattr(dynamic_mod, "resolve_injections", _boom)
    assert build_reminder_snapshot("s1", {"messages": []}) == ([], {})


# ── insertion into the compressed transcript ───────────────────────────────


def test_insert_snapshot_between_summary_and_preserved(monkeypatch):
    _register("todo_block", "live plan", priority=80)
    summary_pair = [HumanMessage(content="q"), AIMessage(content="summary")]
    preserved = [ToolMessage(content="r", tool_call_id="1")]
    final = [*summary_pair, *preserved]

    result, hashes = _insert_reminder_snapshot(final, "s1")
    assert result[0] is summary_pair[0]
    assert result[1] is summary_pair[1]
    assert as_any(result[2]).metadata["origin"] == "todo_block"
    assert result[3] is preserved[0]
    assert "todo_block" in hashes


def test_insert_no_snapshot_when_window_empty(monkeypatch):
    _register("todo_block", "plan", priority=80)
    summary_pair = [HumanMessage(content="q"), AIMessage(content="a")]
    preserved = [ToolMessage(content="r", tool_call_id="1")]
    final = [*summary_pair, *preserved]
    monkeypatch.setattr(
        dynamic_mod,
        "resolve_injections",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("x")),
    )
    assert _insert_reminder_snapshot(final, "s1") == (final, {})


def test_insert_skips_when_no_summary_pair():
    _register("todo_block", "plan", priority=80)
    final = [HumanMessage(content="only one")]
    assert _insert_reminder_snapshot(final, "s1") == (final, {})
