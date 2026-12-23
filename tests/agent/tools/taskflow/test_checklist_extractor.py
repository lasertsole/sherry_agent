"""Acceptance-checklist extraction and role-independent dispatch injection."""

from __future__ import annotations

import pytest

from agent.tools.taskflow.checklist_extractor import (
    ACCEPTANCE_CHECKLIST_LABEL,
    EDGE_CASE_AUDIT_LABEL,
    append_edge_case_audit,
    augment_task_with_checklist,
    extract_acceptance_checklist,
)
from agent.tools.taskflow.tools import _dispatch
from config.features import TASKFLOW_INFRA

pytestmark = [pytest.mark.unit]


# -- extraction --------------------------------------------------------------


def test_extract_checklist_basic():
    task = (
        "Fix the JSON parser. It must handle UTF-8 BOM. "
        "Reject empty charset. Raise ValueError on invalid encoding."
    )
    clauses = extract_acceptance_checklist(task)
    assert len(clauses) == 3
    assert any("UTF-8 BOM" in c for c in clauses)
    assert any("Reject empty charset" in c for c in clauses)
    assert any("Raise ValueError" in c for c in clauses)


def test_extract_checklist_no_keywords():
    assert extract_acceptance_checklist("Refactor the module for readability") == []


def test_extract_checklist_empty_task():
    assert extract_acceptance_checklist("") == []
    assert extract_acceptance_checklist("   ") == []


def test_extract_checklist_cap():
    task = "\n".join(f"You must handle case {i} correctly" for i in range(40))
    assert len(extract_acceptance_checklist(task)) == 32


def test_extract_checklist_covers_directive_metrics_and_region_rules():
    task = (
        "# nosec-begin [SELECTOR]: Start a suppression region for subsequent physical lines. "
        "The directive line itself is not suppressed, and the begin takes effect starting on the "
        "next line after the directive. Metrics: Blanket suppression increments nosec; specific "
        "suppression increments skipped_tests. Classification is based on the resolved set: if "
        "the result is a blanket suppression, it counts as nosec; if it resolves to a non-empty "
        "specific set, it counts as skipped_tests."
    )
    clauses = extract_acceptance_checklist(task)
    joined = " ".join(clauses).lower()
    assert "suppression region" in joined
    assert "begin takes effect starting on the next line" in joined
    assert "blanket suppression increments nosec" in joined
    assert "specific suppression increments skipped_tests" in joined
    assert "classification is based on the resolved set" in joined


def test_extract_checklist_case_insensitive():
    assert len(extract_acceptance_checklist("MUST work")) == 1
    assert len(extract_acceptance_checklist("must work")) == 1
    assert len(extract_acceptance_checklist("Must work")) == 1


def test_extract_checklist_dedupes():
    assert extract_acceptance_checklist("Must work.\nMust work.") == ["Must work"]


def test_augment_is_idempotent():
    once = augment_task_with_checklist("Must work", ["Must work"])
    assert ACCEPTANCE_CHECKLIST_LABEL in once
    assert EDGE_CASE_AUDIT_LABEL in once
    assert once.count(EDGE_CASE_AUDIT_LABEL) == 1
    assert augment_task_with_checklist(once, ["Must work"]) == once


def test_edge_case_audit_covers_required_boundaries_and_temp_constraint():
    out = augment_task_with_checklist("Must work", ["Must work"])
    assert "restricted/partial" in out
    assert "default/empty input" in out
    assert "precedence or line-order" in out
    assert "counter/state classification" in out
    assert "temporary" in out and "/tmp" in out
    assert "never modify repository tests" in out
    assert "NOT reclassified as the blanket/default case" in out
    assert "auto-close\n  before it" in out
    assert "logical-line boundaries" in out
    assert "NOT auto-close on its own activation line" in out


def test_augment_adds_edge_case_audit_to_an_existing_checklist():
    existing = "Must work\n\nACCEPTANCE CHECKLIST — existing:\n1. foo"
    out = augment_task_with_checklist(existing, ["foo"])
    assert out.count(ACCEPTANCE_CHECKLIST_LABEL) == 1
    assert out.count(EDGE_CASE_AUDIT_LABEL) == 1
    assert augment_task_with_checklist(out, ["foo"]) == out


