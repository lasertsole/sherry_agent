"""taskflow_finish: mark the flow done (openclaw finish).

The finish path is gated before the DONE transition:

* ``dag_completeness`` — every step is ``done`` or ``blocked`` (none may
  still be ``ready``/``dispatched``).
* ``unresolved_steps`` — a ``blocked`` step needs intervention, not a completion record.
* ``evidence_reconciliation`` — a two-phase, flow-scoped gate:
  - Phase 1 (always): reconcile each step child's handoff verification claims
    against the evidence ledger, replay verification commands, and reject on
    FAIL/broken/stale rows or a direct contradiction.
  - Phase 2 (opt-in): a read-only light fork — the former standalone
    ``goal_satisfaction`` (Gate E), now absorbed here and given Phase 1's
    verified facts so it checks the results against the goal in context.

Both phases fail open on infrastructure/model errors: a broken judge or replay
probe must never pin a flow open. Phase 1's ledger READ is different in one
respect: if the collector is unavailable the finish is rejected and the reason
is recorded as ``evidence_unavailable`` — an unverifiable completion must not
silently pass. A flow with no evidence rows at all still passes.
"""

import json
from typing import Any, NamedTuple

from langchain_core.tools import tool
from loguru import logger

from ..config import StepStatus, TaskFlowStatus
from ..registry import store_sqlite
from ..progress_push import push_taskflow_progress
from ..registry.store_sqlite import FlowConflictError, FlowNotFoundError
from config.features import EVIDENCE_RECONCILIATION, TASKFLOW_INFRA
from agent.tools.pub_base import SessionId
from agent.tools.pub_base.evidence_ledger import EvidenceLedger
from ._shared import (
    conflict_error,
    detached_child_keys,
    is_terminal,
    not_found_error,
    step_status,
    terminal_error,
)


# ``dag_completeness`` only considers work that has not settled yet;
# failed/skipped/cancelled are ``unresolved_steps``' decisions.
_PENDING_STATUSES = (StepStatus.READY.value, StepStatus.DISPATCHED.value)


