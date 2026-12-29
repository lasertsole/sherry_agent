"""Tests for the evidence summary collector used by judge prompts."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.tools.pub_base.evidence_ledger import EvidenceLedger
from agent.tools.taskflow import evidence_collector
from agent.tools.taskflow.evidence_collector import (
    _detect_external_writes,
    _extract_branch_keywords,
    _normalize_success_steps,
    _verify_failed_branches,
    collect_evidence_state,
    collect_evidence_summary,
    extract_file_claims,
    extract_source_claims,
    extract_verification_claims,
    find_matching_evidence,
    format_verification_for_prompt,
    verification_claims_from_handoff,
    verify_step_evidence,
)

pytestmark = [pytest.mark.unit]


@pytest.fixture
def ledger_path(tmp_path, monkeypatch):
    path = tmp_path / "evidence.db"
    monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(path))
    return path


def test_returns_none_without_evidence(ledger_path):
    assert collect_evidence_summary(session_key="s1") is None


def test_summarizes_pass_and_fail(ledger_path):
    ledger = EvidenceLedger.for_session("s1")
    ledger.append(kind="test", command="pytest -q", status="passed")
    ledger.append(kind="lint", command="ruff check .", status="failed")

    summary = collect_evidence_summary(session_key="s1")

    assert summary is not None
    assert "[pass] test: `pytest -q`" in summary
    assert "[FAIL] lint: `ruff check .`" in summary


def test_state_ignores_command_text_that_looks_like_a_failure(ledger_path):
    EvidenceLedger.for_session("s1").append(
        kind="test",
        command="pytest -q | rg -n 'Test Files|FAIL'",
        status="passed",
    )

    state = collect_evidence_state(session_key="s1")

    assert state is not None
    assert state.has_failure is False
    assert state.has_stale is False
    assert state.has_broken is False
    assert state.has_fresh_pass is True
    assert not state.is_blocking()


def test_state_treats_stale_rows_as_superseded_by_fresh_pass(ledger_path):
    ledger = EvidenceLedger.for_session("s1")
    ledger.append(kind="test", command="pytest old.py", status="passed")
    ledger.mark_stale_for_path("old.py")
    ledger.append(kind="fresh", command="pytest fresh.py", status="passed")

    state = collect_evidence_state(session_key="s1")

    assert state is not None
    assert state.has_stale is True
    assert state.has_fresh_pass is True
    assert not state.is_blocking()


def test_state_keeps_stale_rows_blocking_without_a_fresh_pass(ledger_path):
    ledger = EvidenceLedger.for_session("s1")
    ledger.append(kind="test", command="pytest old.py", status="passed")
    ledger.mark_stale_for_path("old.py")

    state = collect_evidence_state(session_key="s1")

    assert state is not None
    assert state.has_stale is True
    assert state.has_fresh_pass is False
    assert state.is_blocking()


def test_state_keeps_failed_rows_blocking_even_next_to_a_fresh_pass(ledger_path):
    ledger = EvidenceLedger.for_session("s1")
    ledger.append(kind="test", command="pytest bad.py", status="failed")
    ledger.append(kind="lint", command="ruff check .", status="passed")

    state = collect_evidence_state(session_key="s1")

    assert state is not None
    assert state.has_failure is True
    assert state.is_blocking()


def test_stale_derived_from_later_event(ledger_path):
    ledger = EvidenceLedger.for_session("s1")
    ledger.append(kind="test", command="pytest foo.py", status="passed")
    ledger.mark_stale_for_path("foo.py")

    summary = collect_evidence_summary(session_key="s1")

    assert summary is not None
    assert "[pass] test: `pytest foo.py` [stale]" in summary


def test_stale_event_before_evidence_does_not_apply(ledger_path):
    ledger = EvidenceLedger.for_session("s1")
    ledger.mark_stale_for_path("foo.py")
    ledger.append(kind="test", command="pytest foo.py", status="passed")

    summary = collect_evidence_summary(session_key="s1")

    assert summary is not None
    assert "[stale]" not in summary


def test_stale_event_with_unrelated_path_does_not_apply(ledger_path):
    ledger = EvidenceLedger.for_session("s1")
    ledger.append(kind="test", command="pytest foo.py", status="passed")
    ledger.mark_stale_for_path("bar.py")

    summary = collect_evidence_summary(session_key="s1")

    assert summary is not None
    assert "[stale]" not in summary


def test_session_scope_isolates_evidence(ledger_path):
    EvidenceLedger.for_session("s1").append(kind="test", command="pytest a.py", status="passed")
    EvidenceLedger.for_session("s2").append(kind="lint", command="ruff b.py", status="passed")

    summary = collect_evidence_summary(session_key="s1")

    assert summary is not None
    assert "pytest a.py" in summary
    assert "ruff b.py" not in summary


class TestMultiKeyScope:
    """Session-key aggregation remains available for judge/diagnostic views.

    A TaskFlow finish now reads by flow_id; this multi-key API is still used by
    step judges and callers that hold a set of sessions but no flow context.
    """

    def test_several_keys_are_aggregated(self, ledger_path):
        EvidenceLedger.for_session("child-a").append(
            kind="test", command="pytest a.py", status="passed"
        )
        EvidenceLedger.for_session("child-b").append(
            kind="test", command="pytest b.py", status="failed"
        )

        summary = collect_evidence_summary(session_keys=["child-a", "child-b"])

        assert summary is not None
        assert "pytest a.py" in summary
        assert "pytest b.py" in summary

    def test_unknown_keys_are_skipped_and_all_unknown_is_none(self, ledger_path):
        EvidenceLedger.for_session("child-a").append(
            kind="test", command="pytest a.py", status="passed"
        )

        assert collect_evidence_summary(session_keys=["child-a", "ghost"]) is not None
        assert collect_evidence_summary(session_keys=["ghost", " "]) is None

    def test_staleness_never_crosses_sessions(self, ledger_path):
        """A stale event in one child must not mark another child's row stale."""
        EvidenceLedger.for_session("child-a").append(
            kind="test", command="pytest foo.py", status="passed"
        )
        EvidenceLedger.for_session("child-b").append(
            kind="test", command="pytest foo.py", status="passed"
        )
        EvidenceLedger.for_session("child-b").mark_stale_for_path("foo.py")

        summary = collect_evidence_summary(session_keys=["child-a", "child-b"])

        assert summary is not None
        # Exactly one of the two identical commands is stale (child-b's).
        assert summary.count("pytest foo.py") == 2
        assert summary.count("[stale]") == 1

    def test_one_sql_read_for_all_keys(self, ledger_path, monkeypatch):
        """Keys are aggregated in ONE indexed query, not one read per key."""
        EvidenceLedger.for_session("child-a").append(
            kind="test", command="pytest a.py", status="passed"
        )
        calls: list[list[str]] = []
        real_read_for_keys = EvidenceLedger.read_for_keys.__func__

        def _counting_read_for_keys(cls, keys):
            calls.append(list(keys))
            return real_read_for_keys(cls, keys)

        monkeypatch.setattr(EvidenceLedger, "read_for_keys", classmethod(_counting_read_for_keys))

        assert collect_evidence_summary(session_keys=["child-a", "child-b", "child-c"])

        assert len(calls) == 1
        assert calls[0] == ["child-a", "child-b", "child-c"]


