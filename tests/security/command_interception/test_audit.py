"""Audit event + fail-open contract."""

from __future__ import annotations

import pytest

from agent.security.command_interception import CommandContext, evaluate_command

pytestmark = [pytest.mark.unit]


def test_audit_event_records_decision(monkeypatch):
    events: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(
        "agent.trajectory_events.record_trajectory_event",
        lambda sid, kind, payload: events.append((sid, kind, payload)),
    )
    ctx = CommandContext(session_id="s-audit", scope="main")
    result = evaluate_command(
        "git push --force origin main",
        ctx,
        record_audit=True,
        source="terminal",
    )
    assert result.decision.value == "prompt"
    assert len(events) == 1
    sid, kind, payload = events[0]
    assert sid == "s-audit" and kind == "command_interception"
    assert payload["decision"] == "prompt"
    assert payload["risk"] == "critical"
    assert payload["heuristic_id"] == "git_force_push"
    assert payload["scope"] == "main"
    assert payload["platform"] == "posix"
    assert payload["source"] == "terminal"
    assert payload["sandboxed"] is False


def test_audit_skips_empty_session_and_is_fail_open(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(
        "agent.trajectory_events.record_trajectory_event",
        lambda *a, **k: calls.append((a, k)),
    )
    evaluate_command("ls", CommandContext(session_id=""), record_audit=True)
    assert calls == []

    def _boom(*_a, **_k):
        raise RuntimeError("recorder down")

    monkeypatch.setattr("agent.trajectory_events.record_trajectory_event", _boom)
    result = evaluate_command("rm -rf /", CommandContext(session_id="s-boom"), record_audit=True)
    assert result.decision.value == "forbidden"