async def _goal_satisfaction_gate(
    flow: dict, phase1_text: str = "", session_id: str = ""
) -> str | None:
    """``goal_satisfaction``: does the result set satisfy the original goal?

    The preceding gates prove the DAG is finished and the evidence is clean;
    none of them reads the RESULTS against the goal the user stated. This gate asks a
    light fork (the unified ``agent/fork.py``: the taskflow model plus a
    read-only verification tool face) that one question, so a flow whose steps
    all "passed" their own criteria cannot close while the goal is unmet.
    Opt-in by construction: it runs only when the flow carries a
    ``description`` (the goal), and it is fail-open — a judge error passes,
    because a broken judge must never pin a flow open.

    ``phase1_text`` carries Gate C Phase 1's ledger reconciliation result so
    this judge (the absorbed Gate E) can weigh verified facts instead of
    judging step results in a vacuum. It is appended to the user prompt as a
    "Fact-Check Results (Phase 1)" section.

    Returns ``None`` to pass, else the rejection text (which names
    ``taskflow_replan`` so the model knows the next move).
    """
    if not EVIDENCE_RECONCILIATION["enabled"]:
        return None
    state = dict(flow.get("state") or {})
    goal = str(state.get("description") or flow.get("description") or "").strip()
    if not goal:
        return None  # no stated goal -> nothing to check (behaviour unchanged)
    steps = [step for step in (state.get("steps") or []) if isinstance(step, dict)]
    if len(steps) < int(EVIDENCE_RECONCILIATION["min_steps"]):
        # A small flow's work is already judged at the child level (the
        # CompletionJudge reviews every spawn); a flow-level second verdict on
        # one or two steps is the overlap with the child-level CompletionJudge.
        logger.debug(
            "Gate C Phase 2 skipped: {} step(s) < min_steps={}",
            len(steps),
            EVIDENCE_RECONCILIATION["min_steps"],
        )
        return None

    results = [
        record
        for record in (state.get("results") or [])
        if isinstance(record, dict) and str(record.get("result") or "").strip()
    ]
    if not results:
        return None  # nothing to judge (a flow with results is the interesting case)

    joined = "\n---\n".join(
        f"[{record.get('step_id') or record.get('child_session_key') or 'step'}] "
        f"{str(record.get('result'))[: int(EVIDENCE_RECONCILIATION['max_result_chars'])]}"
        for record in results
    )
    fact_section = f"\n{phase1_text}\n" if phase1_text.strip() else ""
    prompt = (
        f"Goal:\n{goal}\n\nStep results:\n{joined}\n"
        f"{fact_section}\n"
        "Does the collected work satisfy the goal, given the verified facts above? "
        "Verify any claim with the available read-only tools before deciding. "
        "Return either one JSON object "
        '\'{"verdict":"PASS"|"FAIL","reason":"...","failed_steps":[...]}\' '
        "or exactly one line: 'GOAL_MET: <one-line reason>' or "
        "'GOAL_NOT_MET: <what is missing>'."
    )
    try:
        # Imported at call time (like the other decision-model call sites): the
        # constructor seam stays patchable and no model client is built at import.
        # lazy re-export resolved through models/__init__.__getattr__
        from agent.fork import ForkToolGate, fork_agent
        from models import build_taskflow_llm  # pyright: ignore[reportAttributeAccessIssue]

        # The fork's middleware require a non-empty state identity. A finish
        # call normally carries the caller's session; a direct gate call (tests,
        # internal) falls back to a flow-scoped key, cleared afterwards so the
        # guardrail/iteration state cannot accumulate.
        run_session_id = session_id or f"taskflow-gate-c2:{flow.get('flow_id') or 'flow'}"
        system_prompt = _resolve_gate_c_system_prompt(run_session_id)
        result = await fork_agent(
            mode="light",
            session_id=run_session_id,
            system_prompt=system_prompt,
            task=prompt,
            model=build_taskflow_llm(temperature=0),
            tools=_gate_c_phase2_tool_face(),
            tool_gate=ForkToolGate(allowed_tool_names=set(_GATE_C_PHASE2_TOOL_NAMES)),
            max_iterations=max(1, int(EVIDENCE_RECONCILIATION["fork_max_turns"])),
            lane="background_review",
            sandbox=True,
        )
        raw = str(result.result_text or "").strip()
    except Exception as exc:  # noqa: BLE001 - fail-open boundary of this gate
        logger.warning("Gate C Phase 2 skipped (judge error, failing open): {}", exc)
        return None
    finally:
        if not session_id:
            try:
                from runtime import state_register_mem

                state_register_mem.clear_session(
                    f"taskflow-gate-c2:{flow.get('flow_id') or 'flow'}"
                )
            except Exception as exc:  # noqa: BLE001 - cleanup is best-effort
                logger.debug("Gate C Phase 2: state cleanup skipped: {}", exc)

    verdict, reason = _parse_gate_c_verdict(raw)
    if verdict == "FAIL":
        logger.info("Gate C Phase 2 rejected the finish: {}", reason[:200])
        return (
            f"Error: Cannot finish: the goal is not met ({reason}). "
            "Re-plan the remaining work with taskflow(action='replan'), or finish the missing "
            "steps and try again."
        )
    # PASS, an unrecognized verdict and an empty answer all fail open: Phase 1
    # is the deterministic safety gate; the fork is the verification upgrade.
    return None


_GOAL_GATE_SYSTEM_PROMPT = (
    "You verify whether a set of completed step results satisfies the stated goal. "
    "You also see Phase 1 fact-check results — use them to ground your judgment: "
    "a verified contradiction is decisive, while advisory warnings (chain gaps, "
    "unverified claims, unexpected changes) are context, not automatic failures. "
    "You may read files and run verification commands to check a claim before "
    "judging. Be strict about missing deliverables, but do not invent requirements "
    "that were never asked for. Answer with exactly one line: 'GOAL_MET: <reason>' "
    "or 'GOAL_NOT_MET: <what is missing>'."
)