# ---------------------------------------------------------------------------
# Handoff fact-check helpers (CompletionJudge / Gate C)
# ---------------------------------------------------------------------------


class TestHandoffClaimExtraction:
    def test_success_steps_accept_both_text_and_dict_shapes(self):
        raw = [
            "  modified src/app.py  ",
            {
                "step": "apply patch",
                "tool": "terminal",
                "params": "pytest -q",
                "outcome": "passed",
            },
            "",
            None,
        ]

        assert _normalize_success_steps(raw) == [
            "modified src/app.py",
            "apply patch | terminal | pytest -q | passed",
            "None",
        ]

    def test_non_list_input_is_empty(self):
        assert _normalize_success_steps(None) == []
        assert _normalize_success_steps("modified x.py") == []

    def test_read_only_path_mentions_are_not_file_claims(self):
        steps = [
            "Inspected README.md and popular_actions.js",
            "Read scripts/generate-popular-actions/popular_actions.json",
            "Confirmed no popular_actions.js exists",
            "Wrote action_pinning_versions.go",
        ]

        assert extract_file_claims(steps) == ["action_pinning_versions.go"]

    def test_dotted_symbol_is_not_a_file_claim(self):
        assert extract_file_claims(["implemented Metrics.note_suppression"]) == []

    def test_file_verification_and_source_claims(self):
        steps = [
            "modified src/app.py",
            "ran pytest tests/test_app.py",
            "fetched https://example.com/spec from the web",
        ]

        # A verification command's test path is not a claimed file modification.
        assert extract_file_claims(steps) == ["src/app.py"]
        assert extract_verification_claims(steps) == ["ran pytest tests/test_app.py"]
        assert extract_source_claims(steps) == ["https://example.com/spec"]

    def test_verification_claims_from_handoff_are_normalised(self):
        handoff = {
            "success_steps": [
                "read the file",
                {"step": "check", "tool": "terminal", "params": "ruff check ."},
            ]
        }

        claims = verification_claims_from_handoff(handoff)

        assert claims == ["check | terminal | ruff check ."]
        assert verification_claims_from_handoff(None) == []


