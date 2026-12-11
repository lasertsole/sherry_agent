"""VERIFY todo Phase 1 — handoff ↔ evidence-ledger reconciliation.

Phase 1 is the todolist-level counterpart of Gate C: executor handoff
verification claims are checked against the evidence ledger BEFORE a reviewer's
acceptance verdict may close the plan. A verified contradiction rejects the
verify-completion barrier; advisory results are rendered for the reviewer.
"""

from __future__ import annotations

import pytest

from agent.tools.todolist import verify_gate

pytestmark = [pytest.mark.unit]


def _work_todo(todo_id: str, subagent_id: str = "") -> dict:
    return {
        "todo_id": todo_id,
        "content": f"work {todo_id}",
        "status": "completed",
        "subagent_id": subagent_id,
    }


def _verify_todo() -> dict:
    return {
        "todo_id": "99",
        "content": "[VERIFY] acceptance",
        "status": "pending",
        "metadata": {"kind": "verify"},
    }


class TestComputeVerifyChecks:
    def test_no_executors_yields_no_claims_and_no_failures(self, monkeypatch):
        monkeypatch.setattr(
            "agent.tools.subagent.registry.get_run_by_child_session_key", lambda _k: None
        )
        checks = verify_gate.compute_verify_checks("sess", [_work_todo("1"), _verify_todo()])

        assert checks["executor_keys"] == []
        assert checks["claims"] == []
        assert checks["hard_failures"] == []

    def test_claim_matching_a_failed_ledger_row_is_a_hard_failure(self, monkeypatch):
        handoff = {"success_steps": ["ran pytest -q"]}
        run = type("R", (), {"completion": type("C", (), {"handoff": handoff})()})()
        monkeypatch.setattr(
            "agent.tools.subagent.registry.get_run_by_child_session_key", lambda _k: run
        )
        rows = {"child-a": [{"kind": "test", "command": "pytest -q", "status": "failed"}]}
        monkeypatch.setattr(verify_gate.EvidenceLedger, "read_for_keys", lambda _keys: rows)

        checks = verify_gate.compute_verify_checks("sess", [_work_todo("1", "child-a")])

        assert checks["claims"]
        assert any("evidence shows FAIL" in f for f in checks["hard_failures"])

    def test_passing_ledger_row_yields_no_hard_failure(self, monkeypatch):
        handoff = {"success_steps": ["ran pytest -q"]}
        run = type("R", (), {"completion": type("C", (), {"handoff": handoff})()})()
        monkeypatch.setattr(
            "agent.tools.subagent.registry.get_run_by_child_session_key", lambda _k: run
        )
        rows = {"child-a": [{"kind": "test", "command": "pytest -q", "status": "passed"}]}
        monkeypatch.setattr(verify_gate.EvidenceLedger, "read_for_keys", lambda _keys: rows)

        checks = verify_gate.compute_verify_checks("sess", [_work_todo("1", "child-a")])

        assert checks["hard_failures"] == []

    def test_unverified_claim_is_advisory(self, monkeypatch):
        handoff = {"success_steps": ["fetched https://example.com/data"]}
        run = type("R", (), {"completion": type("C", (), {"handoff": handoff})()})()
        monkeypatch.setattr(
            "agent.tools.subagent.registry.get_run_by_child_session_key", lambda _k: run
        )
        monkeypatch.setattr(verify_gate.EvidenceLedger, "read_for_keys", lambda _keys: {})

        checks = verify_gate.compute_verify_checks("sess", [_work_todo("1", "child-a")])

        assert checks["hard_failures"] == []

    def test_ledger_read_error_is_advisory_not_a_hard_failure(self, monkeypatch):
        def _boom(_keys):
            raise RuntimeError("ledger down")

        monkeypatch.setattr(verify_gate.EvidenceLedger, "read_for_keys", _boom)
        checks = verify_gate.compute_verify_checks("sess", [_work_todo("1", "child-a")])

        assert checks["hard_failures"] == []


class TestFormatForPrompt:
    def test_renders_hard_failures_and_unverified(self):
        checks = {
            "executor_keys": ["child-a"],
            "claims": ["ran pytest -q"],
            "evidence_rows": 1,
            "hard_failures": ["executor claims X passed but evidence shows FAIL"],
            "unverified": ["fetched data"],
        }
        text = verify_gate.format_verify_checks_for_prompt(checks)

        assert "Fact-Check Results (Phase 1" in text
        assert "Hard contradictions: 1" in text
        assert "FAIL:" in text
        assert "unverified:" in text