#: Appended to the CALLER's system prompt so the fork keeps the provider prefix
#: cache instead of replacing it with a gate-only prompt. The fallback prompt
#: above is used only when the caller prompt cannot be resolved.
_GATE_C_PHASE2_VERIFICATION_APPENDIX = (
    "\n\nTaskFlow Gate C Phase 2 verification: "
    "When asked whether collected step results satisfy a goal, use the available "
    "read-only tools to check the claim before answering. Treat Phase 1 "
    "fact-check facts as ground truth: verified contradictions are decisive; "
    "advisory warnings are context, not automatic failures. "
    "Prefer one JSON object: "
    '{"verdict":"PASS"|"FAIL","reason":"<one sentence>","failed_steps":["step-id"]}. '
    "A legacy one-line answer — 'GOAL_MET: <reason>' or 'GOAL_NOT_MET: <what is missing>' "
    "— is also accepted. Do not invent requirements beyond the stated goal."
)


def _resolve_gate_c_system_prompt(session_id: str) -> str:
    """Reuse the caller's system prompt, with a fixed verification appendix.

    The prefix is byte-identical to the caller's cached prompt whenever it can
    be resolved, which preserves the provider's prompt-cache hit. A resolution
    failure is not a gate failure: the dedicated fallback prompt keeps the old
    behaviour.
    """
    try:
        from agent.middlewares.system_prompt.core import _get_and_reload_system_prompt

        caller_prompt = str(_get_and_reload_system_prompt(session_id) or "").strip()
    except Exception as exc:  # noqa: BLE001 - prompt lookup is best-effort
        logger.debug("Gate C Phase 2: caller system prompt unavailable: {}", exc)
        return _GOAL_GATE_SYSTEM_PROMPT
    if not caller_prompt:
        return _GOAL_GATE_SYSTEM_PROMPT
    return f"{caller_prompt}{_GATE_C_PHASE2_VERIFICATION_APPENDIX}"


def _parse_gate_c_verdict(raw: str) -> tuple[str | None, str]:
    """Parse PASS/FAIL from a JSON verdict or the legacy text contract.

    ``(None, ...)`` means "no explicit verdict": the fork is an upgrade layer,
    so an ambiguous or missing verdict fails open. Phase 1 remains the gate that
    rejects hard evidence failures and contradictions.
    """
    text = str(raw or "").strip()
    if not text:
        return None, ""

    data: Any = None
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
        except (json.JSONDecodeError, TypeError, ValueError):
            data = None
    if isinstance(data, dict):
        verdict = str(data.get("verdict") or "").strip().upper()
        reason = str(data.get("reason") or "").strip()
        failed = data.get("failed_steps") or []
        if not isinstance(failed, list | tuple):
            failed = [failed]
        details = ", ".join(str(item) for item in failed if str(item).strip())
        reason = f"{reason} (failed_steps: {details})" if details else reason
        if verdict in {"FAIL", "GOAL_NOT_MET", "NOT_MET"}:
            return "FAIL", reason or "no reason given"
        if verdict in {"PASS", "GOAL_MET", "MET"}:
            return "PASS", reason
        return None, ""

    upper = text.upper()
    if "GOAL_NOT_MET" in upper:
        reason = text.split(":", 1)[1].strip() if ":" in text else text
        return "FAIL", reason or "no reason given"
    if "GOAL_MET" in upper:
        reason = text.split(":", 1)[1].strip() if ":" in text else text
        return "PASS", reason
    return None, ""


