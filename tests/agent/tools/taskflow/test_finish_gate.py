"""Finish-gate tests: DAG completeness, evidence and the goal gate.

The finish path is gated before the DONE transition:

* ``dag_completeness`` — every step is done or blocked (none ready/dispatched);
* ``unresolved_steps`` — no step is blocked;
* ``evidence_reconciliation`` — the flow's AGGREGATED evidence (its steps'
  child sessions plus the creator's) has no failing/stale rows;

The tests exercise both the pass and reject branches, the omitted-params path,
``goal_satisfaction``'s fail-open contract (a broken judge never blocks a
finish) and ``evidence_reconciliation``'s different rule (an unreadable evidence
store is recorded on the flow and rejects, while an EMPTY store passes).
"""

from __future__ import annotations
from agent.tools.taskflow.tools._shared import tool_coroutine

from pathlib import Path

import pytest

from agent.tools.taskflow import build_legacy_taskflow_tools
from agent.tools.taskflow.registry import store_sqlite
from agent.tools.pub_base.evidence_ledger import EvidenceLedger
from agent.tools.pub_base.evidence_recorder import mark_evidence_stale
from config.features import EVIDENCE_CROSS_SESSION_STALENESS, EVIDENCE_REGRESSION_GATE
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit]

SESSION = "sess-finish-gate"
FLOW = "flow-finish-gate"


def _finish_tool():
    return {t.name: t for t in build_legacy_taskflow_tools()}["taskflow_finish"]


@pytest.fixture()
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> type[EvidenceLedger]:
    """Redirect the shared evidence ledger into a per-test file."""
    monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(tmp_path / "evidence.jsonl"))
    return EvidenceLedger


@pytest.fixture(autouse=True)
def _keep_the_regression_gate_out_of_evidence_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests pin ``evidence_reconciliation``'s stale/failing branches; the replay is its own suite."""
    monkeypatch.setitem(EVIDENCE_REGRESSION_GATE, "enabled", False)


async def _seed_flow(steps: list[dict], *, creator_session_key: str = SESSION) -> None:
    for step in steps:
        child = str(step.get("child_session_key") or "")
        if child:
            state_register_mem.set_state(child, StateKey.FLOW_ID, FLOW)
    await store_sqlite.create_flow(
        FLOW,
        {
            "description": "finish gate probe",
            "steps": steps,
            "results": [],
            "creator_session_key": creator_session_key,
        },
        session_id=SESSION,
    )


def _step(step_id: str, status: str, **extra: object) -> dict:
    return {
        "step_id": step_id,
        "task": f"do {step_id}",
        "depends_on": [],
        "status": status,
        **extra,
    }


# ---------------------------------------------------------------------------
# ``dag_completeness`` / ``unresolved_steps`` — DAG completeness and blocked steps
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_finish_succeeds_when_all_steps_done(isolated_db: Path, ledger: EvidenceLedger):
    await _seed_flow([_step("s1", "done"), _step("s2", "done")])

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW, summary="ok")

    assert "TaskFlow finished" in out and "status=done" in out


@pytest.mark.asyncio
async def test_finish_rejected_when_step_not_done(isolated_db: Path, ledger: EvidenceLedger):
    await _seed_flow([_step("s1", "done"), _step("s2", "ready")])

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert out.startswith("Error: Cannot finish")
    assert "have not started" in out and "s2" in out
    assert "protocol violation" in out


@pytest.mark.asyncio
async def test_finish_rejected_when_step_dispatched(isolated_db: Path, ledger: EvidenceLedger):
    await _seed_flow([_step("s1", "dispatched")])

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert out.startswith("Error: Cannot finish")
    assert "not done/blocked" in out


@pytest.mark.asyncio
async def test_finish_rejected_when_step_blocked(isolated_db: Path, ledger: EvidenceLedger):
    await _seed_flow([_step("s1", "blocked", block_reason="acceptance failed")])

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert out.startswith("Error: Cannot finish")
    assert "blocked" in out and "acceptance failed" in out


# ---------------------------------------------------------------------------
# ``evidence_reconciliation`` — evidence
# ---------------------------------------------------------------------------


CHILD_A = "agent:main:subagent:child-a"
CHILD_B = "agent:main:subagent:child-b"


