"""Microcompact session-idle time trigger — ZCode parity (Layer: time expiry).

ZCode fires microcompact on TWO mutually-exclusive triggers: session idle past
``idleThresholdMinutes`` (default 60) and token pressure. The idle check uses a
SINGLE per-session timestamp (last assistant completion) — not per-tool-result
ages, not a timer. Both triggers feed the same clearing function.

Locked invariants:
- idle past the threshold fires "time_based" (priority over token pressure);
- no completion / threshold=0 / not-yet-idle never fires the time branch;
- both triggers share the idempotent ``maybe_local_microcompact`` clearing;
- the completion timestamp is PER-SESSION (state_register), never on the
  process-shared middleware instance — no cross-session contamination;
- calling the pure resolver 100x accumulates no module state.
"""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest
from langchain_core.messages import ToolMessage

import agent.middlewares.summarization.microcompact as mod
from agent.middlewares.summarization.microcompact import (
    CLEARED_MARKER,
    maybe_local_microcompact,
    resolve_microcompact_trigger,
    resolve_time_based_trigger,
)
from agent.middlewares.summarization.core import Summarization
from runtime import StateKey, state_register_mem
from tests.agent.middlewares.test_microcompact import _TOOLS, _conversation

pytestmark = [pytest.mark.unit]


class TestTimeBasedTrigger:
    """The pure resolver is the whole trigger decision — keep it dead-code-free."""

    def test_idle_over_threshold_triggers(self):
        last = time.time() - 3700  # 61 minutes ago
        assert resolve_time_based_trigger(last_assistant_completed_at=last) is True

    def test_idle_under_threshold_no_trigger(self):
        last = time.time() - 1800  # 30 minutes ago
        assert resolve_time_based_trigger(last_assistant_completed_at=last) is False

    def test_no_completion_no_trigger(self):
        assert resolve_time_based_trigger(last_assistant_completed_at=None) is False

    def test_disabled_when_threshold_zero(self):
        with patch.object(mod, "_IDLE_THRESHOLD_SECONDS", 0):
            assert resolve_time_based_trigger(last_assistant_completed_at=0.0) is False

    def test_explicit_now_is_used(self):
        # Injectable clock keeps the decision deterministic (no wall-clock wait).
        assert (
            resolve_time_based_trigger(last_assistant_completed_at=1000.0, now=1000.0 + 3700)
            is True
        )
        assert (
            resolve_time_based_trigger(last_assistant_completed_at=1000.0, now=1000.0 + 100)
            is False
        )

    def test_time_based_priority_over_token_pressure(self):
        last = time.time() - 3700
        messages = _conversation(count=100)  # token pressure ALSO high
        trigger = resolve_microcompact_trigger(
            messages, auto_compact_threshold=1_000, last_assistant_completed_at=last
        )
        assert trigger == "time_based"

    def test_token_pressure_when_not_idle(self):
        last = time.time() - 60
        messages = _conversation(count=100)
        trigger = resolve_microcompact_trigger(
            messages, auto_compact_threshold=1_000, last_assistant_completed_at=last
        )
        assert trigger == "token_pressure"

    def test_none_when_neither_idle_nor_pressure(self):
        last = time.time() - 60
        messages = _conversation(count=1, chars=10)
        assert (
            resolve_microcompact_trigger(
                messages, auto_compact_threshold=10**9, last_assistant_completed_at=last
            )
            is None
        )


class TestIdleClearUsesSharedFunction:
    """The idle trigger must clear through the SAME idempotent function."""

    def test_idle_trigger_clears_old_tool_results(self):
        messages = _conversation(count=6)
        last = time.time() - 3700
        updated, saved = maybe_local_microcompact(
            messages,
            tools_by_name=_TOOLS,
            auto_compact_threshold=10**9,  # no token pressure at all
            last_assistant_completed_at=last,
        )
        assert saved > 0
        assert any(m.content == CLEARED_MARKER for m in updated if isinstance(m, ToolMessage))

    def test_clearing_is_idempotent_across_both_triggers(self):
        last = time.time() - 7200
        msgs = _conversation(count=6)
        # First via idle time.
        once, saved1 = maybe_local_microcompact(
            msgs,
            tools_by_name=_TOOLS,
            auto_compact_threshold=10**9,
            last_assistant_completed_at=last,
        )
        assert saved1 > 0
        # Second via token pressure on the already-cleared result — no stacking.
        twice, saved2 = maybe_local_microcompact(
            once,
            tools_by_name=_TOOLS,
            auto_compact_threshold=1,
            last_assistant_completed_at=None,
        )
        assert saved2 == 0
        assert twice == once


class TestPerSessionTimestamp:
    """The middleware is process-shared; the timestamp must NOT live on ``self``."""

    def test_completion_stamp_is_per_session(self):
        sid = "idle-trigger-" + str(time.time_ns())
        other = sid + "-other"
        mw = Summarization(model=None)
        try:
            mw._note_assistant_completed(sid)

            stamped = state_register_mem.get_state(
                sid, StateKey.SUMMARIZATION_LAST_ASSISTANT_COMPLETED_AT
            )

            assert isinstance(stamped, float)
            assert stamped <= time.time()
            # The SAME middleware instance must not leak the stamp to another session.
            assert (
                state_register_mem.get_state(
                    other, StateKey.SUMMARIZATION_LAST_ASSISTANT_COMPLETED_AT, None
                )
                is None
            )
        finally:
            state_register_mem.clear_session(sid)
            state_register_mem.clear_session(other)

    def test_no_global_state_accumulation(self):
        before = set(vars(mod))
        for _ in range(100):
            resolve_time_based_trigger(last_assistant_completed_at=time.time() - 7200)
        after = set(vars(mod))
        assert after == before, f"module accumulated state: {after - before}"
