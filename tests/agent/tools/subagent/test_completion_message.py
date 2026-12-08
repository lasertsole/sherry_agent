"""Unit tests for the synthetic completion message builder (task 4, Wave 1).

Covers the MUST-DO behaviors from the task spec:
1. One test per status (completed/failed/interrupted): exact text format,
   exact frozen metadata contract, human role
2. Content passthrough (marker line + newline + content, multiline preserved)
3. Strict status validation (registry enums like 'ok'/'error' are rejected —
   the caller maps RunOutcomeStatus to the plan vocabulary)
4. Name resolution: child_name (Task 5 PendingInjection) → label → task_name
5. Task 7 skip-contract: a ≤5-line provenance check classifies the message
"""

from typing import Any, cast

import pytest
from langchain_core.messages import HumanMessage

from agent.tools.subagent.announce.completion_message import (
    build_completion_message,
)
from agent.tools.subagent.types.registry import SubagentRunRecord

_EXPECTED_METADATA_KEYS = {"internal", "provenance", "run_id", "status", "compress_exclude"}


def _text(msg: HumanMessage) -> str:
    content = getattr(msg, "content")  # builder always produces a single text block
    assert isinstance(content, str)
    return content


def _meta(msg: HumanMessage) -> dict[str, Any]:
    # langchain stamps ``metadata`` dynamically; it is absent from the static type.
    meta = getattr(msg, "metadata", None)
    assert isinstance(meta, dict)
    return meta


def _make_run(
    run_id: str = "run-abc-123",
    label: str | None = "test-child",
    task_name: str | None = "research",
) -> SubagentRunRecord:
    return SubagentRunRecord(
        run_id=run_id,
        child_session_key="agent:main:subagent:uuid-1",
        requester_session_key="sess-1",
        task="do research",
        label=label,
        task_name=task_name,
    )


# --------------------------------------------------------------------------
# Per-status text format + frozen metadata + human role
# --------------------------------------------------------------------------


pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize("status", ["completed", "failed", "interrupted", "blocked"])
def test_status_message_text_metadata_and_role(status: str):
    msg = build_completion_message(_make_run(), "all done", status)

    assert isinstance(msg, HumanMessage)
    assert msg.type == "human"
    assert _text(msg).startswith(f"[subagent:test-child {status}]")
    assert _text(msg).endswith("all done")
    assert _meta(msg) == {
        "internal": True,
        "provenance": "subagent_completion",
        "run_id": "run-abc-123",
        "status": status,
        "compress_exclude": True,
    }


# --------------------------------------------------------------------------
# Content passthrough
# --------------------------------------------------------------------------


def test_content_passthrough_multiline():
    content = "line1\nline2\n\nline4"
    msg = build_completion_message(_make_run(), content, "completed")
    assert _text(msg) == "[subagent:test-child completed]\n" + content


def test_empty_content_marker_only():
    msg = build_completion_message(_make_run(), "", "failed")
    assert _text(msg) == "[subagent:test-child failed]"
    assert _meta(msg)["status"] == "failed"


def test_none_content_marker_only():
    msg = build_completion_message(_make_run(), None, "interrupted")
    assert _text(msg) == "[subagent:test-child interrupted]"


# --------------------------------------------------------------------------
# Metadata contract exactness
# --------------------------------------------------------------------------


def test_metadata_contract_exact_keys():
    msg = build_completion_message(_make_run(run_id="run-xyz"), "payload", "completed")
    assert set(_meta(msg).keys()) == _EXPECTED_METADATA_KEYS
    assert _meta(msg)["internal"] is True
    assert msg.additional_kwargs == {}  # metadata must not leak into additional_kwargs


# --------------------------------------------------------------------------
# Status validation (pure function: no auto-detection, fail fast)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad_status", ["ok", "error", "timeout", "killed", "", "COMPLETED"])
def test_invalid_status_rejected(bad_status: str):
    with pytest.raises(ValueError):
        build_completion_message(_make_run(), "payload", bad_status)


# --------------------------------------------------------------------------
# Name resolution: child_name → label → task_name → "unknown"
# --------------------------------------------------------------------------


def test_name_prefers_label_over_task_name():
    msg = build_completion_message(_make_run(label="lucky", task_name="research"), "p", "completed")
    assert _text(msg).startswith("[subagent:lucky ")


def test_name_falls_back_to_task_name():
    msg = build_completion_message(_make_run(label=None, task_name="research"), "p", "completed")
    assert _text(msg).startswith("[subagent:research ")


def test_name_accepts_task5_pending_injection_shape():
    """Task 5's PendingInjection carries child_name — the builder must accept it duck-typed."""
    from agent.tools.subagent.registry.pending_injections import PendingInjection

    injection = PendingInjection(
        run_id="run-pi-1",
        requester_session_key="sess-1",
        child_name="scout",
        content="found it",
    )
    # The builder deliberately duck-types child_run_info; PendingInjection is not a
    # SubagentRunRecord but only run_id/child_name are read.
    msg = build_completion_message(cast(SubagentRunRecord, injection), "found it", "completed")
    assert _text(msg) == "[subagent:scout completed]\nfound it"
    assert _meta(msg)["run_id"] == "run-pi-1"


# --------------------------------------------------------------------------
# Task 7 skip contract (≤5-line check must work on the produced message)
# --------------------------------------------------------------------------


def _is_subagent_completion(msg) -> bool:
    meta = getattr(msg, "metadata", None) or {}
    return bool(meta.get("internal")) and meta.get("provenance") == "subagent_completion"


def test_task7_skip_check_matches_builtin_message():
    assert _is_subagent_completion(build_completion_message(_make_run(), "p", "completed"))


def test_task7_skip_check_ignores_plain_messages():
    assert not _is_subagent_completion(HumanMessage(content="regular user message"))
    assert not _is_subagent_completion(HumanMessage(content="x", metadata={"internal": True}))


# --------------------------------------------------------------------------
# High-risk keyword bubble: the parent receives approval guidance
# --------------------------------------------------------------------------


def test_a_needs_approval_result_carries_the_parent_guidance():
    content = (
        "Deploy blocked.\n"
        "[NEEDS_APPROVAL: keyword=payment, tool=terminal]\n"
        "I could not run the operation."
    )
    msg = build_completion_message(_make_run(), content, "completed")

    assert _text(msg).startswith("[subagent:test-child completed]")
    assert "[NEEDS_APPROVAL: keyword=payment" in _text(msg)
    assert "[SYSTEM:" in _text(msg)
    assert "`question` tool" in _text(msg)
    assert "approval_context" in _text(msg)
    # The guidance is appended, never replacing the child's own text.
    assert _text(msg).index("I could not run the operation") < _text(msg).index("[SYSTEM:")


def test_plain_content_gets_no_approval_guidance():
    msg = build_completion_message(_make_run(), "all done", "completed")
    assert "[SYSTEM:" not in _text(msg)
    assert _text(msg) == "[subagent:test-child completed]\nall done"
