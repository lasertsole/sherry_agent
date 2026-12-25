"""VERIFY todo gates — deterministic Phase 1 plus an optional Phase 2 light fork.

The SYSTEM verify todo is the todolist-level counterpart of TaskFlow's Gate C.
Before the caller's self-verification may close the plan, Phase 1 reconciles
what each executor claimed in its handoff against the evidence ledger (the same
facts Gate C uses at flow level):

* every work todo with a linked executor contributes its handoff verification
  claims;
* each claim is matched to a ledger row (``find_matching_evidence``); a claim
  that says "passed" while the ledger records FAIL is a hard contradiction;
* failing ``[broken]`` / ``[stale]`` ledger rows for an executor are hard
  failures too.

Phase 1 is computed synchronously (no subagent spawn) at the verify-completion
barrier. Hard failures reject completion so the model must re-open and fix the
affected todos; advisory results (unverified claims) are surfaced to the caller
as grounded context. The evidence ledger is a fact source here and is never
deleted by this module.

When shadow-git reports changed paths, Phase 2 additionally runs the same
read-only ``fork_agent(mode="light")`` face Gate C uses. That fork is an
upgrade layer, not a safety gate: an error, an ambiguous verdict, or an empty
answer fails open, while an explicit FAIL reopens the named todos.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from loguru import logger

from config.features import TODOLIST_INFRA
from agent.tools.pub_base.evidence_ledger import EvidenceLedger


#: Max characters for each JSON blob embedded in the Phase 2 verification prompt.
_VERIFY_JSON_MAX_CHARS = 8000

_VERIFY_FORK_FALLBACK_SYSTEM_PROMPT = (
    "You verify whether a completed todo plan actually delivered the work it claims. "
    "Use the available read-only tools to inspect the changed files and rerun focused "
    "verification before answering. Treat Phase 1 fact-check results as ground truth: "
    "a verified contradiction is decisive, while advisory warnings are context. "
    "Prefer one JSON object: "
    '{"verdict":"PASS"|"FAIL","reason":"<one sentence>",'
    '"failed_todos":["todo-id"]}. '
    "A legacy one-line answer — 'VERIFY_PASS: <reason>' or "
    "'VERIFY_FAIL: <what is missing>' — is also accepted."
)

#: Appended to the caller's cached system prompt, mirroring Gate C Phase 2.
_VERIFY_FORK_APPENDIX = (
    "\n\nVERIFY todo Phase 2 verification: "
    "When asked whether completed todos satisfy the plan, use the available "
    "read-only tools to check the claims against the listed changed files before "
    "answering. Treat Phase 1 facts as ground truth. Prefer one JSON object: "
    '{"verdict":"PASS"|"FAIL","reason":"<one sentence>",'
    '"failed_todos":["todo-id"]}. '
    "A legacy one-line answer — 'VERIFY_PASS: <reason>' or "
    "'VERIFY_FAIL: <what is missing>' — is also accepted. Do not invent "
    "requirements beyond the todos and the caller's stated intent."
)


def _executor_keys(todos: list[dict]) -> list[str]:
    """Child session keys of work todos that carry a linked executor run."""
    from .service import is_verify_todo

    keys: list[str] = []
    for todo in todos:
        if is_verify_todo(todo):
            continue
        key = str(todo.get("subagent_id") or "").strip()
        if key:
            keys.append(key)
    return list(dict.fromkeys(keys))


def compute_verify_checks(session_id: str, todos: list[dict]) -> dict[str, Any]:
    """Gate C-equivalent Phase 1 for the SYSTEM verify todo.

    Returns a dict with ``hard_failures`` (list[str]), ``unverified``
    (list[str]), ``claims`` (list[str]), ``executor_keys`` and ``summary``.
    All reads are best-effort: a registry/ledger failure is advisory, never a
    hard failure — infrastructure must not pin a plan open.
    """
    from agent.tools.taskflow.evidence_collector import (
        find_matching_evidence,
        verification_claims_from_handoff,
    )

    keys = _executor_keys(todos)
    claims: list[str] = []
    hard_failures: list[str] = []
    unverified: list[str] = []
    rows: list[dict] = []

    if keys:
        try:
            rows = [
                row for key in keys for row in (EvidenceLedger.read_for_keys(keys).get(key) or [])
            ]
        except Exception as exc:  # noqa: BLE001 - advisory, never block
            logger.warning("VERIFY Phase 1: ledger read failed (advisory): {}", exc)
        try:
            from agent.tools.subagent.registry import get_run_by_child_session_key

            for key in keys:
                run = get_run_by_child_session_key(key)
                handoff = run.completion.handoff if run is not None else None
                if handoff is not None:
                    claims.extend(verification_claims_from_handoff(handoff))
        except Exception as exc:  # noqa: BLE001 - advisory, never block
            logger.warning("VERIFY Phase 1: handoff read failed (advisory): {}", exc)
        claims = list(dict.fromkeys(claims))

        for claim in claims:
            try:
                matched = find_matching_evidence(claim, rows)
            except Exception:  # noqa: BLE001 - advisory
                matched = None
            if matched is None:
                unverified.append(claim)
            elif str(matched.get("status") or "") == "failed":
                hard_failures.append(
                    f"executor claims '{claim}' passed but evidence shows FAIL: "
                    f"`{matched.get('command') or ''}`"
                )

        # Failing/broken/stale evidence recorded by an executor is a contradiction
        # with a clean acceptance verdict.
        for row in rows:
            if row.get("event"):
                continue
            status = str(row.get("status") or "")
            command = str(row.get("command") or "")
            if status == "failed" and command:
                marker = f"verification evidence FAILED: `{command}`"
                if marker not in hard_failures:
                    hard_failures.append(marker)

    result = {
        "executor_keys": keys,
        "claims": claims,
        "hard_failures": hard_failures,
        "unverified": unverified,
        "evidence_rows": len(rows),
    }
    result["summary"] = format_verify_checks_for_prompt(result)
    try:
        from agent.trajectory_events import record_gate_event

        record_gate_event(
            session_id,
            "verify_phase1",
            not result["hard_failures"],
            result["hard_failures"][0] if result["hard_failures"] else "phase 1 clean",
            hard_failures=len(result["hard_failures"]),
            unverified=len(result["unverified"]),
            claims=len(result["claims"]),
            evidence_rows=result["evidence_rows"],
        )
    except Exception:  # noqa: BLE001 - telemetry only
        logger.debug("VERIFY Phase 1: gate event failed", exc_info=True)
    return result


def format_verify_checks_for_prompt(checks: dict[str, Any]) -> str:
    """Render Phase 1 results as the fact-check section of the verify context."""
    lines = [
        "## Fact-Check Results (Phase 1, system-computed)",
        f"- Executor handoffs checked: {len(checks.get('executor_keys') or [])}",
        f"- Verification claims reconciled: {len(checks.get('claims') or [])}",
        f"- Evidence rows consulted: {checks.get('evidence_rows', 0)}",
        f"- Hard contradictions: {len(checks.get('hard_failures') or [])}",
        f"- Unverified claims (advisory): {len(checks.get('unverified') or [])}",
    ]
    for failure in (checks.get("hard_failures") or [])[:5]:
        lines.append(f"  - FAIL: {failure}")
    for claim in (checks.get("unverified") or [])[:5]:
        lines.append(f"  - unverified: {claim}")
    lines.append("Weigh these verified facts in your acceptance report.")
    return "\n".join(lines)


def _resolve_verify_system_prompt(session_id: str) -> str:
    """Reuse the caller's cached prompt, with a fixed verification appendix."""
    try:
        from agent.middlewares.system_prompt.core import _get_and_reload_system_prompt

        caller_prompt = str(_get_and_reload_system_prompt(session_id) or "").strip()
    except Exception as exc:  # noqa: BLE001 - prompt lookup is best-effort
        logger.debug("VERIFY fork: caller system prompt unavailable: {}", exc)
        return _VERIFY_FORK_FALLBACK_SYSTEM_PROMPT
    if not caller_prompt:
        return _VERIFY_FORK_FALLBACK_SYSTEM_PROMPT
    return f"{caller_prompt}{_VERIFY_FORK_APPENDIX}"