class TestFindMatchingEvidence:
    def test_matching_row_is_returned(self):
        rows = [
            {"kind": "test", "command": "pytest -q", "status": "passed"},
            {"kind": "lint", "command": "ruff check .", "status": "passed"},
        ]

        assert find_matching_evidence("ran pytest -q", rows) == rows[0]

    def test_unmatched_claim_returns_none(self):
        rows = [{"kind": "test", "command": "pytest -q", "status": "passed"}]

        assert find_matching_evidence("deployed to production", rows) is None

    def test_event_rows_and_empty_commands_are_skipped(self):
        rows = [
            {"event": "stale", "command": "pytest -q", "status": "failed"},
            {"kind": "test", "command": "", "status": "failed"},
        ]

        assert find_matching_evidence("pytest -q", rows) is None


class TestFailedBranchesVerification:
    def test_keywords_come_from_module_and_framework_names(self):
        assert _extract_branch_keywords("tried using subprocess.Popen with shell=True") == [
            "subprocess",
            "popen",
        ]
        assert _extract_branch_keywords("attempted regex approach") == ["regex"]
        assert _extract_branch_keywords("gave up") == []

    def test_verified_when_keyword_appears_in_trajectory_args(self):
        results = _verify_failed_branches(
            [{"branch": "tried subprocess.Popen", "failure_reason": "permission denied"}],
            [{"tool_name": "terminal", "args": {"commands": "subprocess.Popen(x)"}}],
        )

        assert results[0]["status"] == "verified"
        assert "subprocess" in results[0]["matched_keywords"]

    def test_unverifiable_when_no_matching_tool_call(self):
        results = _verify_failed_branches(
            [{"branch": "tried pytest", "failure_reason": "no runner"}],
            [{"tool_name": "terminal", "args": {"commands": "echo hello"}}],
        )

        assert results == [
            {
                "branch": "tried pytest",
                "status": "unverifiable",
                "note": "no trajectory evidence for: pytest",
            }
        ]

    def test_no_keywords_is_flagged_without_being_silent(self):
        results = _verify_failed_branches([{"branch": "gave up"}], [])

        assert results[0]["status"] == "unverifiable"
        assert results[0]["note"] == "no searchable keywords in description"

    def test_mixed_branches_are_reported_individually(self):
        results = _verify_failed_branches(
            [
                {"branch": "tried subprocess.Popen"},
                {"branch": "tried pytest"},
                {"branch": "tried regex"},
            ],
            [
                {"tool_name": "terminal", "args": {"commands": "pytest -q"}},
                {"tool_name": "terminal", "args": {"commands": "grep -P pattern"}},
            ],
        )

        assert [item["status"] for item in results] == [
            "unverifiable",
            "verified",
            "verified",
        ]

    def test_empty_branches_are_empty(self):
        assert _verify_failed_branches([], [{"tool_name": "terminal"}]) == []