@pytest.mark.asyncio
async def test_finish_succeeds_when_evidence_passes(isolated_db: Path, ledger: EvidenceLedger):
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    ledger.for_session(CHILD_A).append(kind="test", command="pytest -q", status="passed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out


@pytest.mark.asyncio
async def test_finish_rejected_when_evidence_failed(isolated_db: Path, ledger: EvidenceLedger):
    """The regression: evidence rows carry the STEP'S child session key.

    The old test seeded rows under the flow id, a key no producer writes — the
    gate looked up the same nonexistent key and always passed.
    """
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    ledger.for_session(CHILD_A).append(kind="test", command="pytest -q", status="failed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "failing verification evidence" in out


@pytest.mark.asyncio
async def test_phase1_failure_rejects_without_calling_phase2_fork(
    isolated_db: Path, ledger: EvidenceLedger, monkeypatch: pytest.MonkeyPatch
):
    """A hard Phase 1 failure must short-circuit before the light fork runs."""
    called: list[dict] = []

    async def _unexpected_fork(**kwargs: object) -> None:
        called.append(kwargs)
        raise AssertionError("Phase 2 fork must not run after a Phase 1 rejection")

    monkeypatch.setattr("agent.fork.fork_agent", _unexpected_fork)
    await _seed_flow(
        [
            _step("s1", "done", child_session_key=CHILD_A),
            _step("s2", "done"),
            _step("s3", "done"),
        ]
    )
    ledger.for_session(CHILD_A).append(kind="test", command="pytest -q", status="failed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "failing verification evidence" in out
    assert called == []


@pytest.mark.asyncio
async def test_finish_rejected_when_evidence_stale(isolated_db: Path, ledger: EvidenceLedger):
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    ledger.for_session(CHILD_A).append(kind="test", command="pytest foo.py", status="passed")
    ledger.for_session(CHILD_A).mark_stale_for_path("foo.py")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "stale evidence" in out


@pytest.mark.asyncio
async def test_finish_accepts_a_passed_command_that_mentions_fail(
    isolated_db: Path, ledger: EvidenceLedger
):
    """Command text is data, not evidence status: a literal ``FAIL`` in a grep pattern must not reject."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    ledger.for_session(CHILD_A).append(
        kind="test",
        command="pytest -q | rg -n 'Test Files|Tests |FAIL'",
        status="passed",
    )

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out


@pytest.mark.asyncio
async def test_finish_accepts_creator_fresh_pass_under_canonical_creator_key(
    isolated_db: Path, ledger: EvidenceLedger
):
    """Production stores creator_session_key as ``agent:main:session:<id>`` while evidence uses the bare id."""
    from agent.tools.taskflow.tools._shared import requester_session_key

    await _seed_flow(
        [_step("s1", "done", child_session_key=CHILD_A)],
        creator_session_key=requester_session_key(SESSION),
    )
    try:
        state_register_mem.set_state(SESSION, StateKey.FLOW_ID, FLOW)
        ledger.for_session(CHILD_A).append(kind="test", command="pytest old.py", status="passed")
        ledger.for_session(CHILD_A).mark_stale_for_path("old.py")
        ledger.for_session(SESSION).append(kind="test", command="pnpm test", status="passed")

        out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

        assert "TaskFlow finished" in out
    finally:
        state_register_mem.delete_state(SESSION, StateKey.FLOW_ID)


@pytest.mark.asyncio
async def test_finish_fallback_reads_creator_rows_under_canonical_creator_key(
    isolated_db: Path, ledger: EvidenceLedger
):
    from agent.tools.taskflow.tools._shared import requester_session_key

    await _seed_flow(
        [_step("s1", "done", child_session_key=CHILD_A)],
        creator_session_key=requester_session_key(SESSION),
    )
    state_register_mem.clear_session(CHILD_A)
    ledger.for_session(SESSION).append(kind="test", command="pytest creator.py", status="failed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "failing verification evidence" in out
    assert "pytest creator.py" in out


@pytest.mark.asyncio
async def test_taskflow_create_stamps_the_creator_flow_context(
    isolated_db: Path, ledger: EvidenceLedger
):
    from agent.tools.taskflow.tools.taskflow_create import taskflow_create

    flow_id = "flow-creator-stamp"
    try:
        out = await tool_coroutine(taskflow_create)(
            session_id=SESSION,
            flow_id=flow_id,
            description="creator stamp probe",
        )
        assert "Error" not in out, out
        assert state_register_mem.get_state(SESSION, StateKey.FLOW_ID) == flow_id
    finally:
        state_register_mem.delete_state(SESSION, StateKey.FLOW_ID)


@pytest.mark.asyncio
async def test_finish_accepts_stale_rows_once_a_fresh_pass_exists(
    isolated_db: Path, ledger: EvidenceLedger
):
    """Historical stale rows from an earlier step are advisory once the flow has fresh verification."""
    await _seed_flow(
        [
            _step("s1", "done", child_session_key=CHILD_A),
            _step("s2", "done", child_session_key=CHILD_B),
        ]
    )
    ledger.for_session(CHILD_A).append(kind="test", command="pytest old.py", status="passed")
    ledger.for_session(CHILD_A).mark_stale_for_path("old.py")
    ledger.for_session(CHILD_B).append(kind="test", command="pytest fresh.py", status="passed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out


@pytest.mark.asyncio
async def test_finish_still_rejects_a_failed_row_beside_a_fresh_pass(
    isolated_db: Path, ledger: EvidenceLedger
):
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    ledger.for_session(CHILD_A).append(kind="test", command="pytest bad.py", status="failed")
    ledger.for_session(CHILD_A).append(kind="lint", command="ruff check .", status="passed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "failing verification evidence" in out
    assert "pytest bad.py" in out


@pytest.mark.asyncio
async def test_finish_rejected_when_a_sibling_write_invalidated_a_steps_evidence(
    isolated_db: Path,
    ledger: EvidenceLedger,
    monkeypatch: pytest.MonkeyPatch,
):
    """A passes F; sibling B later writes F. A's evidence must reach ``evidence_reconciliation`` as stale."""
    monkeypatch.setitem(EVIDENCE_CROSS_SESSION_STALENESS, "enabled", True)
    await _seed_flow(
        [
            _step("s1", "done", child_session_key=CHILD_A),
            _step("s2", "done", child_session_key=CHILD_B),
        ]
    )
    ledger.for_session(CHILD_A).append(
        kind="test",
        command="pytest tests/test_feature.py",
        status="passed",
    )

    mark_evidence_stale("tests/test_feature.py", CHILD_B)

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "stale evidence" in out
    assert "tests/test_feature.py" in out


@pytest.mark.asyncio
async def test_finish_aggregates_every_steps_child_session(
    isolated_db: Path, ledger: EvidenceLedger
):
    """Two dispatched steps, one failing verification → the flow is rejected."""
    await _seed_flow(
        [
            _step("s1", "done", child_session_key=CHILD_A),
            _step("s2", "done", child_session_key=CHILD_B),
        ]
    )
    ledger.for_session(CHILD_A).append(kind="test", command="pytest a.py", status="passed")
    ledger.for_session(CHILD_B).append(kind="lint", command="ruff b.py", status="failed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "failing verification evidence" in out
    assert "ruff b.py" in out


@pytest.mark.asyncio
async def test_finish_reads_evidence_by_flow_id_even_when_the_step_key_is_stale(
    isolated_db: Path, ledger: EvidenceLedger
):
    """The flow stamp survives a lost/incorrect step child_session_key."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    ledger.for_session("agent:main:subagent:lost-from-the-step").append(
        kind="test", command="pytest lost.py", status="failed", flow_id=FLOW
    )

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "failing verification evidence" in out
    assert "pytest lost.py" in out


@pytest.mark.asyncio
async def test_the_creators_own_verification_counts_too(
    isolated_db: Path, ledger: EvidenceLedger, monkeypatch: pytest.MonkeyPatch
):
    """A creator row stamped for this flow (e.g. finish-time replay) counts."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    ledger.for_session(CHILD_A).append(kind="test", command="pytest a.py", status="passed")
    ledger.for_session(SESSION).append(kind="lint", command="ruff .", status="failed", flow_id=FLOW)

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "failing verification evidence" in out
    assert "ruff ." in out


# ---------------------------------------------------------------------------
# Fail-open — an unavailable probe never blocks a finish
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_finish_stamps_and_restores_the_creator_flow_context(
    isolated_db: Path, ledger: EvidenceLedger, monkeypatch: pytest.MonkeyPatch
):
    await _seed_flow([_step("s1", "done")])
    from agent.tools.taskflow import evidence_collector

    seen: dict[str, str] = {}

    def capture(**_kwargs):
        seen["during"] = str(state_register_mem.get_state(SESSION, StateKey.FLOW_ID, "") or "")
        return None

    monkeypatch.setattr(evidence_collector, "collect_evidence_summary", capture)
    state_register_mem.set_state(SESSION, StateKey.FLOW_ID, "before")
    try:
        out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)
        after = str(state_register_mem.get_state(SESSION, StateKey.FLOW_ID, "") or "")
    finally:
        state_register_mem.clear_session(SESSION)

    assert "TaskFlow finished" in out
    assert seen["during"] == FLOW
    assert after == "before"


@pytest.mark.asyncio
async def test_finish_reads_only_flow_stamped_evidence(isolated_db: Path, ledger: EvidenceLedger):
    """An old unstamped failing row does not contaminate a flow's read."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    state_register_mem.clear_session(CHILD_A)
    ledger.for_session(CHILD_A).append(kind="test", command="pytest old.py", status="failed")
    ledger.for_session("agent:main:subagent:flow-pass").append(
        kind="test", command="pytest ok.py", status="passed", flow_id=FLOW
    )

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out


@pytest.mark.asyncio
async def test_an_unreadable_evidence_collector_rejects_and_records_unavailable(
    isolated_db: Path, ledger: EvidenceLedger, monkeypatch: pytest.MonkeyPatch
):
    """The evidence read is not fail-open — an unverifiable finish is rejected."""
    await _seed_flow([_step("s1", "done")])
    from agent.tools.taskflow import evidence_collector

    def boom(**_kwargs):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(evidence_collector, "collect_evidence_summary", boom)

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "evidence ledger is unavailable" in out
    assert "TaskFlow finished" not in out
    stored = await store_sqlite.get_flow(FLOW, SESSION)
    assert stored is not None
    assert "ledger unavailable" in stored["state"]["evidence_unavailable"]
    assert stored["status"] != "done"


@pytest.mark.asyncio
async def test_an_empty_evidence_ledger_still_passes(isolated_db: Path, ledger: EvidenceLedger):
    """No rows is not the same as an unreadable store: nothing contradicts the finish."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out


@pytest.mark.asyncio
async def test_finish_falls_back_to_the_flows_sessions_after_a_restart(
    isolated_db: Path, ledger: EvidenceLedger
):
    """P3-2: the flow stamps live in memory only, so a restart orphans them.

    With no flow-stamped row, the strict read is empty; ``evidence_reconciliation`` then reads the
    flow's OWN sessions (its step children plus the creator), which is the only
    way the evidence that still exists can gate the finish.
    """
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    state_register_mem.clear_session(CHILD_A)  # nothing survives a restart
    ledger.for_session(CHILD_A).append(kind="test", command="pytest new.py", status="failed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert out.startswith("Error: Finish gate rejected")
    assert "failing verification evidence" in out


@pytest.mark.asyncio
async def test_the_fallback_still_lets_a_clean_flow_finish(
    isolated_db: Path, ledger: EvidenceLedger
):
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    state_register_mem.clear_session(CHILD_A)
    ledger.for_session(CHILD_A).append(kind="test", command="pytest new.py", status="passed")

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out


# ---------------------------------------------------------------------------
# Gate C: handoff verification claims ↔ evidence ledger reconciliation
# ---------------------------------------------------------------------------

_HANDOFF_WITH_PASS_CLAIM = {"success_steps": ["ran pytest -q"]}


@pytest.mark.asyncio
async def test_gate_c_rejects_a_pass_claim_that_contradicts_failed_evidence(
    isolated_db: Path, ledger: EvidenceLedger, seed_child_verdict
):
    """A child claiming a verification passed while the ledger records FAIL is
    a hard contradiction — the finish is rejected even though the step is done."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    seed_child_verdict(CHILD_A, handoff=_HANDOFF_WITH_PASS_CLAIM)
    ledger.for_session(CHILD_A).append(
        kind="test", command="pytest -q", status="failed", flow_id=FLOW
    )

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "Finish gate rejected: handoff contradicts evidence" in out
    assert "pytest -q" in out
    assert "TaskFlow finished" not in out


@pytest.mark.asyncio
async def test_gate_c_unverified_claim_passes_with_only_a_warning(
    isolated_db: Path, ledger: EvidenceLedger, seed_child_verdict, monkeypatch
):
    """No matching evidence row is advisory: command spellings differ, so a
    claim with no evidence stays a warning rather than a hard rejection."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    seed_child_verdict(CHILD_A, handoff=_HANDOFF_WITH_PASS_CLAIM)

    # loguru owns its own stderr sink, so observe the gate's warning at the
    # logging call site instead of relying on caplog/capsys.
    import sys

    # The package re-exports the @tool object under the module's name, so the
    # real module must be resolved through sys.modules.
    finish_mod = sys.modules["agent.tools.taskflow.tools.taskflow_finish"]

    warnings: list[str] = []
    real_warning = finish_mod.logger.warning

    def _spy(message, *args, **kwargs):
        warnings.append(str(message))
        return real_warning(message, *args, **kwargs)

    monkeypatch.setattr(finish_mod.logger, "warning", _spy)

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out
    assert any("unverified handoff claims" in message for message in warnings)


@pytest.mark.asyncio
async def test_gate_c_passes_when_the_child_emitted_no_handoff(
    isolated_db: Path, ledger: EvidenceLedger, seed_child_verdict
):
    """A silent child (no handoff object) contributes no claims: preserve the
    long-standing 'no evidence = pass' contract."""
    await _seed_flow([_step("s1", "done", child_session_key=CHILD_A)])
    seed_child_verdict(CHILD_A, handoff=None)

    out = await tool_coroutine(_finish_tool())(session_id=SESSION, flow_id=FLOW)

    assert "TaskFlow finished" in out
