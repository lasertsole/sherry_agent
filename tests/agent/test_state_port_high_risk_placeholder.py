"""Healed transcripts warn when a missing result may hide an executed action."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from agent.state_port import heal_trailing_tool_calls, read_messages, set_graph_lease_port
from pub.func.transcript_repair import MISSING_HIGH_RISK_TOOL_RESULT, MISSING_TOOL_RESULT

pytestmark = [pytest.mark.unit]


def _ai(*calls: tuple[str, str]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": {}, "id": call_id, "type": "tool_call"}
            for call_id, name in calls
        ],
    )


def test_only_the_high_risk_tools_get_the_side_effect_warning():
    messages: list[BaseMessage] = [
        _ai(
            ("c1", "terminal"),
            ("c2", "read_file"),
            ("c3", "mcp__stripe__charge"),
            ("c4", "python_repl"),
        )
    ]

    placeholders = heal_trailing_tool_calls(messages, "interrupted-t-1")
    by_name = {str(p.name): p for p in placeholders}

    assert by_name["terminal"].content == MISSING_HIGH_RISK_TOOL_RESULT
    assert by_name["mcp__stripe__charge"].content == MISSING_HIGH_RISK_TOOL_RESULT
    assert by_name["python_repl"].content == MISSING_HIGH_RISK_TOOL_RESULT
    assert by_name["read_file"].content == MISSING_TOOL_RESULT


def test_the_repair_marker_contract_is_unchanged():
    placeholders = heal_trailing_tool_calls([_ai(("c1", "terminal"))], "m-1")

    assert len(placeholders) == 1
    placeholder = placeholders[0]
    # Still a successful repair marker (not a tool failure), with a stable id.
    assert placeholder.status == "success"
    assert placeholder.additional_kwargs["sherry_repair"] == "missing_tool_result"
    assert placeholder.id == "m-1-heal-c1"


def test_an_answered_call_is_not_healed_again():
    messages = [
        _ai(("c1", "terminal")),
        ToolMessage(content="done", tool_call_id="c1", name="terminal"),
    ]

    assert heal_trailing_tool_calls(messages, "m-2") == []


class _FakeGraph:
    def __init__(self, messages: list[BaseMessage]) -> None:
        self._messages = messages
        self.state_calls = 0

    async def aget_state(self, config: Any) -> Any:
        self.state_calls += 1
        return type("Snapshot", (), {"values": {"messages": self._messages}})()


class _FakeGraphLease:
    def __init__(self, graph: _FakeGraph) -> None:
        self._graph = graph
        self.leases = 0

    @asynccontextmanager
    async def lease(self) -> AsyncIterator[Any]:
        self.leases += 1
        yield self._graph


@pytest.mark.asyncio
async def test_graph_lease_port_is_injectable_and_bypassed_for_explicit_graph():
    leased_graph = _FakeGraph([HumanMessage("leased")])
    port = _FakeGraphLease(leased_graph)
    set_graph_lease_port(port)
    try:
        assert await read_messages("s1") == [HumanMessage("leased")]
        assert port.leases == 1

        explicit_graph = _FakeGraph([HumanMessage("explicit")])
        assert await read_messages("s1", graph=explicit_graph) == [HumanMessage("explicit")]
        assert port.leases == 1
        assert explicit_graph.state_calls == 1
    finally:
        set_graph_lease_port(None)