class TestExternalWriteDetection:
    def test_detects_redirect_copy_and_tee_outside_root(self, tmp_path):
        root = tmp_path / "project"
        calls = [
            {"tool_name": "terminal", "args": {"commands": "echo x > /etc/passwd"}},
            {
                "tool_name": "terminal",
                "args": {"commands": "cp file.py /external/outside/file.py"},
            },
            {"tool_name": "terminal", "args": {"commands": "cat file | tee /external/log"}},
        ]

        impacts = [item["impact"] for item in _detect_external_writes(calls, root)]

        assert len(impacts) == 3
        assert any("/etc/passwd" in impact for impact in impacts)
        assert any("/external/outside/file.py" in impact for impact in impacts)
        assert any("/external/log" in impact for impact in impacts)

    def test_relative_parent_path_is_flagged_when_root_is_outside_tmp(self):
        calls = [{"tool_name": "terminal", "args": {"commands": "cp file.py ../outside/file.py"}}]

        impacts = [item["impact"] for item in _detect_external_writes(calls, Path("/project"))]

        assert any("../outside/file.py" in impact for impact in impacts)

    def test_ignores_inside_root_temp_and_non_terminal_calls(self, tmp_path):
        root = tmp_path / "project"
        calls = [
            {
                "tool_name": "terminal",
                "args": {"commands": f"echo x > {root / 'local.txt'}"},
            },
            {"tool_name": "terminal", "args": {"commands": "echo x > /tmp/scratch"}},
            {"tool_name": "write_file", "args": {"path": "/etc/passwd"}},
        ]

        assert _detect_external_writes(calls, root) == []

    def test_commands_list_and_command_alias_are_supported(self, tmp_path):
        root = tmp_path / "project"
        calls = [
            {
                "tool_name": "terminal",
                "args": {"commands": ["echo ok", "echo bad > /external/a"]},
            },
            {
                "tool_name": "terminal",
                "args": {"command": "echo bad > /external/b"},
            },
        ]

        impacts = [item["impact"] for item in _detect_external_writes(calls, root)]

        assert any("/external/a" in impact for impact in impacts)
        assert any("/external/b" in impact for impact in impacts)

    def test_python_open_write_is_detected(self, tmp_path):
        calls = [
            {
                "tool_name": "terminal",
                "args": {"commands": "python -c \"open('/external/x', 'w')\""},
            }
        ]

        impacts = [item["impact"] for item in _detect_external_writes(calls, tmp_path)]

        assert any("/external/x" in impact for impact in impacts)


class TestFormatVerificationForPrompt:
    def test_missing_verification_uses_not_available(self):
        text = format_verification_for_prompt(None)

        assert text == "## Verification Results\n(not available)"
        assert "(none recorded)" not in text

    def test_renders_hard_failures_and_check_counts(self):
        verification = {
            "hard_failures": ["file missing.py"],
            "checks": {
                "1_evidence_match": [{"claim": "file x.py", "status": "ok"}],
                "2_chain_completeness": {
                    "coverage": "1/2",
                    "covered": [{"node_id": "n1"}],
                    "gaps": [{"node_id": "n2"}],
                },
            },
        }

        text = format_verification_for_prompt(verification)

        assert text.startswith("## Verification Results")
        assert "Hard contradictions: 1" in text
        assert "file missing.py" in text
        assert "Check 1 - success-path evidence" in text
        assert "Check 2 - evidence-chain coverage" in text
        # Lists of covered/gaps/critical_gaps are rendered as counts, not prose.
        assert "covered: 1" in text
        assert "gaps: 1" in text

    def test_renders_failed_branch_block_with_advisory_marker(self):
        verification = {
            "checks": {
                "1b_failed_branches": [
                    {
                        "branch": "tried subprocess",
                        "status": "verified",
                        "matched_keywords": "subprocess",
                    },
                    {
                        "branch": "tried pytest",
                        "status": "unverifiable",
                        "note": "no trajectory evidence for: pytest",
                    },
                ]
            }
        }

        text = format_verification_for_prompt(verification)

        assert "Check 1b - failed branches evidence" in text
        assert "[verified] tried subprocess" in text
        assert "[UNVERIFIABLE] tried pytest" in text


