"""Unit tests for agent/middlewares/tool_guardrails/core.py (Task 1: ping-pong + arg-churn).

Load iron rule: the module is loaded via ``importlib.util.spec_from_file_location``
by absolute path — NEVER ``from agent.middlewares import ...`` (tests/agent/tools/subagent/
conftest.py installs permanent sys.modules stubs that would shadow the real module).
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any, as_runtime


import importlib.util
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
MODULE_PATH = REPO_ROOT / "agent" / "middlewares" / "tool_guardrails" / "core.py"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_spec = importlib.util.spec_from_file_location("tool_guardrails_under_test", MODULE_PATH)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
sys.modules["tool_guardrails_under_test"] = mod
_spec.loader.exec_module(mod)

ALLOW = mod.GuardrailAction.ALLOW
WARN = mod.GuardrailAction.WARN
BLOCK = mod.GuardrailAction.BLOCK
HALT = mod.GuardrailAction.HALT


# --------------------------------------------------------------------------- helpers
def make_mw(**cfg):
    return mod.ToolGuardrails(mod.ToolCallGuardrailConfig(**cfg))


def _is_stagnant(gs, name, result_hash, is_idempotent):
    """Mirror _wrap_tool_call_impl: scan pre-append for same tool + result."""
    if not is_idempotent or result_hash is None:
        return False
    return any(rec.name == name and rec.result_hash == result_hash for rec in reversed(gs.records))


def call(
    mw,
    gs,
    name,
    args_hash,
    result_hash,
    is_error=False,
    is_idempotent=True,
    tool=None,
    output_hash=None,
):
    """Mimic production order: record appended BEFORE _evaluate (impl L263-272)."""
    is_stagnant = _is_stagnant(gs, name, result_hash, is_idempotent)
    gs.records.append(
        mod._ToolCallRecord(
            name=name,
            args_hash=args_hash,
            is_error=is_error,
            result_hash=result_hash,
            is_stagnant=is_stagnant,
        )
    )
    return mw._evaluate(
        gs,
        name,
        args_hash,
        result_hash,
        is_error,
        is_idempotent,
        is_stagnant,
        tool=tool,
        output_hash=output_hash,
    )


IDEMPOTENT_TOOL = SimpleNamespace(metadata={"idempotent": True})
NON_IDEMPOTENT_TOOL = SimpleNamespace(metadata={"idempotent": False})
ACTION_SCOPED_TOOL = SimpleNamespace(
    metadata={"idempotent": False, "idempotent_actions": ("read", "list")}
)


def wrap_call(mw, sess, name, args, content, call_id, status="success", tool=IDEMPOTENT_TOOL):
    request = ToolCallRequest(
        tool_call={"name": name, "args": args, "id": call_id},
        tool=as_any(tool),
        state={"session_id": sess},
        runtime=as_any(as_runtime(as_runtime))(None),
    )
    result = ToolMessage(content=content, tool_call_id=call_id, name=name, status=status)
    return mw._wrap_tool_call_impl(request, result)


def test_action_scoped_idempotency_reads_the_call_action():
    mw = make_mw()

    assert mw._is_idempotent("T", ACTION_SCOPED_TOOL, {"action": "read"}) is True
    assert mw._is_idempotent("T", ACTION_SCOPED_TOOL, {"action": "list"}) is True
    assert mw._is_idempotent("T", ACTION_SCOPED_TOOL, {"action": "write"}) is False
    assert mw._is_idempotent("T", ACTION_SCOPED_TOOL, {}) is False
    # The allowlist wins over a scalar flag, so a grouped tool cannot be marked
    # repeat-safe for its mutating actions by accident.
    both = SimpleNamespace(metadata={"idempotent": True, "idempotent_actions": ("read",)})
    assert mw._is_idempotent("T", both, {"action": "write"}) is False


def test_action_scoped_tool_gets_no_progress_only_for_allowed_action():
    mw = make_mw(no_progress_warn_after=2, no_progress_block_after=5)
    sess = "sess-action-scoped-read"
    first = wrap_call(mw, sess, "T", {"action": "read"}, "same", "r1", tool=ACTION_SCOPED_TOOL)
    second = wrap_call(mw, sess, "T", {"action": "read"}, "same", "r2", tool=ACTION_SCOPED_TOOL)
    assert first.content == "same"
    assert "idempotent no-progress" in second.content

    write_sess = "sess-action-scoped-write"
    for index in range(2):
        wrapped = wrap_call(
            mw, write_sess, "T", {"action": "write"}, "same", f"w{index}", tool=ACTION_SCOPED_TOOL
        )
        assert wrapped.content == "same"


# ------------------------------------------------------------- sanity (load contract)
import pytest

pytestmark = [pytest.mark.unit]


def test_module_sanity_real_class_instantiable():
    mw = mod.ToolGuardrails()
    assert mw is not None
    assert callable(mw._evaluate)
    cfg = mod.ToolCallGuardrailConfig()
    assert cfg.warnings_enabled is True
    assert cfg.hard_stop_enabled is False


# ---------------------------------------------------------------- regression group
def test_regression_exact_failure_warn_then_block():
    mw = make_mw()
    gs = mod._TurnGuardrailState()
    actions = [call(mw, gs, "T", "args1", None, is_error=True) for _ in range(5)]
    assert actions[0] == ALLOW
    assert actions[1] == WARN  # exact_failure_warn_after=2
    assert actions[4] == BLOCK  # exact_failure_block_after=5
    assert "T" in gs.blocked_tools
    assert gs.last_pathology is None  # legacy pathologies never set last_pathology


def test_regression_exact_failure_warn_message():
    mw = make_mw()
    sess = "sess-reg-exact"
    out1 = wrap_call(mw, sess, "T", {"a": 1}, "boom", "c1", status="error")
    assert out1.content == "boom"  # call 1: allow → passthrough
    out2 = wrap_call(mw, sess, "T", {"a": 1}, "boom", "c2", status="error")
    assert "exact failure repetition" in out2.content
    assert "⚠" in out2.content


def test_regression_same_tool_failure_warn_then_halt():
    mw = make_mw(hard_stop_enabled=True)
    gs = mod._TurnGuardrailState()
    actions = [call(mw, gs, "T", f"args{i}", None, is_error=True) for i in range(8)]
    assert actions[1] == ALLOW
    assert actions[2] == WARN  # 3rd call: same_tool_failure_warn_after=3
    assert actions[7] == HALT  # 8th call: same_tool_failure_halt_after=8 (hard_stop)
    assert gs.halt_decision == HALT
    assert max(gs.exact_failure_counts.values()) == 1  # args differ → exact never accumulates


def test_regression_no_progress_warn_then_block():
    mw = make_mw()
    gs = mod._TurnGuardrailState()
    actions = [call(mw, gs, "T", "args1", "h1") for _ in range(5)]
    assert actions[0] == ALLOW
    assert actions[1] == WARN  # no_progress_warn_after=2
    assert actions[4] == BLOCK  # no_progress_block_after=5
    assert "T" in gs.blocked_tools
    # at WARN@2 pair count is 1 (<4); at BLOCK@5 the gate skips new steps entirely
    assert gs.last_pathology is None


# ------------------------------------------------------------------- new: ping-pong
def test_ping_pong_symmetric_warn_and_block():
    mw = make_mw(no_progress_warn_after=100, no_progress_block_after=200)
    gs = mod._TurnGuardrailState()
    # Alternating A,B with the SAME per-tool result → each call beyond the first
    # is stagnant (no progress), which is what ping-pong now requires.
    seq = [("A", "ha"), ("B", "hb")] * 4 + [("A", "ha")]  # 9 calls: A,B,A,B,A,B,A,B,A
    actions = []
    for i, (name, h) in enumerate(seq, start=1):
        act = call(mw, gs, name, f"args-{name}", h)
        actions.append(act)
        if i == 7:  # pair count 4 == ping_pong_warn_after
            assert act == WARN
            assert gs.last_pathology == ("ping_pong", 4, 6)
        if i == 8:  # pair count 5
            assert act == WARN
            assert gs.last_pathology == ("ping_pong", 5, 6)
    assert all(a == ALLOW for a in actions[:6])  # pair counts 1..3 < warn
    assert actions[8] == BLOCK  # pair count 6 == ping_pong_block_after
    assert "A" in gs.blocked_tools
    assert gs.last_pathology == ("ping_pong", 6, 6)
    assert gs.ping_pong_counts["A,B"] == 6


def test_ping_pong_asymmetric_reset():
    mw = make_mw(no_progress_warn_after=100, no_progress_block_after=200)
    gs = mod._TurnGuardrailState()
    for i, (name, h) in enumerate([("A", "ha"), ("B", "hb")] * 3, start=1):
        assert call(mw, gs, name, f"args-{name}", h) == ALLOW
    assert gs.ping_pong_counts["A,B"] == 3
    assert gs.last_pathology is None
    # asymmetric: B succeeds as non-idempotent (result_hash None) → the compared
    # pair (B,B) resets immediately; stale "A,B" resets on the next call (prev=B has no hash)
    assert call(mw, gs, "B", "args-B", None, is_idempotent=False) == ALLOW
    assert gs.ping_pong_counts["B,B"] == 0
    assert call(mw, gs, "A", "args-A", "ha") == ALLOW  # zeroes stale "A,B"
    assert gs.ping_pong_counts["A,B"] == 0
    # accumulation restarts from 0: 3 fresh qualifying pairs → still below warn(4)
    for name, h in [("B", "hb"), ("A", "ha"), ("B", "hb")]:
        assert call(mw, gs, name, f"args-{name}", h) == ALLOW
    assert gs.ping_pong_counts["A,B"] == 3
    assert gs.last_pathology is None


def test_changed_idempotent_result_is_progress_not_stagnation():
    """Given a repeated tool whose result CHANGED, When evaluated, Then it no
    longer counts as a ping-pong pair nor as an argument-churn variant call."""
    mw = make_mw(no_progress_warn_after=100, no_progress_block_after=200)
    gs = mod._TurnGuardrailState()
    assert call(mw, gs, "A", "args-A", "ha") == ALLOW
    assert call(mw, gs, "B", "args-B", "hb") == ALLOW
    assert call(mw, gs, "A", "args-A", "ha") == ALLOW  # stagnant, but pair not complete
    assert gs.arg_churn_variants == {("A", "args-A"): 1}
    # B now returns a changed result → progress: no pair increment, no variant count
    assert call(mw, gs, "B", "args-B", "hb2") == ALLOW
    assert gs.ping_pong_counts["A,B"] == 0
    assert gs.arg_churn_variants == {("A", "args-A"): 1}


# ------------------------------------------------------------------ new: arg-churn
def test_arg_churn_warn_at_three_variants():
    mw = make_mw()
    gs = mod._TurnGuardrailState()
    actions = []
    for v in range(1, 4):
        actions.append(call(mw, gs, "T", f"err-args-{v}", None, is_error=True))
        for _ in range(4):  # first call is not stagnant; the next 3 count
            actions.append(call(mw, gs, "T", f"v-args-{v}", f"h{v}"))
    assert max(gs.ping_pong_counts.values()) <= 2  # errors keep ping-pong suppressed
    assert actions[7] == WARN  # after 2 variants: only legacy no-progress WARN
    assert actions[-1] == WARN  # distinct qualified variants hit 3 → churn WARN
    assert gs.last_pathology == ("argument_churn", 3, 5)
    assert len(gs.arg_churn_variants) == 3
    assert all(c == 3 for c in gs.arg_churn_variants.values())


def test_arg_churn_block_at_five_variants():
    mw = make_mw()
    gs = mod._TurnGuardrailState()
    actions = []
    for v in range(1, 6):
        actions.append(call(mw, gs, "T", f"err-args-{v}", None, is_error=True))
        for _ in range(4):
            actions.append(call(mw, gs, "T", f"v-args-{v}", f"h{v}"))
    assert actions[-1] == BLOCK  # distinct qualified variants hit 5 → churn BLOCK
    assert "T" in gs.blocked_tools
    assert gs.last_pathology == ("argument_churn", 5, 5)


def test_arg_churn_reset_on_progress():
    mw = make_mw()
    gs = mod._TurnGuardrailState()
    call(mw, gs, "T", "v-args-1", "h1")  # first sight → not stagnant, no count
    call(mw, gs, "T", "v-args-1", "h1")  # stagnant → variant count 1
    assert gs.arg_churn_variants == {("T", "v-args-1"): 1}
    # non-idempotent success = real progress → churn state fully cleared
    assert call(mw, gs, "T", "v-args-2", None, is_idempotent=False) == ALLOW
    assert gs.arg_churn_variants == {}


# ----------------------------------------------------- new: wrap-level message routing
def test_wrap_message_routing_ping_pong_warn():
    mw = make_mw()
    sess = "sess-pp-warn"
    msgs = []
    for i in range(1, 8):  # 7 calls: pair count reaches ping_pong_warn_after
        name = "A" if i % 2 == 1 else "B"
        msgs.append(wrap_call(mw, sess, name, {"k": name}, "same-output", f"c{i}"))
    assert msgs[0].content == "same-output"  # allow → passthrough
    assert "idempotent no-progress" in msgs[2].content  # call 3: legacy WARN (np=2)
    assert "ping-pong loop" not in msgs[2].content
    assert "idempotent no-progress" in msgs[3].content  # call 4: np=2 for B
    assert "ping-pong loop" in msgs[6].content  # call 7: pair=4 → ping-pong message
    assert "⚠" in msgs[6].content
    gs = mw._get_state(sess)
    assert gs.last_pathology == ("ping_pong", 4, 6)


def test_wrap_message_routing_arg_churn_block():
    mw = make_mw()
    sess = "sess-ac-block"
    outs = []
    for v in range(1, 6):
        outs.append(wrap_call(mw, sess, "T", {"e": v}, f"err{v}", f"e{v}", status="error"))
        for j in range(4):  # first call not stagnant; the next 3 qualify the variant
            outs.append(wrap_call(mw, sess, "T", {"v": v}, f"res{v}", f"s{v}-{j}"))
    assert "argument churn" in outs[14].content  # end of variant 3: churn WARN
    assert "⚠" in outs[14].content
    assert outs[-1].status == "error"  # end of variant 5: churn BLOCK
    assert outs[-1].content == mod.NO_PROGRESS_BLOCK_MESSAGE
    gs = mw._get_state(sess)
    assert gs.last_pathology == ("argument_churn", 5, 5)
    assert "T" in gs.blocked_tools


def test_records_are_bounded_by_max_records():
    """Given a long turn, When records exceed the cap, Then only the most
    recent _MAX_RECORDS records are retained."""
    mw = make_mw()
    sess = "sess-bounded"
    total = mod._MAX_RECORDS + 25
    for i in range(total):
        wrap_call(mw, sess, "T", {"i": i}, f"content-{i}", f"c{i}", tool=NON_IDEMPOTENT_TOOL)
    gs = mw._get_state(sess)
    assert len(gs.records) == mod._MAX_RECORDS
    assert gs.records[-1].args_hash == mod.args_hash({"i": total - 1})


def test_missing_tool_call_id_does_not_crash():
    """Given a tool_call dict without an id, When the guardrail blocks, Then the
    error ToolMessage is built defensively instead of raising KeyError."""
    mw = make_mw()
    sess = "sess-no-id"
    for i in range(1, 6):
        wrap_call(mw, sess, "T", {"a": 1}, "same", f"c{i}")
    request = ToolCallRequest(
        tool_call=as_any({"name": "T", "args": {"a": 1}}),
        tool=as_any(IDEMPOTENT_TOOL),
        state={"session_id": sess},
        runtime=as_any(as_runtime(as_runtime))(None),
    )
    out = mw._wrap_tool_call_impl(
        request, ToolMessage(content="same", tool_call_id="c6", name="T", status="success")
    )
    assert out.status == "error"
    assert out.tool_call_id == ""


def test_error_status_is_case_insensitive():
    """Given an uppercase ERROR status, When evaluated, Then it still counts as
    a failure (exact-failure WARN on the second identical call)."""
    mw = make_mw()
    sess = "sess-error-case"
    request = ToolCallRequest(
        tool_call={"name": "T", "args": {"a": 1}, "id": "c1"},
        tool=as_any(IDEMPOTENT_TOOL),
        state={"session_id": sess},
        runtime=as_any(as_runtime(as_runtime))(None),
    )
    # LangChain's ToolMessage.status is a Literal["success", "error"], so the
    # uppercase status is injected with a duck-typed result object.
    upper = SimpleNamespace(content="boom", status="ERROR", tool_call_id="c1", name="T")
    out1 = mw._wrap_tool_call_impl(request, upper)
    assert out1 is upper  # first failure is ALLOW → passthrough
    out2 = wrap_call(mw, sess, "T", {"a": 1}, "boom", "c2", status="error")
    assert "exact failure repetition" in out2.content


# --------------------------------------------------------- new: recovery mode (Task 6)
def _mkreq(sess, name, args, call_id):
    return ToolCallRequest(
        tool_call={"name": name, "args": args, "id": call_id},
        tool=as_any(IDEMPOTENT_TOOL),
        state={"session_id": sess},
        runtime=as_any(as_runtime(as_runtime))(None),
    )


def _drive_to_first_block(mw, sess, tool="T", args=None, content="same"):
    """5 identical idempotent successes → no-progress BLOCK on the 5th call."""
    args = args if args is not None else {"a": 1}
    outs = []
    for i in range(1, 6):
        outs.append(wrap_call(mw, sess, tool, args, content, f"c{i}"))
    return outs


def test_recovery_first_block_enters_mode_and_precheck_releases():
    mw = make_mw()
    sess = "sess-rec-unblock"
    outs = _drive_to_first_block(mw, sess)
    assert outs[0].content == "same"  # sanity: call 1 passes through untouched
    gs = mw._get_state(sess)
    assert gs.recovery_mode is True  # first BLOCK entered recovery
    assert "T" in gs.blocked_tools
    assert gs.recovery_violation_count == 0
    assert "recovery mode active" in outs[-1].content  # wrap-level recovery BLOCK message
    assert "⚠" in outs[-1].content
    # precheck releases the blocked tool (returns None) and removes it from the set
    assert mw._wrap_tool_call_precheck(_mkreq(sess, "T", {"a": 1}, "c10")) is None
    gs = mw._get_state(sess)
    assert "T" not in gs.blocked_tools


def test_recovery_violations_block_then_halt():
    mw = make_mw()
    sess = "sess-rec-halt"
    _drive_to_first_block(mw, sess)
    gs = mw._get_state(sess)
    assert gs.recovery_mode is True
    # released retry BLOCKs again → violation 1/1, still BLOCK (NOT HALT, max=1), re-blocked
    assert mw._wrap_tool_call_precheck(_mkreq(sess, "T", {"a": 1}, "c6")) is None
    out6 = wrap_call(mw, sess, "T", {"a": 1}, "same", "c6")
    gs = mw._get_state(sess)
    assert gs.recovery_violation_count == 1
    assert gs.halt_decision is None
    assert "T" in gs.blocked_tools  # re-blocked
    assert out6.status == "error"
    assert "recovery mode active" in out6.content
    # released again → 3rd BLOCK exceeds recovery_max_violations=1 → HALT (recovery message)
    assert mw._wrap_tool_call_precheck(_mkreq(sess, "T", {"a": 1}, "c7")) is None
    out7 = wrap_call(mw, sess, "T", {"a": 1}, "same", "c7")
    gs = mw._get_state(sess)
    assert gs.recovery_violation_count == 2
    assert gs.halt_decision == HALT
    assert "recovery mode violation limit exceeded" in out7.content
    assert "🔴" in out7.content


def test_recovery_disabled_legacy_behavior():
    mw = make_mw(recovery_mode_enabled=False)
    sess = "sess-rec-off"
    outs = _drive_to_first_block(mw, sess)
    gs = mw._get_state(sess)
    assert gs.recovery_mode is False  # never enters recovery
    assert gs.recovery_violation_count == 0
    assert "T" in gs.blocked_tools
    assert "recovery mode active" not in outs[-1].content  # legacy block text preserved
    assert outs[-1].content == mod.NO_PROGRESS_BLOCK_MESSAGE
    # legacy precheck short-circuit: actionable no-progress error, NO release
    blocked = mw._wrap_tool_call_precheck(_mkreq(sess, "T", {"a": 1}, "c10"))
    assert blocked is not None
    assert blocked.status == "error"
    assert blocked.content == mod.NO_PROGRESS_BLOCK_MESSAGE
    gs = mw._get_state(sess)
    assert "T" in gs.blocked_tools  # tool stays blocked — no release


def test_recovery_released_call_participates_in_pathology_counting():
    mw = make_mw()
    sess = "sess-rec-count"
    _drive_to_first_block(mw, sess)
    gs = mw._get_state(sess)
    np_key = f"T:{mod.ToolGuardrails._result_hash('same')}"
    assert gs.no_progress_counts[np_key] == 5
    # release + retry: counter keeps incrementing — released call gets FULL evaluation
    assert mw._wrap_tool_call_precheck(_mkreq(sess, "T", {"a": 1}, "c6")) is None
    out6 = wrap_call(mw, sess, "T", {"a": 1}, "same", "c6")
    gs = mw._get_state(sess)
    assert gs.no_progress_counts[np_key] == 6  # no suppression anywhere
    assert len(gs.records) == 6
    assert out6.status == "error"  # legitimately BLOCKed again by the counter


def test_recovery_state_resets_per_turn():
    mw = make_mw()
    sess = "sess-rec-reset"
    _drive_to_first_block(mw, sess)
    gs = mw._get_state(sess)
    assert gs.recovery_mode is True
    assert gs.blocked_tools
    # before_agent-equivalent per-turn reset (production hook: ToolGuardrails.before_agent)
    mw.before_agent({"session_id": sess}, None)
    fresh = mw._get_state(sess)
    assert fresh is not gs
    assert fresh.recovery_mode is False
    assert fresh.recovery_violation_count == 0
    assert fresh.blocked_tools == set()


# ------------------------------------------------------- signature streak (status-blind)
def test_signature_streak_warns_on_identical_successful_args():
    mw = make_mw(streak_warn_after=3)
    gs = mod._TurnGuardrailState()

    actions = [
        call(mw, gs, "web", "same-args", f"r{index}", is_idempotent=False) for index in range(3)
    ]

    assert actions[:2] == [ALLOW, ALLOW]
    assert actions[2] == WARN
    assert gs.last_pathology == ("tool_repetition", 3, 3)


def test_test_file_reads_are_exempt_from_the_signature_streak():
    mw = make_mw(streak_warn_after=3, streak_max_warnings_per_turn=1)
    gs = mod._TurnGuardrailState()

    actions = []
    for index in range(8):
        actions.append(
            mw._evaluate(
                gs,
                "read_file",
                "same-args",
                f"r{index}",
                False,
                True,
                False,
                tool_args={"path": "tests/test_bulk_create.py"},
            )
        )

    assert actions == [ALLOW] * 8
    assert gs.signature_streak == 0
    assert gs.blocked_signatures == set()


def test_a_non_test_read_still_trips_the_signature_streak():
    mw = make_mw(streak_warn_after=3)
    gs = mod._TurnGuardrailState()

    actions = [
        mw._evaluate(
            gs,
            "read_file",
            "same-args",
            f"r{index}",
            False,
            True,
            False,
            tool_args={"path": "django/db/models/query.py"},
        )
        for index in range(3)
    ]

    assert actions[:2] == [ALLOW, ALLOW]
    assert actions[2] == WARN


def test_only_read_file_gets_the_test_path_exemption():
    mw = make_mw(streak_warn_after=3)
    gs = mod._TurnGuardrailState()

    actions = [
        mw._evaluate(
            gs,
            "terminal",
            "same-args",
            f"r{index}",
            False,
            False,
            False,
            tool_args={"command": "cat tests/test_x.py"},
        )
        for index in range(3)
    ]

    assert actions[2] == WARN


def test_signature_streak_resets_when_the_signature_changes():
    mw = make_mw(streak_warn_after=3)
    gs = mod._TurnGuardrailState()

    for _ in range(2):
        call(mw, gs, "web", "args-a", "ra", is_idempotent=False)
    call(mw, gs, "web", "args-b", "rb", is_idempotent=False)
    action = ALLOW
    for _ in range(2):
        action = call(mw, gs, "web", "args-a", "rc", is_idempotent=False)

    assert action == ALLOW
    assert gs.last_pathology is None


def test_terminal_signature_streak_uses_the_tools_metadata_threshold():
    mw = make_mw(streak_warn_after=3)
    gs = mod._TurnGuardrailState()
    terminal_tool = SimpleNamespace(metadata={"streak_warn_after": 5})

    actions = [
        call(
            mw,
            gs,
            "terminal",
            "same-command",
            f"r{index}",
            is_idempotent=False,
            tool=terminal_tool,
        )
        for index in range(5)
    ]

    assert actions[:4] == [ALLOW] * 4
    assert actions[4] == WARN
    assert gs.last_pathology == ("tool_repetition", 5, 5)


def test_signature_streak_blocks_the_exact_call_after_the_warning_budget():
    mw = make_mw(streak_warn_after=3, streak_max_warnings_per_turn=1)
    gs = mod._TurnGuardrailState()

    first_cycle = [
        call(mw, gs, "T", "same", f"r{index}", is_idempotent=False) for index in range(3)
    ]
    second_cycle = [
        call(mw, gs, "T", "same", f"s{index}", is_idempotent=False) for index in range(3)
    ]

    assert first_cycle[-1] == WARN
    assert second_cycle[-1] == BLOCK
    assert gs.streak_warning_count == 1
    assert "T:same" in gs.blocked_signatures


def test_terminal_streak_blocks_after_three_warnings_not_never():
    """SWE 20261103_194320: one terminal command ran 69 times; WARN-only
    never stopped it and the agent exhausted its 90-call budget."""
    mw = make_mw(streak_warn_after=3)
    gs = mod._TurnGuardrailState()
    terminal_tool = SimpleNamespace(metadata={"streak_warn_after": 5})

    actions = [
        call(
            mw,
            gs,
            "terminal",
            "same-command",
            f"r{index}",
            is_idempotent=False,
            tool=terminal_tool,
        )
        for index in range(20)
    ]

    assert (
        actions[:19]
        == [ALLOW] * 4 + [WARN] + [ALLOW] * 4 + [WARN] + [ALLOW] * 4 + [WARN] + [ALLOW] * 4
    )
    assert actions[19] == BLOCK
    assert "terminal:same-command" in gs.blocked_signatures


def test_signature_streak_hard_stop_halts_after_the_warning_budget():
    mw = make_mw(
        streak_warn_after=3,
        streak_max_warnings_per_turn=1,
        hard_stop_enabled=True,
    )
    gs = mod._TurnGuardrailState()

    for index in range(3):
        call(mw, gs, "T", "same", f"r{index}", is_idempotent=False)
    actions = [call(mw, gs, "T", "same", f"s{index}", is_idempotent=False) for index in range(3)]

    assert actions[-1] == HALT
    assert gs.halt_decision == HALT


def test_signature_block_covers_only_the_repeated_arguments():
    mw = make_mw(streak_warn_after=3, streak_max_warnings_per_turn=1)
    ses = "sess-streak-scoped"
    for index in range(6):
        wrap_call(
            mw,
            ses,
            "web",
            {"q": "same"},
            f"r{index}",
            f"c{index}",
            tool=NON_IDEMPOTENT_TOOL,
        )

    # The blocked signature is refused BEFORE execution; recovery mode must not
    # release it (repetition blocks deliberately bypass recovery).
    gs = mw._get_state(ses)
    assert gs.recovery_mode is False
    assert "web" not in gs.blocked_tools
    blocked = mw._wrap_tool_call_precheck(_mkreq(ses, "web", {"q": "same"}, "c7"))
    assert blocked is not None
    assert blocked.content == mod.NO_PROGRESS_BLOCK_MESSAGE
    assert blocked.status == "error"

    # A different argument variant stays available.
    assert mw._wrap_tool_call_precheck(_mkreq(ses, "web", {"q": "other"}, "c8")) is None


def test_result_repetition_warns_once_then_blocks_the_tool():
    mw = make_mw(result_repetition_warn_after=3, result_repetition_block_after=6)
    gs = mod._TurnGuardrailState()

    actions = [
        call(
            mw,
            gs,
            "terminal",
            f"probe-{index}",
            None,
            is_idempotent=False,
            output_hash="same-output",
        )
        for index in range(6)
    ]

    assert actions[:2] == [ALLOW, ALLOW]
    assert actions[2] == WARN
    assert actions[3:5] == [ALLOW, ALLOW]
    assert actions[5] == BLOCK
    assert "terminal" in gs.blocked_tools
    assert gs.recovery_mode is False


def test_result_repetition_resets_when_the_result_changes():
    mw = make_mw(result_repetition_warn_after=3, result_repetition_block_after=6)
    gs = mod._TurnGuardrailState()

    actions = [
        call(
            mw,
            gs,
            "terminal",
            f"probe-{index}",
            None,
            is_idempotent=False,
            output_hash=f"output-{index}",
        )
        for index in range(6)
    ]

    assert actions == [ALLOW] * 6
    assert gs.result_repetition_streaks["terminal"] == 1


def test_wrap_result_repetition_blocks_the_tool_channel():
    mw = make_mw(result_repetition_warn_after=3, result_repetition_block_after=6)
    ses = "sess-result-repetition"

    outputs = [
        wrap_call(
            mw,
            ses,
            "terminal",
            {"commands": f"python probe{index}.py"},
            "identical output",
            f"c{index}",
            tool=NON_IDEMPOTENT_TOOL,
        )
        for index in range(6)
    ]

    assert "repeated identical result" in outputs[2].content
    assert outputs[2].status == "success"
    assert outputs[5].content == mod.NO_PROGRESS_BLOCK_MESSAGE
    assert outputs[5].status == "error"

    gs = mw._get_state(ses)
    assert "terminal" in gs.blocked_tools
    assert gs.recovery_mode is False
    blocked = mw._wrap_tool_call_precheck(
        _mkreq(ses, "terminal", {"commands": "python probe7.py"}, "c7")
    )
    assert blocked is not None
    assert blocked.status == "error"


def test_successful_source_edit_clears_stale_blocks():
    mw = make_mw(result_repetition_warn_after=3, result_repetition_block_after=6)
    ses = "sess-progress-clears"
    for index in range(6):
        wrap_call(
            mw,
            ses,
            "terminal",
            {"commands": f"python probe{index}.py"},
            "identical output",
            f"c{index}",
            tool=NON_IDEMPOTENT_TOOL,
        )

    gs = mw._get_state(ses)
    assert "terminal" in gs.blocked_tools
    assert gs.result_repetition_streaks

    patcher = SimpleNamespace(
        metadata={
            "idempotent": False,
            "side_effect_scope": "workspace",
            "clears_guardrail_blocks": True,
        }
    )
    edited = wrap_call(
        mw,
        ses,
        "patch_file",
        {"file_path": "m.py", "old_string": "a", "new_string": "b"},
        '{"success": true, "path": "/m.py"}',
        "p1",
        tool=patcher,
    )

    assert edited.status == "success"
    assert gs.blocked_tools == set()
    assert gs.blocked_signatures == set()
    assert "terminal" not in gs.result_repetition_streaks
    # The pre-edit failure/no-progress counters and records are gone too, so the
    # first failure of the new candidate does not immediately re-block.
    assert gs.exact_failure_counts == {}
    assert gs.no_progress_counts == {}
    assert [rec.name for rec in gs.records] == ["patch_file"]
    assert gs.recovery_mode is False
    # Verification is possible again after the edit.
    assert (
        mw._wrap_tool_call_precheck(_mkreq(ses, "terminal", {"commands": "verify.py"}, "c9"))
        is None
    )


def test_scratch_write_does_not_clear_blocks():
    mw = make_mw(result_repetition_warn_after=3, result_repetition_block_after=6)
    ses = "sess-scratch-no-clear"
    for index in range(6):
        wrap_call(
            mw,
            ses,
            "terminal",
            {"commands": f"python probe{index}.py"},
            "identical output",
            f"c{index}",
            tool=NON_IDEMPOTENT_TOOL,
        )

    wrap_call(
        mw,
        ses,
        "write_file",
        {"file_path": "probe20.py", "text": "print(1)"},
        '{"success": true, "path": "/probe20.py", "isNew": true}',
        "w1",
        tool=NON_IDEMPOTENT_TOOL,
    )

    assert "terminal" in mw._get_state(ses).blocked_tools


def test_args_hash_is_independent_of_key_order():
    assert mod.args_hash({"a": 1, "b": 2}) == mod.args_hash({"b": 2, "a": 1})


def test_wrap_message_names_the_signature_streak_pathology():
    mw = make_mw(streak_warn_after=3)
    sess = "sess-streak-message"
    outputs = [
        wrap_call(
            mw,
            sess,
            "web",
            {"q": "same"},
            f"result-{index}",
            f"c{index}",
            tool=NON_IDEMPOTENT_TOOL,
        )
        for index in range(3)
    ]

    assert "repeated identical call" in outputs[-1].content
    assert outputs[-1].status == "success"


# ---------------------------------------------------------------------------
# HALT must actually end the turn (measured live: 161 halt ToolMessages in one
# turn because nothing stopped the model from re-calling the tool).
# ---------------------------------------------------------------------------


def test_a_halted_turn_returns_a_terminal_message_instead_of_calling_the_model():
    mw = make_mw()
    session = "sess-halted"
    gs = mod._TurnGuardrailState()
    gs.halt_decision = HALT
    mod.state_register_mem.set_state(session, mod._GUARDRAIL_STATE_KEY, gs)
    called: list[object] = []

    def handler(request):
        called.append(request)
        raise AssertionError("the model must not be called after a halt")

    result = mw.wrap_model_call(SimpleNamespace(state={"session_id": session}), handler)

    assert isinstance(result, mod.AIMessage)
    assert "circuit breaker" in str(result.content)
    assert called == []


def test_an_unhalted_turn_still_calls_the_model():
    mw = make_mw()
    session = "sess-not-halted"
    marker = object()
    called: list[object] = []

    def handler(request):
        called.append(request)
        return marker

    result = mw.wrap_model_call(SimpleNamespace(state={"session_id": session}), handler)

    assert result is marker
    assert len(called) == 1


# ------------------------------------------------- blocked-tool repeat → HALT
def precheck(mw, sess, name, args, call_id):
    request = ToolCallRequest(
        tool_call={"name": name, "args": args, "id": call_id},
        tool=as_any(IDEMPOTENT_TOOL),
        state={"session_id": sess},
        runtime=as_any(as_runtime(as_runtime))(None),
    )
    return mw._wrap_tool_call_precheck(request)


def test_repeated_calls_to_a_blocked_tool_error_then_halt():
    """Ignored blocks return the no-progress error; the threshold then HALTs."""
    mw = make_mw(blocked_tool_halt_after=3)
    sess = "sess-blocked-tool-error"
    mw._before_agent_impl({"session_id": sess})
    gs = mw._get_state(sess)
    gs.blocked_tools.add("T")

    for index in range(2):
        out = precheck(mw, sess, "T", {"a": index}, f"c{index}")
        assert out is not None
        assert out.status == "error"
        assert out.content == mod.NO_PROGRESS_BLOCK_MESSAGE
        assert gs.halt_decision is None

    out3 = precheck(mw, sess, "T", {"a": 2}, "c2")
    assert out3 is not None
    assert "halted" in str(out3.content).lower()
    assert gs.halt_decision == HALT


def test_repeated_calls_to_a_blocked_signature_error_then_halt():
    """A blocked signature returns the no-progress error, then HALTs after 3 ignores."""
    mw = make_mw(blocked_tool_halt_after=3)
    sess = "sess-blocked-sig-error"
    mw._before_agent_impl({"session_id": sess})
    gs = mw._get_state(sess)
    sig = mod.signature("terminal", mod.args_hash({"commands": "ls testdata/config"}))
    gs.blocked_signatures.add(sig)

    out1 = precheck(mw, sess, "terminal", {"commands": "ls testdata/config"}, "c1")
    assert out1 is not None
    assert out1.content == mod.NO_PROGRESS_BLOCK_MESSAGE
    assert out1.status == "error"
    assert gs.halt_decision is None

    # A different argument variant still passes precheck (only the blocked
    # signature is refused).
    assert precheck(mw, sess, "terminal", {"commands": "pwd"}, "c4") is None

    out2 = precheck(mw, sess, "terminal", {"commands": "ls testdata/config"}, "c2")
    assert out2 is not None
    assert out2.content == mod.NO_PROGRESS_BLOCK_MESSAGE
    assert gs.halt_decision is None

    out3 = precheck(mw, sess, "terminal", {"commands": "ls testdata/config"}, "c3")
    assert out3 is not None
    assert "halted" in str(out3.content).lower()
    assert gs.halt_decision == HALT


def test_the_halt_threshold_comes_from_config():
    mw = make_mw(blocked_tool_halt_after=1)
    sess = "sess-blocked-halt-1"
    mw._before_agent_impl({"session_id": sess})
    gs = mw._get_state(sess)
    gs.blocked_tools.add("T")
    out = precheck(mw, sess, "T", {"a": 1}, "c1")
    assert "halted" in str(out.content).lower()
    assert gs.halt_decision == HALT


def test_stale_signature_intercept_decays_globally_and_releases():
    """After >10 other tool calls, each call decrements the intercept count globally."""
    mw = make_mw()
    sess = "sess-decay-sig"
    mw._before_agent_impl({"session_id": sess})
    gs = mw._get_state(sess)
    sig = mod.signature("terminal", mod.args_hash({"commands": "ls testdata/config"}))
    gs.blocked_signatures.add(sig)
    gs.signature_intercepts[sig] = 2
    gs.signature_last_call[sig] = 1
    gs.turn_tool_calls = 0

    # Calls 1..11: gap stays <= 10, no decay yet.
    for index in range(11):
        assert precheck(mw, sess, "other_tool", {"i": index}, f"o{index}") is None
    assert gs.signature_intercepts[sig] == 2
    assert sig in gs.blocked_signatures

    # Call 12: gap 12-1=11 > 10 -> one decrement.
    assert precheck(mw, sess, "other_tool", {"i": 11}, "o11") is None
    assert gs.signature_intercepts[sig] == 1
    assert sig in gs.blocked_signatures

    # Call 13: decrement to 0 -> released.
    assert precheck(mw, sess, "other_tool", {"i": 12}, "o12") is None
    assert sig not in gs.signature_intercepts
    assert sig not in gs.blocked_signatures
    assert precheck(mw, sess, "terminal", {"commands": "ls testdata/config"}, "c1") is None


def test_stale_result_intercept_decays_globally_and_unblocks_tool():
    mw = make_mw()
    sess = "sess-decay-result"
    mw._before_agent_impl({"session_id": sess})
    gs = mw._get_state(sess)
    result_hash = "deadbeef"
    res_key = f"terminal:{result_hash}"
    gs.blocked_tools.add("terminal")
    gs.result_intercepts[res_key] = 2
    gs.result_last_call[res_key] = 1
    gs.result_repetition_streaks["terminal"] = 6
    gs.last_result_hash_by_tool["terminal"] = result_hash
    gs.turn_tool_calls = 0

    for index in range(11):
        assert precheck(mw, sess, "other_tool", {"i": index}, f"o{index}") is None
    assert gs.result_intercepts[res_key] == 2

    assert precheck(mw, sess, "other_tool", {"i": 11}, "o11") is None
    assert gs.result_intercepts[res_key] == 1
    assert "terminal" in gs.blocked_tools

    assert precheck(mw, sess, "other_tool", {"i": 12}, "o12") is None
    assert res_key not in gs.result_intercepts
    assert "terminal" not in gs.blocked_tools
    assert "terminal" not in gs.result_repetition_streaks
    assert "terminal" not in gs.last_result_hash_by_tool
    assert precheck(mw, sess, "terminal", {"commands": "ls"}, "c1") is None


def test_last_call_count_refreshes_on_each_same_tool_and_result():
    mw = make_mw(result_repetition_warn_after=3, result_repetition_block_after=6)
    sess = "sess-last-call-refresh"
    mw._before_agent_impl({"session_id": sess})
    tool = NON_IDEMPOTENT_TOOL

    def _call(name, args, content, call_id):
        assert precheck(mw, sess, name, args, call_id) is None
        return wrap_call(mw, sess, name, args, content, call_id, tool=tool)

    _call("terminal", {"commands": "rg one"}, "same output", "c1")
    gs = mw._get_state(sess)
    sig = mod.signature("terminal", mod.args_hash({"commands": "rg one"}))
    res_key = f"terminal:{mod.ToolGuardrails._result_hash('same output')}"
    assert gs.turn_tool_calls == 1
    assert gs.signature_last_call[sig] == 1
    assert gs.result_last_call[res_key] == 1

    for index in range(5):
        _call("other_tool", {"i": index}, f"r{index}", f"o{index}")
    _call("terminal", {"commands": "rg one"}, "same output", "c2")
    gs = mw._get_state(sess)
    assert gs.turn_tool_calls == 7
    assert gs.signature_last_call[sig] == 7
    assert gs.result_last_call[res_key] == 7


# --------------------------------------------------------------------------- interception trace
def test_guardrail_event_records_trajectory_and_counter(monkeypatch):
    events = []

    def _record(session_id, kind, payload):
        events.append((session_id, kind, payload))

    class _FakeReg:
        def __init__(self):
            self.data = {}

        def get_state(self, sid, key, default=None):
            return self.data.get((sid, key), default)

        def set_state(self, sid, key, value):
            self.data[(sid, key)] = value
            return True

    monkeypatch.setattr("agent.trajectory_events.record_trajectory_event", _record)
    monkeypatch.setattr(mod, "state_register_mem", _FakeReg())

    mod._record_guardrail_event("sess-guard", BLOCK, "terminal", "ping_pong")

    assert len(events) == 1
    sid, kind, payload = events[0]
    assert sid == "sess-guard" and kind == "guardrail"
    assert payload == {"action": "block", "tool_name": "terminal", "reason": "ping_pong"}
    assert mod.state_register_mem.get_state("sess-guard", "_guardrail_block_terminal") == 1


def test_guardrail_event_skips_allow(monkeypatch):
    events = []
    monkeypatch.setattr(
        "agent.trajectory_events.record_trajectory_event",
        lambda *a, **k: events.append(a),
    )
    mod._record_guardrail_event("sess-guard", ALLOW, "terminal", "none")
    assert events == []


def test_guardrail_event_is_fail_open(monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("recorder down")

    monkeypatch.setattr("agent.trajectory_events.record_trajectory_event", _boom)
    mod._record_guardrail_event("sess-guard", HALT, "terminal", "loop")


def test_ping_pong_detects_non_idempotent_three_command_cycle():
    """DeepSWE actionlint: terminal A->B->C->A output repetition must not evade ping-pong."""
    mw = make_mw(ping_pong_warn_after=4, ping_pong_block_after=6)
    sess = "sess-non-idem-cycle"
    commands = ["cmd-a", "cmd-b", "cmd-c"]
    outputs = ["out-a", "out-b", "out-c"]
    results = []
    for index in range(10):
        slot = index % 3
        results.append(
            wrap_call(
                mw,
                sess,
                "terminal",
                {"commands": commands[slot]},
                outputs[slot],
                f"c{index}",
                tool=NON_IDEMPOTENT_TOOL,
            )
        )

    assert any("ping-pong loop" in str(r.content) for r in results)
    assert any(r.status == "error" for r in results)
    assert results[-1].status == "error"
    assert mw._get_state(sess).last_pathology == ("ping_pong", 6, 6)


def test_repeated_identical_patch_file_cannot_bypass_guardrails():
    """A successful patch_file loop must not clear the repetition history forever."""
    mw = make_mw(result_repetition_warn_after=3, result_repetition_block_after=6)
    ses = "sess-patch-repeat"
    patcher = SimpleNamespace(
        metadata={
            "idempotent": False,
            "side_effect_scope": "workspace",
            "clears_guardrail_blocks": True,
        }
    )
    args = {"file_path": "m.go", "old_string": "a", "new_string": "b"}
    results = [
        wrap_call(
            mw,
            ses,
            "patch_file",
            args,
            '{"success": true, "path": "/m.go", "diff": "same"}',
            f"p{index}",
            tool=patcher,
        )
        for index in range(6)
    ]

    assert results[0].status == "success"
    assert results[-1].status == "error"
    assert results[-1].content == mod.NO_PROGRESS_BLOCK_MESSAGE


def test_alternating_patch_file_cycle_cannot_bypass_ping_pong():
    """A<->B successful edits must accumulate instead of clearing every time."""
    mw = make_mw(ping_pong_warn_after=4, ping_pong_block_after=6)
    ses = "sess-patch-cycle"
    patcher = SimpleNamespace(
        metadata={
            "idempotent": False,
            "side_effect_scope": "workspace",
            "clears_guardrail_blocks": True,
        }
    )
    variants = [
        (
            {"file_path": "m.go", "old_string": "a", "new_string": "b"},
            '{"success": true, "path": "/m.go", "diff": "add"}',
        ),
        (
            {"file_path": "m.go", "old_string": "b", "new_string": "a"},
            '{"success": true, "path": "/m.go", "diff": "remove"}',
        ),
    ]
    results = []
    for index in range(12):
        args, content = variants[index % 2]
        results.append(wrap_call(mw, ses, "patch_file", args, content, f"c{index}", tool=patcher))

    assert any("ping-pong loop" in str(r.content) for r in results)
    assert any(r.status == "error" for r in results)
    assert results[-1].status == "error"


def test_precheck_holds_state_lock_around_shared_state(monkeypatch):
    """B29: precheck must acquire _state_lock, not mutate shared state unlocked."""
    mw = make_mw()
    sess = "sess-precheck-lock"
    acquired = []
    real_lock = mw._state_lock

    def _spy_lock(sid):
        acquired.append(sid)
        return real_lock(sid)

    monkeypatch.setattr(mw, "_state_lock", _spy_lock)
    assert mw._wrap_tool_call_precheck(_mkreq(sess, "T", {"a": 1}, "c1")) is None
    assert acquired == [sess]


def test_concurrent_prechecks_do_not_drop_turn_counter(monkeypatch):
    """B29: parallel tool calls share one state; precheck must serialize the RMW."""
    mw = make_mw()
    sess = "sess-precheck-race"
    gs = mw._get_state(sess)
    mw._save_state(sess, gs)  # parallel calls share this one state object
    n = 24
    barrier = threading.Barrier(n)
    _orig_tick = mw._tick_turn_tool_call

    def _slow_tick(state, tool_name, args_digest):
        # Widen the read-modify-write window so an unlocked precheck loses counts.
        before = state.turn_tool_calls
        time.sleep(0.002)
        state.turn_tool_calls = before + 1
        state.signature_last_call[mod.signature(tool_name, args_digest)] = state.turn_tool_calls

    monkeypatch.setattr(mw, "_tick_turn_tool_call", _slow_tick)

    def _worker(idx):
        barrier.wait()
        mw._wrap_tool_call_precheck(_mkreq(sess, "T", {"a": idx}, f"c{idx}"))

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert gs.turn_tool_calls == n