def _parse_verify_verdict(raw: str) -> dict[str, Any]:
    """Parse a VERIFY fork answer into ``verdict`` / ``failed`` / ``reason``.

    An explicit FAIL is the only rejection. PASS, an ambiguous answer, and an
    empty answer all fail open — Phase 1 remains the deterministic safety gate.
    """
    text = str(raw or "").strip()
    if not text:
        return {
            "verdict": "PASS",
            "failed": [],
            "reason": "no result (fail-open)",
        }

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
        failed = data.get("failed_todos")
        if failed is None:
            failed = data.get("failed")
        if failed is None:
            failed = data.get("failed_steps")
        if not isinstance(failed, list | tuple):
            failed = [failed]
        ids = [str(item).strip() for item in failed if str(item).strip()]
        if verdict in {"FAIL", "VERIFY_FAIL", "UNVERIFIED", "GOAL_NOT_MET", "NOT_MET"}:
            return {
                "verdict": "FAIL",
                "failed": ids,
                "reason": reason or "no reason given",
            }
        if verdict in {"PASS", "VERIFY_PASS", "VERIFIED", "GOAL_MET", "MET"}:
            return {"verdict": "PASS", "failed": [], "reason": reason}
        return {
            "verdict": "PASS",
            "failed": [],
            "reason": "unrecognized verdict (fail-open)",
        }

    upper = text.upper()
    failure_markers = ("VERIFY_FAIL:", "UNVERIFIED:", "GOAL_NOT_MET:", "NOT_MET:")
    pass_markers = ("VERIFY_PASS:", "VERIFIED:", "GOAL_MET:", "PASS:")
    for marker in failure_markers:
        if marker in upper:
            reason = text.split(":", 1)[1].strip() if ":" in text else text
            return {"verdict": "FAIL", "failed": [], "reason": reason or marker}
    for marker in pass_markers:
        if marker in upper:
            reason = text.split(":", 1)[1].strip() if ":" in text else text
            return {"verdict": "PASS", "failed": [], "reason": reason}
    if "FAIL" in upper:
        return {"verdict": "FAIL", "failed": [], "reason": text[:300]}
    if "PASS" in upper:
        return {"verdict": "PASS", "failed": [], "reason": text[:300]}
    return {"verdict": "PASS", "failed": [], "reason": "unparseable (fail-open)"}