class TestVerifyStepEvidence:
    async def _verify(
        self,
        monkeypatch,
        *,
        handoff,
        chain=None,
        allowed=None,
        dirty=None,
        calls=None,
        root=None,
    ):
        monkeypatch.setattr(evidence_collector, "dirty_paths", lambda _root: list(dirty or []))
        monkeypatch.setattr(evidence_collector, "_read_tool_calls", _calls(calls or []))
        return await verify_step_evidence(
            handoff, chain, allowed, "child-session", root or Path(".")
        )

    @pytest.mark.asyncio
    async def test_all_four_checks_pass_with_backing_evidence(self, monkeypatch):
        handoff = {
            "success_steps": [
                "modified src/app.py",
                "ran pytest -q",
                "fetched https://example.com/spec from the web",
            ]
        }
        chain = [
            {"id": "n1", "type": "file_modification", "target": "src/app.py"},
            {"id": "n2", "type": "verification", "target": "pytest", "depends_on": "n1"},
        ]
        calls = [
            {"tool_name": "terminal", "args": {"command": "pytest tests/test_app.py"}},
            {"tool_name": "web_fetch", "args": {"url": "https://example.com/spec"}},
        ]

        result = await self._verify(
            monkeypatch,
            handoff=handoff,
            chain=chain,
            allowed=["src/"],
            dirty={"src/app.py"},
            calls=calls,
        )

        assert result["hard_failures"] == []
        checks = result["checks"]
        assert all(item["status"] == "ok" for item in checks["1_evidence_match"])
        assert checks["2_chain_completeness"]["coverage"] == "2/2"
        assert checks["2_chain_completeness"]["gaps"] == []
        assert all(item["status"] == "ok" for item in checks["3_boundary"])
        assert checks["4_unexpected_impact"] == []

    @pytest.mark.asyncio
    async def test_contradictions_become_hard_failures_and_warnings_stay_advisory(
        self, monkeypatch
    ):
        handoff = {
            "success_steps": [
                "modified missing.py",
                "ran pytest",
                "fetched https://example.com/spec from the web",
            ]
        }
        calls = [{"tool_name": "terminal", "args": {"command": "rm -rf /tmp"}}]

        result = await self._verify(
            monkeypatch,
            handoff=handoff,
            allowed=["src/"],
            dirty={"other/evil.py"},
            calls=calls,
        )

        hard = result["hard_failures"]
        assert "file missing.py" in hard
        assert "verify ran pytest" in hard
        assert "source https://example.com/spec" in hard
        assert "other/evil.py" in hard
        checks = result["checks"]
        assert checks["3_boundary"][0]["status"] == "contradiction"
        assert any("risky call" in item["impact"] for item in checks["4_unexpected_impact"])
        # Risky/unexpected impacts are warnings, never hard failures.
        assert all("risky" not in failure and "unexpected" not in failure for failure in hard)

    @pytest.mark.asyncio
    async def test_temp_path_claims_are_unverifiable_not_contradictions(self, monkeypatch):
        handoff = {"success_steps": ["created /tmp/verify_scan.py"]}

        result = await self._verify(monkeypatch, handoff=handoff, dirty=set(), calls=[])

        assert result["hard_failures"] == []
        check = result["checks"]["1_evidence_match"]
        assert any(
            item["claim"] == "file /tmp/verify_scan.py" and item["status"] == "unverifiable"
            for item in check
        )

    @pytest.mark.asyncio
    async def test_no_boundary_declares_skips_check_three(self, monkeypatch):
        result = await self._verify(monkeypatch, handoff=None, dirty={"any/file.py"})

        assert result["checks"]["3_boundary"] == [
            {"note": "allowed_paths not declared; boundary check skipped"}
        ]
        assert result["success_steps"] == []

    @pytest.mark.asyncio
    async def test_missing_child_tool_trajectory_is_unverifiable_not_contradicted(
        self, monkeypatch
    ):
        handoff = {
            "success_steps": [
                "modified src/app.py",
                "ran pytest -q",
                "fetched https://example.com/spec from the web",
            ]
        }

        result = await self._verify(
            monkeypatch,
            handoff=handoff,
            allowed=["src/"],
            dirty={"src/app.py"},
            calls=[],
        )

        check_1 = result["checks"]["1_evidence_match"]
        by_claim = {item["claim"]: item for item in check_1}
        assert by_claim["file src/app.py"]["status"] == "ok"
        assert any(
            claim.startswith("verify ") and item["status"] == "unverifiable"
            for claim, item in by_claim.items()
        )
        assert any(
            claim.startswith("source ") and item["status"] == "unverifiable"
            for claim, item in by_claim.items()
        )
        assert result["hard_failures"] == []

    @pytest.mark.asyncio
    async def test_unverifiable_failed_branch_is_not_a_hard_failure(self, monkeypatch):
        handoff = {"failed_branches": [{"branch": "tried pytest", "failure_reason": "no runner"}]}

        result = await self._verify(
            monkeypatch,
            handoff=handoff,
            calls=[{"tool_name": "terminal", "args": {"commands": "echo hi"}}],
        )

        assert result["checks"]["1b_failed_branches"][0]["status"] == "unverifiable"
        assert result["hard_failures"] == []

    @pytest.mark.asyncio
    async def test_external_write_warning_does_not_become_a_hard_failure(
        self, monkeypatch, tmp_path
    ):
        calls = [{"tool_name": "terminal", "args": {"commands": "echo x > /etc/passwd"}}]

        result = await self._verify(monkeypatch, handoff=None, calls=calls, root=tmp_path)

        check_4 = result["checks"]["4_unexpected_impact"]
        assert any(item["status"] == "external_write" for item in check_4)
        assert result["hard_failures"] == []

    @pytest.mark.asyncio
    async def test_no_failed_branches_yields_empty_check_1b(self, monkeypatch):
        result = await self._verify(monkeypatch, handoff=None)

        assert result["checks"]["1b_failed_branches"] == []
        assert result["hard_failures"] == []


def _calls(events):
    async def _read(_session_id):
        return list(events)

    return _read