#: The read-only verification face the Phase 2 judgment may execute. Terminal is
#: included so the judge can re-run the flow's own verification; every checked
#: call still passes ToolGuardrails, and the iteration budget is small (10).
_GATE_C_PHASE2_TOOL_NAMES = (
    "read_file",
    "search_files",
    "terminal",
    "explore",
    "callers",
    "callees",
    "impact",
    "path",
)


def _gate_c_phase2_tool_face() -> list[Any]:
    """The Phase 2 fork's tool list, in the main face's order."""
    from agent import get_agent_tools

    return [
        tool for tool in get_agent_tools() if getattr(tool, "name", "") in _GATE_C_PHASE2_TOOL_NAMES
    ]


class _EvidenceReconciliationOutcome(NamedTuple):
    """``evidence_reconciliation``'s verdict: an ``Error:`` text and/or an availability failure."""

    error: str | None = None
    #: Set when the evidence store could not be READ. The caller records
    #: it in the flow state; the finish is rejected rather than silently passed.
    unavailable: str | None = None


async def _evidence_reconciliation_gate(
    flow: dict, steps: list[dict], session_id: str = ""
) -> _EvidenceReconciliationOutcome:
    """Reconcile handoff claims against evidence, then check evidence state.

    The gate reads ONE flow's rows by ``flow_id``. A step child is stamped at
    spawn; during this finish call the creator session is temporarily stamped
    too, so its replay rows (and any direct verification it runs) carry the
    flow. The previous creator value is restored in ``finally``. A flow with no
    stamped rows has no evidence and passes.

    Before reading the summary, the regression gate replays the flow's passed
    verification commands once (finish-time batch, not per announce): a pass
    clears a false-positive stale row, a failure records ``broken``. The replay
    is fail-open and skips unsafe/unparseable commands, so it can never turn an
    infrastructure error into a rejection.

    An unreadable collector is NOT fail-open: the returned outcome carries
    ``unavailable`` and an ``Error:`` text, so taskflow_finish records the reason
    and keeps the flow open. Only a genuinely empty ledger passes.
    """
    creator_key = str((flow.get("state") or {}).get("creator_session_key") or "")
    if creator_key:
        from agent.tools.subagent.registry.session_keys import normalize_session_key

        creator_key = normalize_session_key(creator_key) or creator_key
    flow_id = str(flow.get("flow_id") or "")
    keys = [str(step.get("child_session_key") or "") for step in steps]
    keys.append(creator_key)
    evidence_rows: list[dict] = []

    previous_flow_id = ""
    if creator_key and flow_id:
        from runtime import StateKey, state_register_mem

        previous_flow_id = str(
            state_register_mem.get_state(creator_key, StateKey.FLOW_ID, "") or ""
        )
        state_register_mem.set_state(creator_key, StateKey.FLOW_ID, flow_id)
    try:
        try:
            from agent.tools.pub_base.regression_gate import (
                prioritized_sessions,
                reverify_flow_evidence,
            )

            priority = prioritized_sessions(steps, keys, creator_session_key=creator_key)
            await reverify_flow_evidence(
                keys,
                creator_session_key=creator_key,
                priority_session_keys=priority,
            )
        except Exception as exc:  # noqa: BLE001 - the replay is an optional probe
            logger.warning("Regression gate skipped (fail-open): {}", exc)
        try:
            from ..evidence_collector import (
                collect_evidence_state,
                collect_evidence_summary,
            )

            evidence = collect_evidence_summary(flow_id=flow_id)
            evidence_state = collect_evidence_state(flow_id=flow_id)
            if not evidence:
                # A restart clears the in-memory flow stamps (``StateKey.FLOW_ID``
                # has no persisted twin), so every row of a still-open flow reads
                # as unstamped and the strict flow-scoped read comes back empty.
                # Falling back to the flow's OWN sessions (its step children plus
                # the creator) is the only way to see evidence that still exists;
                # it never widens to the whole session beyond those keys.
                evidence = collect_evidence_summary(session_keys=keys)
                evidence_state = collect_evidence_state(session_keys=keys)
            evidence_rows = EvidenceLedger.read_for_flow(flow_id)
            if not evidence_rows:
                grouped = EvidenceLedger.read_for_keys(keys)
                evidence_rows = [row for key in keys for row in grouped.get(key, [])]
        except Exception as exc:  # noqa: BLE001 - unavailable is recorded, not ignored
            detail = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("TaskFlow evidence gate unavailable (rejecting the finish): {}", detail)
            return _EvidenceReconciliationOutcome(
                error=(
                    "Error: Cannot finish: the verification evidence ledger is unavailable "
                    f"({detail}), so completion cannot be verified. Retry after the evidence "
                    "store recovers, or cancel the flow."
                ),
                unavailable=detail,
            )
    finally:
        if creator_key and flow_id:
            from runtime import StateKey, state_register_mem

            if previous_flow_id:
                state_register_mem.set_state(creator_key, StateKey.FLOW_ID, previous_flow_id)
            else:
                state_register_mem.delete_state(creator_key, StateKey.FLOW_ID)

    # Deterministic handoff <-> evidence reconciliation. A claim that a
    # verification command passed while the ledger records FAIL is a hard
    # contradiction; a claim with no matching row is only a warning (command
    # spellings differ), preserving "no evidence = pass" for silent children.
    from agent.tools.subagent.registry.queries import get_run_for_step

    from ..evidence_collector import (
        find_matching_evidence,
        verification_claims_from_handoff,
    )

    claims: list[str] = []
    flow_id_for_runs = str(flow.get("flow_id") or "")
    for step in steps:
        child_key = str(step.get("child_session_key") or "")
        run = (
            get_run_for_step(
                flow_id=flow_id_for_runs,
                step_id=str(step.get("step_id") or "") or None,
                child_session_key=child_key,
            )
            if child_key
            else None
        )
        handoff = run.completion.handoff if run is not None else None
        claims.extend(verification_claims_from_handoff(handoff))
    contradictions: list[str] = []
    unverified: list[str] = []
    for claim in claims:
        matched = find_matching_evidence(claim, evidence_rows)
        if matched is None:
            unverified.append(claim)
        elif str(matched.get("status") or "") == "failed":
            contradictions.append(
                f"handoff claims '{claim}' passed but evidence shows FAIL: "
                f"`{matched.get('command') or ''}`"
            )
    if unverified:
        logger.warning("TaskFlow finish: unverified handoff claims: {}", unverified)
    if contradictions:
        return _EvidenceReconciliationOutcome(
            error=(
                "Error: Finish gate rejected: handoff contradicts evidence:\n"
                + "\n".join(contradictions)
            )
        )

    if not evidence or evidence_state is None:
        return _EvidenceReconciliationOutcome()
    if evidence_state.has_failure:
        return _EvidenceReconciliationOutcome(
            error=f"Error: Finish gate rejected: failing verification evidence:\n{evidence}"
        )
    if evidence_state.has_broken:
        return _EvidenceReconciliationOutcome(
            error=(
                "Error: Finish gate rejected: confirmed regression (a re-verified "
                f"command now fails):\n{evidence}\nFix the regression or revert the change "
                "that broke it, then re-run verification."
            )
        )
    if evidence_state.has_stale and not evidence_state.has_fresh_pass:
        return _EvidenceReconciliationOutcome(
            error=(
                "Error: Finish gate rejected: stale evidence (code changed since last "
                f"verification):\n{evidence}\nRe-run verification commands before finishing."
            )
        )

    # Phase 2 — the absorbed Gate E goal judgment, now grounded in Phase 1's
    # ledger reconciliation instead of judging step results in a vacuum.
    phase1_lines = [
        "## Fact-Check Results (Phase 1)",
        f"- Evidence rows: {len(evidence_rows)}",
        f"- Handoff verification claims checked: {len(claims)}",
        f"- Verified contradictions: {len(contradictions)}",
        f"- Unverified claims (advisory): {len(unverified)}",
    ]
    if evidence:
        phase1_lines.append(f"- Ledger summary:\n{evidence}")
    if evidence_state.has_stale and evidence_state.has_fresh_pass:
        phase1_lines.append(
            "- Note: historical stale rows are superseded by the flow's fresh passing verification."
        )
    for contradiction in contradictions[:3]:
        phase1_lines.append(f"  - contradiction: {contradiction}")
    for claim in unverified[:3]:
        phase1_lines.append(f"  - unverified: {claim}")
    goal_error = await _goal_satisfaction_gate(flow, "\n".join(phase1_lines), session_id=session_id)
    if goal_error is not None:
        return _EvidenceReconciliationOutcome(error=goal_error)
    return _EvidenceReconciliationOutcome()