def _work_todo_brief(todos: list[dict]) -> list[dict[str, Any]]:
    """Model-facing work-item summary; the system-owned verify row is omitted."""
    from .service import is_verify_todo

    return [
        {key: todo[key] for key in ("todo_id", "content", "status", "notes") if key in todo}
        for todo in todos
        if not is_verify_todo(todo)
    ]


async def _fork_verify_todos(
    session_id: str,
    todos: list[dict],
    phase1: dict[str, Any],
    changed_paths: list[str],
) -> dict[str, Any]:
    """Read-only light fork over the completed work todos.

    This reuses Gate C Phase 2's tool face, sandbox, and verdict contract; only
    the trigger (shadow-git changes) and the budget (todo-scale) differ.
    """
    from agent.fork import ForkToolGate, fork_agent
    from agent.tools.taskflow.tools.taskflow_finish import (
        _GATE_C_PHASE2_TOOL_NAMES,
        _gate_c_phase2_tool_face,
    )
    from models import build_taskflow_llm  # pyright: ignore[reportAttributeAccessIssue]

    work = _work_todo_brief(todos)
    claims = list(phase1.get("claims") or [])
    fact_section = phase1.get("summary") or format_verify_checks_for_prompt(phase1)
    path_lines = "\n".join(f"- {path}" for path in changed_paths[:100])

    task = (
        "## Verification Task\n"
        "You are a read-only verification fork of the agent that executed this "
        "todolist. Decide whether the completed work actually satisfies every "
        "work todo, using the available tools rather than trusting the text.\n\n"
        "Work todos:\n"
        f"{json.dumps(work, ensure_ascii=False, indent=2)[:_VERIFY_JSON_MAX_CHARS]}\n\n"
        "Executor handoffs (success steps):\n"
        f"{json.dumps(claims, ensure_ascii=False, indent=2)[:_VERIFY_JSON_MAX_CHARS]}\n\n"
        f"{fact_section}\n\n"
        "Changed paths reported by shadow git:\n"
        f"{path_lines}\n\n"
        "## Verification Steps\n"
        "1. Inspect the changed paths with read-only tools.\n"
        "2. Re-run the project's focused verification commands when available.\n"
        "3. Compare the evidence against each work todo and the Phase 1 facts.\n\n"
        "Prefer one JSON object: "
        '{"verdict":"PASS"|"FAIL","reason":"<one sentence>",'
        '"failed_todos":["todo-id"]}. '
        "A one-line 'VERIFY_PASS: <reason>' / 'VERIFY_FAIL: <what is missing>' "
        "answer is also accepted. Name only the todo ids you can show are broken."
    )

    try:
        result = await fork_agent(
            mode="light",
            session_id=session_id,
            system_prompt=_resolve_verify_system_prompt(session_id),
            task=task,
            model=build_taskflow_llm(temperature=0),
            tools=_gate_c_phase2_tool_face(),
            tool_gate=ForkToolGate(allowed_tool_names=set(_GATE_C_PHASE2_TOOL_NAMES)),
            max_iterations=max(1, int(TODOLIST_INFRA["verify_fork_max_turns"])),
            lane="background_review",
            sandbox=True,
        )
        raw = str(result.result_text or "").strip()
    except Exception as exc:  # noqa: BLE001 - fail-open boundary of Phase 2
        logger.warning("VERIFY todo fork failed (fail-open): {}", exc)
        from agent.trajectory_events import record_gate_event

        record_gate_event(
            session_id,
            "verify_phase2",
            True,
            f"fork error (fail-open): {exc}",
            fail_open=True,
        )
        return {
            "verdict": "PASS",
            "failed": [],
            "reason": f"fork error (fail-open): {exc}",
        }

    verdict = _parse_verify_verdict(raw)
    from agent.trajectory_events import record_gate_event

    record_gate_event(
        session_id,
        "verify_phase2",
        verdict.get("verdict") == "PASS",
        str(verdict.get("reason") or ""),
        failed_todos=len(verdict.get("failed") or []),
        changed_paths=len(changed_paths),
    )
    return verdict


