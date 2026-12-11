"""VERIFY todo Phase 1 — system-computed handoff ↔ evidence-ledger reconciliation.

The SYSTEM verify todo is the todolist-level counterpart of TaskFlow's Gate C.
Before a reviewer's acceptance verdict may close the plan, Phase 1 reconciles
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
affected todos; advisory results (unverified claims) are surfaced to the
reviewer as grounded context. The evidence ledger is a fact source here and is
never deleted by this module.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from agent.tools.pub_base.evidence_ledger import EvidenceLedger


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
    return result


def format_verify_checks_for_prompt(checks: dict[str, Any]) -> str:
    """Render Phase 1 results as the fact-check section of the reviewer brief."""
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


__all__ = ["compute_verify_checks", "format_verify_checks_for_prompt"]