async def _persist_finish_state(
    flow_id: str, revision: int, session_id: str, state: dict
) -> str | None:
    """Persist a rejected finish's counters; return an Error text on conflict."""
    try:
        await store_sqlite.update_flow(flow_id, revision, session_id=session_id, state=state)
    except FlowConflictError as exc:
        return conflict_error(exc)
    except FlowNotFoundError:
        return not_found_error(flow_id)
    return None


async def _auto_fail_finish(
    flow_id: str,
    revision: int,
    session_id: str,
    state: dict,
    *,
    reason: str,
    terminal_reason: str,
) -> str:
    """Terminal failure for a finish loop that exhausted one independent budget.

    Still-running children are recorded as detached (``taskflow_summary``
    surfaces them) and then killed when ``TASKFLOW_INFRA["auto_kill_on_detach"]``
    is on: a failed flow can never collect their results, so leaving them alive
    only burns lane slots. The flow becomes failed so the LLM cannot keep
    spending finish calls on it.
    """
    state["failure_reason"] = reason
    detached = detached_child_keys(list(state.get("steps") or []))
    if detached:
        state["detached_child_session_keys"] = detached
    for step in state.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if step_status(step) in (
            StepStatus.DONE.value,
            StepStatus.FAILED.value,
            StepStatus.SKIPPED.value,
            StepStatus.CANCELLED.value,
        ):
            continue
        step["status"] = str(StepStatus.FAILED)
        step["fail_reason"] = reason
    try:
        updated = await store_sqlite.update_flow(
            flow_id,
            revision,
            session_id=session_id,
            state=state,
            wait=None,
            status=TaskFlowStatus.FAILED.value,
            terminal_reason=terminal_reason,
        )
    except FlowConflictError as exc:
        return conflict_error(exc)
    except FlowNotFoundError:
        return not_found_error(flow_id)
    from ._shared import notify_flow_todos_cancelled

    await notify_flow_todos_cancelled(session_id, flow_id)
    await _kill_detached_children(detached)
    await push_taskflow_progress(session_id)
    return (
        f"TaskFlow auto-failed: flow_id={flow_id}, revision={updated['expected_revision']}, "
        f"reason={terminal_reason}. Use taskflow(action='create', resumed_from='{flow_id}') to fork a "
        "fresh plan, or taskflow_inspect(action='summary') to inspect. Children still running are recorded "
        "as detached, not killed."
    )