async def maybe_force_verification(
    session_id: str,
    todos: list[dict],
    phase1: dict[str, Any],
) -> dict[str, Any] | None:
    """Return a forced VERIFY verdict when shadow git reports file changes.

    ``None`` means "no code-level intervention": the plan has no project root,
    shadow git is unavailable, or no paths changed. In that case the existing
    main-agent self-verification directive remains in force.
    """
    if phase1.get("hard_failures"):
        try:
            from agent.trajectory_events import record_gate_event

            record_gate_event(
                session_id,
                "verify_phase2",
                False,
                "Phase 1 hard failure (fork skipped)",
            )
        except Exception:  # noqa: BLE001 - telemetry only
            logger.debug("VERIFY Phase 2: gate event failed", exc_info=True)
        return {
            "verdict": "FAIL",
            "failed": [],
            "reason": "Phase 1 hard failure (fork skipped)",
        }
    if not session_id:
        return None

    from agent.tools.pub_base.path_utils import session_workspace_root
    from agent.tools.pub_base.shadow_git import dirty_paths

    project_root = session_workspace_root(session_id)
    if project_root is None:
        return None
    try:
        changed_paths = dirty_paths(Path(project_root))
    except Exception as exc:  # noqa: BLE001 - shadow git is advisory here
        logger.warning("VERIFY todo: shadow-git dirty check failed (fail-open): {}", exc)
        return None
    if not changed_paths:
        return None

    logger.info(
        "VERIFY todo: {} shadow-git path(s) changed; forcing light fork",
        len(changed_paths),
    )
    return await _fork_verify_todos(session_id, todos, phase1, changed_paths)


async def on_verify_todo_triggered(
    session_id: str,
    todos: list[dict],
    phase1: dict[str, Any],
) -> dict[str, Any] | None:
    """Service-facing alias for the forced Phase 2 decision."""
    return await maybe_force_verification(session_id, todos, phase1)


__all__ = [
    "compute_verify_checks",
    "format_verify_checks_for_prompt",
    "maybe_force_verification",
    "on_verify_todo_triggered",
]