def test_append_edge_case_audit_is_idempotent():
    once = append_edge_case_audit("task body")
    assert EDGE_CASE_AUDIT_LABEL in once
    assert append_edge_case_audit(once) == once


def test_augment_empty_clauses_leaves_text():
    assert augment_task_with_checklist("Must work", []) == "Must work"
    assert EDGE_CASE_AUDIT_LABEL not in augment_task_with_checklist("Must work", [])


def test_checklist_config_enabled():
    assert TASKFLOW_INFRA["reviewer_checklist_enabled"] is True


# -- dispatch integration ----------------------------------------------------


class _FakeResult:
    status = "accepted"
    child_session_key = "agent:main:subagent:child-1"
    error = None


async def _fake_spawn(**kwargs):
    _fake_spawn.calls.append(kwargs)  # type: ignore[attr-defined]
    return _FakeResult()


_fake_spawn.calls = []  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _reset_calls():
    _fake_spawn.calls = []  # type: ignore[attr-defined]
    yield


@pytest.fixture(autouse=True)
def _stub_spawn(monkeypatch: pytest.MonkeyPatch):
    import agent.tools.subagent as subagent_mod

    monkeypatch.setattr(subagent_mod, "spawn_subagent_direct", _fake_spawn)


@pytest.mark.asyncio
async def test_dispatch_appends_checklist_for_researcher(real_child_dispatch):
    task = "Fix parser. It must handle BOM. Reject empty charset."
    key = await _dispatch.dispatch_child(
        task, "agent:main:session:s1", functional_role="researcher"
    )

    assert key == "agent:main:subagent:child-1"
    spawned_task = _fake_spawn.calls[0]["task"]  # type: ignore[attr-defined]
    assert spawned_task.startswith(task)
    assert ACCEPTANCE_CHECKLIST_LABEL in spawned_task
    assert EDGE_CASE_AUDIT_LABEL in spawned_task
    assert "temporary" in spawned_task and "/tmp" in spawned_task
    assert "1. It must handle BOM" in spawned_task
    assert "2. Reject empty charset" in spawned_task


@pytest.mark.asyncio
async def test_dispatch_appends_checklist_for_executor(real_child_dispatch):
    task = "Fix parser. It must handle BOM."
    await _dispatch.dispatch_child(task, "agent:main:session:s1", functional_role="executor")

    spawned_task = _fake_spawn.calls[0]["task"]  # type: ignore[attr-defined]
    assert spawned_task.startswith(task)
    assert ACCEPTANCE_CHECKLIST_LABEL in spawned_task
    assert EDGE_CASE_AUDIT_LABEL in spawned_task
    assert "1. It must handle BOM" in spawned_task


@pytest.mark.asyncio
async def test_dispatch_no_checklist_when_no_normative_clauses(real_child_dispatch):
    task = "Refactor the module for readability"
    await _dispatch.dispatch_child(task, "agent:main:session:s1", functional_role="executor")

    assert _fake_spawn.calls[0]["task"] == task  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_dispatch_checklist_disabled(monkeypatch, real_child_dispatch):
    monkeypatch.setitem(TASKFLOW_INFRA, "reviewer_checklist_enabled", False)
    task = "Fix parser. It must handle BOM."
    await _dispatch.dispatch_child(task, "agent:main:session:s1", functional_role="executor")

    assert _fake_spawn.calls[0]["task"] == task  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_dispatch_no_duplicate_when_task_already_has_checklist(real_child_dispatch):
    task = "Fix parser. It must handle BOM.\n\nACCEPTANCE CHECKLIST — existing:\n1. foo"
    await _dispatch.dispatch_child(task, "agent:main:session:s1", functional_role="executor")

    spawned_task = _fake_spawn.calls[0]["task"]  # type: ignore[attr-defined]
    assert spawned_task.startswith(task)
    assert spawned_task.count(ACCEPTANCE_CHECKLIST_LABEL) == 1
    assert spawned_task.count(EDGE_CASE_AUDIT_LABEL) == 1