async def _kill_detached_children(child_session_keys: list[str]) -> None:
    """Kill the children a failed flow left running (fail-open, per child).

    The flow is already terminal here, so a kill problem must never turn the
    failure answer into an error: an unknown key (a child already cleaned up) or
    a refused control check is skipped and logged.
    """
    if not child_session_keys or not TASKFLOW_INFRA["auto_kill_on_detach"]:
        return
    from agent.tools.subagent.control.kill import kill_subagent_run_with_cascade
    from agent.tools.subagent.registry.queries import get_run_by_child_session_key

    for key in child_session_keys:
        try:
            run = get_run_by_child_session_key(key)
            if run is None:
                continue
            await kill_subagent_run_with_cascade(run.run_id, reason="taskflow_detached")
        except Exception:
            logger.warning("taskflow: failed to kill detached child {}", key, exc_info=True)


@tool("taskflow_finish")
async def taskflow_finish(
    flow_id: str,
    summary: str = "",
    expected_revision: int | None = None,
    session_id: SessionId = "",
) -> str:
    """Mark the flow as done; terminal, no further mutations are accepted.

    Records the summary in the flow state. Pass expected_revision to fail fast
    on concurrent writers. Finishing requires every step to be done or blocked
    (blocked steps reject) and no failing/stale flow evidence.
    """
    flow_id = (flow_id or "").strip()
    if not flow_id:
        return "Error: flow_id is required"

    flow = await store_sqlite.get_flow(flow_id, session_id)
    if flow is None:
        return not_found_error(flow_id)
    if is_terminal(flow["status"]):
        return terminal_error(flow_id, flow["status"])

    revision = (
        int(expected_revision) if expected_revision is not None else flow["expected_revision"]
    )

    state = dict(flow["state"])
    steps = list(state.get("steps") or [])
    nudge_max = int(TASKFLOW_INFRA["finish_nudge_max"])
    failure_limit = int(TASKFLOW_INFRA["finish_failure_limit"])
    protocol_limit = int(TASKFLOW_INFRA["finish_protocol_violation_limit"])

    async def _reject(message: str, *, gate: str = "taskflow_finish") -> str:
        """Count one real finish failure; auto-fail at the independent limit."""
        count = int(state.get("consecutive_failures") or 0) + 1
        state["consecutive_failures"] = count
        from agent.trajectory_events import record_gate_event

        record_gate_event(
            session_id,
            gate,
            False,
            message,
            flow_id=flow_id,
            consecutive_failures=count,
        )
        if failure_limit > 0 and count >= failure_limit:
            return await _auto_fail_finish(
                flow_id,
                revision,
                session_id,
                state,
                reason=f"finish gates rejected {count} consecutive time(s): {message}",
                terminal_reason="finish_gates_exhausted",
            )
        error = await _persist_finish_state(flow_id, revision, session_id, state)
        if error is not None:
            return error
        suffix = f" (finish rejection {count}/{failure_limit})" if failure_limit > 0 else ""
        return (
            f"{message}{suffix} Files are unchanged; to discard this flow's work, call "
            f"taskflow(action='cancel', flow_id='{flow_id}', rollback_files=true)."
        )

    # ``dag_completeness`` — no step may still be ready or dispatched.
    # Failed/skipped/cancelled are NOT "pending work": ``unresolved_steps``
    # reports them with their recorded reason (they need a decision, not a wait).
    pending = [step for step in steps if step_status(step) in _PENDING_STATUSES]
    if pending:
        undispatched = [
            step
            for step in pending
            if step_status(step) == StepStatus.READY.value and not step.get("child_session_key")
        ]
        if undispatched:
            # A finish claiming progress while nothing has started is a
            # protocol violation; it has its own streak and does not consume
            # the nudge/failure budgets.
            streak = int(state.get("protocol_violation_streak") or 0) + 1
            state["protocol_violation_streak"] = streak
            if protocol_limit > 0 and streak >= protocol_limit:
                return await _auto_fail_finish(
                    flow_id,
                    revision,
                    session_id,
                    state,
                    reason=f"protocol violation streak {streak}: finish called before "
                    "any pending step was dispatched",
                    terminal_reason="protocol_violation_exhausted",
                )
            error = await _persist_finish_state(flow_id, revision, session_id, state)
            if error is not None:
                return error
            from agent.trajectory_events import record_gate_event

            record_gate_event(
                session_id,
                "dag_completeness",
                False,
                f"{len(undispatched)} step(s) have not started (protocol violation "
                f"{streak}/{protocol_limit or '∞'})",
                flow_id=flow_id,
                protocol_violation_streak=streak,
            )
            return (
                f"Error: Cannot finish: {len(undispatched)} step(s) have not started: "
                f"{[step.get('step_id') for step in undispatched]}. Dispatch them first "
                f"(protocol violation {streak}/{protocol_limit or '∞'})."
            )

        # A gentle reminder for dispatched work: it does not consume the
        # real-failure budget until the nudge allowance is exhausted.
        nudge = int(state.get("finish_nudge_count") or 0) + 1
        state["finish_nudge_count"] = nudge
        if nudge <= nudge_max:
            error = await _persist_finish_state(flow_id, revision, session_id, state)
            if error is not None:
                return error
            return (
                f"Error: Cannot finish: {len(pending)} step(s) not done/blocked: "
                f"{[step.get('step_id') for step in pending]}. Call "
                f"taskflow(action='wait_all') to wait for the whole flow to stop; if a "
                f"settled child still shows step_status=dispatched, call "
                f"taskflow(action='resume') for it (nudge {nudge}/{nudge_max})."
            )
        return await _reject(
            f"Error: Cannot finish: {len(pending)} step(s) not done/blocked: "
            f"{[step.get('step_id') for step in pending]}",
            gate="dag_completeness",
        )

    # ``unresolved_steps`` — an unresolved step (blocked / failed / skipped /
    # cancelled) needs a decision, not a completion record. ``failed`` must never be
    # finished over: its dependents are still blocked and the work is not done.
    blocked = [step for step in steps if step_status(step) == StepStatus.BLOCKED.value]
    failed = [
        step
        for step in steps
        if step_status(step)
        in (StepStatus.FAILED.value, StepStatus.SKIPPED.value, StepStatus.CANCELLED.value)
    ]
    if failed:
        details = [
            f"{step.get('step_id')}={step_status(step)}"
            f"({step.get('fail_reason') or step.get('skip_reason') or 'no reason recorded'})"
            for step in failed
        ]
        return await _reject(
            f"Error: Cannot finish: {len(failed)} step(s) unresolved: {details}. "
            "Resume a failed step with a corrected result (or replan/update_steps to "
            "reopen it), or cancel the flow.",
            gate="unresolved_steps",
        )
    if blocked:
        return await _reject(
            f"Error: Cannot finish: {len(blocked)} step(s) are blocked: "
            f"{[step.get('block_reason', 'unknown') for step in blocked]}",
            gate="unresolved_steps",
        )

    # ``evidence_reconciliation`` — the two-phase gate. Phase 1 reconciles the
    # ledger; Phase 2 (the absorbed goal judge) runs inside it, grounded in
    # Phase 1's facts. An unreadable ledger is recorded on the flow and rejects;
    # a merely empty one passes (nothing contradicted the completion).
    evidence_outcome = await _evidence_reconciliation_gate(flow, steps, session_id=session_id)
    if evidence_outcome.unavailable:
        state["evidence_unavailable"] = evidence_outcome.unavailable
    else:
        state.pop("evidence_unavailable", None)
    if evidence_outcome.error is not None:
        return await _reject(evidence_outcome.error, gate="evidence_reconciliation")
    if summary:
        state["summary"] = summary

    try:
        updated = await store_sqlite.update_flow(
            flow_id,
            revision,
            session_id=session_id,
            state=state,
            wait=None,
            status=TaskFlowStatus.DONE.value,
            terminal_reason="completed",
        )
    except FlowConflictError as exc:
        return conflict_error(exc)
    except FlowNotFoundError:
        return not_found_error(flow_id)

    from ._shared import notify_flow_todos_completed

    await notify_flow_todos_completed(session_id, flow_id)
    await push_taskflow_progress(session_id)
    from agent.trajectory_events import record_gate_event

    record_gate_event(session_id, "taskflow_finish", True, "finished", flow_id=flow_id)
    return (
        f"TaskFlow finished: flow_id={flow_id}, revision={updated['expected_revision']}, "
        f"status={updated['status']}"
    )
