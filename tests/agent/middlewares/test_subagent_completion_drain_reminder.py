"""Drain coverage: the always-on verification gate and carrier passthrough.

Extends ``tests/agent/tools/subagent/test_completion_drain.py`` without
depending on the subagent test stubs: the middleware's ``drain``/``rehydrate``
module references are monkeypatched with fakes, so the queue plumbing stays
untouched and only batch assembly (carriers kept verbatim + gate appended) and
fail-open behavior are exercised.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any, as_runtime, as_state


import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from agent.middlewares.subagent_completion_drain import core as drain_mod
from agent.middlewares.subagent_completion_drain.core import (
    _VERIFICATION_GATE_MESSAGE,
    SubagentCompletionDrainMiddleware,
)
from agent.tools.subagent.announce import steering_queue as sq

pytestmark = [pytest.mark.unit]

SID = "sess-drain-reminder"


def _carrier(content: str) -> HumanMessage:
    """Task-4-shaped completion carrier (internal + provenance metadata)."""
    return HumanMessage(
        content=content,
        metadata={
            "internal": True,
            "provenance": "subagent_completion",
            "run_id": "run-1",
            "status": "completed",
        },
    )


@pytest.fixture()
def patched_drain(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Replace the middleware's drain/rehydrate seams with an in-memory queue."""
    state: dict = {"items": [], "rehydrated": []}

    async def _rehydrate(key: str) -> None:
        state["rehydrated"].append(key)

    async def _drain(key: str) -> list:
        return list(state["items"])

    monkeypatch.setattr(sq, "rehydrate", _rehydrate)
    monkeypatch.setattr(sq, "drain", _drain)
    monkeypatch.setattr(drain_mod, "_backflow_shared_memory", lambda: None)
    monkeypatch.setattr(drain_mod, "_completion_gate_violated", lambda _key: True)
    return state


def test_every_carrier_is_injected_verbatim_and_gate_appended(patched_drain: dict):
    patched_drain["items"] = [
        SimpleNamespace(message=_carrier("report one")),
        SimpleNamespace(message=_carrier("report two")),
    ]
    mw = SubagentCompletionDrainMiddleware()

    result = asyncio.run(mw.abefore_model(as_state({"session_id": SID}), as_runtime(None)))

    assert result is not None
    assert [m.text for m in result["messages"][:2]] == ["report one", "report two"]
    assert result["messages"][2].text == _VERIFICATION_GATE_MESSAGE
    assert as_any(result["messages"][0]).metadata.get("provenance") == "subagent_completion"


def test_non_carrier_message_is_left_unchanged(patched_drain: dict):
    patched_drain["items"] = [SimpleNamespace(message=HumanMessage(content="plain steer"))]
    mw = SubagentCompletionDrainMiddleware()

    result = asyncio.run(mw.abefore_model(as_state({"session_id": SID}), as_runtime(None)))

    assert result is not None
    assert result["messages"][0].text == "plain steer"


def test_empty_queue_is_a_noop(patched_drain: dict):
    mw = SubagentCompletionDrainMiddleware()

    assert asyncio.run(mw.abefore_model(as_state({"session_id": SID}), as_runtime(None))) is None


def test_blank_session_id_is_a_noop(patched_drain: dict):
    patched_drain["items"] = [SimpleNamespace(message=_carrier("ignored"))]
    mw = SubagentCompletionDrainMiddleware()

    assert asyncio.run(mw.abefore_model(as_state({"session_id": "   "}), as_runtime(None))) is None
    assert patched_drain["rehydrated"] == []


def test_drain_appends_manual_dispatch_checkpoint_hint(
    patched_drain: dict, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    async def fake_get_flow(flow_id: str, session_id: str) -> dict:
        return {
            "flow_id": flow_id,
            "state": {
                "steps": [
                    {
                        "step_id": "step-2",
                        "task": "review me",
                        "depends_on": ["step-1"],
                        "status": "ready",
                        "auto": False,
                    }
                ]
            },
        }

    monkeypatch.setattr(taskflow_store, "get_flow", fake_get_flow)
    patched_drain["items"] = [
        SimpleNamespace(
            message=_carrier("report ready"),
            record=SimpleNamespace(flow_id="flow-manual"),
        )
    ]
    mw = SubagentCompletionDrainMiddleware()

    result = asyncio.run(mw.abefore_model(as_state({"session_id": SID}), as_runtime(None)))

    assert result is not None
    assert any("Manual dispatch checkpoint" in m.text for m in result["messages"])
    hint = result["messages"][-1]
    assert "step(s) ['step-2'] are READY but require manual dispatch" in hint.text


def test_drain_checkpoint_hint_lookup_is_fail_open(
    patched_drain: dict, monkeypatch: pytest.MonkeyPatch
):
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store

    async def boom(flow_id: str, session_id: str) -> dict:
        raise RuntimeError("taskflow store unavailable")

    monkeypatch.setattr(taskflow_store, "get_flow", boom)
    patched_drain["items"] = [
        SimpleNamespace(
            message=_carrier("report ready"),
            record=SimpleNamespace(flow_id="flow-broken"),
        )
    ]
    mw = SubagentCompletionDrainMiddleware()

    result = asyncio.run(mw.abefore_model(as_state({"session_id": SID}), as_runtime(None)))

    assert result is not None
    assert result["messages"][0].text == "report ready"
    assert not any("Manual dispatch checkpoint" in m.text for m in result["messages"])
