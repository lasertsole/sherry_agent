"""VERIFY todo Phase 1 — handoff ↔ evidence-ledger reconciliation.

Phase 1 is the todolist-level counterpart of Gate C: executor handoff
verification claims are checked against the evidence ledger BEFORE the caller's
acceptance verdict may close the plan. A verified contradiction rejects the
verify-completion barrier; advisory results are rendered for the caller.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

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


class TestForcedVerifyFork:
    @staticmethod
    def _stub_fork(monkeypatch: pytest.MonkeyPatch, result_text: str) -> list[dict]:
        calls: list[dict] = []

        async def _fake_fork(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(result_text=result_text)

        monkeypatch.setattr("agent.fork.fork_agent", _fake_fork)
        monkeypatch.setattr("models.build_taskflow_llm", lambda *_a, **_k: object())
        monkeypatch.setattr(
            "agent.middlewares.system_prompt.core._get_and_reload_system_prompt",
            lambda _sid: "cached caller prompt",
        )
        return calls

    @staticmethod
    def _shadow(monkeypatch: pytest.MonkeyPatch, paths: list[str] | None) -> None:
        monkeypatch.setattr(
            "agent.tools.pub_base.path_utils.session_workspace_root",
            lambda sid: Path("/repo") if sid else None,
        )

        def _dirty(_root, **_kwargs):
            if paths is None:
                raise RuntimeError("no shadow git here")
            return list(paths)

        monkeypatch.setattr("agent.tools.pub_base.shadow_git.dirty_paths", _dirty)

    @pytest.mark.asyncio
    async def test_no_changed_paths_stays_at_prompt_level(self, monkeypatch):
        calls = self._stub_fork(monkeypatch, '{"verdict":"PASS"}')
        self._shadow(monkeypatch, [])

        result = await verify_gate.on_verify_todo_triggered(
            "sess", [_work_todo("1"), _verify_todo()], {"claims": [], "hard_failures": []}
        )

        assert result is None
        assert calls == []

    @pytest.mark.asyncio
    async def test_no_project_root_fails_open(self, monkeypatch):
        calls = self._stub_fork(monkeypatch, '{"verdict":"FAIL"}')
        monkeypatch.setattr(
            "agent.tools.pub_base.path_utils.session_workspace_root", lambda _sid: None
        )

        result = await verify_gate.maybe_force_verification(
            "sess", [_work_todo("1")], {"claims": [], "hard_failures": []}
        )

        assert result is None
        assert calls == []

    @pytest.mark.asyncio
    async def test_phase1_hard_failure_skips_shadow_check(self, monkeypatch):
        calls = self._stub_fork(monkeypatch, '{"verdict":"PASS"}')
        self._shadow(monkeypatch, None)  # would raise if consulted

        result = await verify_gate.maybe_force_verification(
            "sess",
            [_work_todo("1")],
            {"claims": [], "hard_failures": ["ledger says FAIL"]},
        )

        assert result is not None
        assert result["verdict"] == "FAIL"
        assert "fork skipped" in result["reason"]
        assert calls == []

    @pytest.mark.asyncio
    async def test_dirty_paths_force_gate_c_style_read_only_fork(self, monkeypatch):
        calls = self._stub_fork(
            monkeypatch, '{"verdict":"PASS","reason":"checked","failed_todos":[]}'
        )
        self._shadow(monkeypatch, ["agent/foo.py", "tests/test_foo.py"])

        result = await verify_gate.on_verify_todo_triggered(
            "sess",
            [_work_todo("1"), _verify_todo()],
            {
                "claims": ["ran pytest -q"],
                "hard_failures": [],
                "summary": "Fact-Check Results (Phase 1, system-computed)",
            },
        )

        assert result is not None
        assert result["verdict"] == "PASS"
        assert len(calls) == 1
        call = calls[0]
        assert call["mode"] == "light"
        assert call["session_id"] == "sess"
        assert call["max_iterations"] == 30
        assert call["lane"] == "background_review"
        assert call["sandbox"] is True
        assert call["system_prompt"].startswith("cached caller prompt")
        assert "VERIFY todo Phase 2 verification:" in call["system_prompt"]
        assert "write_file" not in call["tool_gate"]._allowed_names
        assert "terminal" in call["tool_gate"]._allowed_names
        assert "agent/foo.py" in call["task"]
        assert "ran pytest -q" in call["task"]

    @pytest.mark.asyncio
    async def test_fork_exception_fails_open(self, monkeypatch):
        async def _boom(**_kwargs):
            raise RuntimeError("fork crashed")

        monkeypatch.setattr("agent.fork.fork_agent", _boom)
        monkeypatch.setattr("models.build_taskflow_llm", lambda *_a, **_k: object())
        self._shadow(monkeypatch, ["agent/foo.py"])

        result = await verify_gate.maybe_force_verification(
            "sess", [_work_todo("1")], {"claims": [], "hard_failures": []}
        )

        assert result is not None
        assert result["verdict"] == "PASS"
        assert "fail-open" in result["reason"]

    def test_json_fail_keeps_failed_todo_ids(self):
        raw = '```json\n{"verdict":"FAIL","reason":"pytest red","failed_todos":["7","work 9"]}\n```'

        result = verify_gate._parse_verify_verdict(raw)

        assert result["verdict"] == "FAIL"
        assert result["failed"] == ["7", "work 9"]
        assert result["reason"] == "pytest red"

    def test_legacy_and_ambiguous_text_contract(self):
        fail = verify_gate._parse_verify_verdict("VERIFY_FAIL: missing migration")
        passed = verify_gate._parse_verify_verdict("GOAL_MET: all claims checked")
        ambiguous = verify_gate._parse_verify_verdict("I think it is probably fine")

        assert fail["verdict"] == "FAIL"
        assert fail["reason"] == "missing migration"
        assert passed["verdict"] == "PASS"
        assert ambiguous["verdict"] == "PASS"
        assert "fail-open" in ambiguous["reason"]
