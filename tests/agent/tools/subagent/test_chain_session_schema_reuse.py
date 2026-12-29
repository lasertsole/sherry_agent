"""Feasibility guard for reusing one child session across TaskFlow steps.

Every child now answers with the merged result/handoff envelope
(``inject_handoff_and_result_into_schema``), including children with no business
schema. Before implementing chain session reuse, this exercises a REAL
``create_agent`` graph + ``InMemorySaver`` thread (the same checkpointer thread
a chained child would reuse) across:

* schema-free envelope -> schema A envelope -> schema B envelope -> schema-free
* level 0 merged schema -> JSON-object mode (level 1/2 request option) -> schema-free

It locks what currently works (the system prompt and response_format are
request-level, not persisted in state; history continues across rebuilds) and
surfaces the remaining provider risk: ToolStrategy gives each different merged
schema its own random tool name, so history keeps prior structured-output tool
calls whose tool is not bound on the next step.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from agent.tools.subagent.handoff_schema import inject_handoff_and_result_into_schema

pytestmark = [pytest.mark.integration]

_SCHEMA_A = {
    "type": "object",
    "properties": {"alpha": {"type": "string"}},
    "required": ["alpha"],
    "additionalProperties": False,
}
_SCHEMA_B = {
    "type": "object",
    "properties": {"beta": {"type": "integer"}, "ok": {"type": "boolean"}},
    "required": ["beta", "ok"],
    "additionalProperties": False,
}
_MERGED_A = inject_handoff_and_result_into_schema(_SCHEMA_A)
_MERGED_B = inject_handoff_and_result_into_schema(_SCHEMA_B)
_MERGED_FREE = inject_handoff_and_result_into_schema(None)


def _dummy_value(schema: dict[str, Any]) -> Any:
    schema_type = schema.get("type")
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]
    if schema_type == "integer":
        return 1
    if schema_type == "number":
        return 1.0
    if schema_type == "boolean":
        return True
    if schema_type == "array":
        return []
    if schema_type == "object" or "properties" in schema:
        return {name: _dummy_value(prop) for name, prop in (schema.get("properties") or {}).items()}
    return "stub"


class _FakeStructuredModel(BaseChatModel):
    """Records every request's messages + bindings; replies per current binding."""

    recorder: list[dict[str, Any]] = Field(default_factory=list)
    bound_tools: list[str] = Field(default_factory=list)
    tool_schemas: dict[str, dict[str, Any]] = Field(default_factory=dict)
    tool_choice: str | None = None
    json_mode: bool = False

    @property
    def _llm_type(self) -> str:
        return "chain-schema-reuse-fake"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        names: list[str] = []
        schemas: dict[str, dict[str, Any]] = {}
        for tool in tools:
            if isinstance(tool, dict):
                name = str(tool.get("name") or "")
                schema = tool.get("args_schema") or tool.get("parameters") or {}
            else:
                name = str(getattr(tool, "name", "") or "")
                schema = (
                    getattr(tool, "args_schema", None)
                    or getattr(tool, "tool_call_schema", None)
                    or getattr(tool, "args", None)
                    or {}
                )
            names.append(name)
            if isinstance(schema, dict):
                schemas[name] = schema
        return self.model_copy(
            update={
                "bound_tools": names,
                "tool_schemas": schemas,
                "tool_choice": kwargs.get("tool_choice"),
                # request_options (json_mode) survive bind_tools, like
                # NormalizingChatModel.with_request_options.
                "json_mode": self.json_mode,
            }
        )

    def bind(self, **kwargs: Any) -> Any:
        if "response_format" in kwargs:
            response_format = kwargs.get("response_format")
            json_mode = (
                isinstance(response_format, dict) and response_format.get("type") == "json_object"
            )
            return self.model_copy(update={"json_mode": json_mode})
        return self.model_copy(update={"bound_tools": [], "tool_schemas": {}, "tool_choice": None})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.recorder.append(
            {
                "messages": list(messages),
                "bound_tools": list(self.bound_tools),
                "tool_choice": self.tool_choice,
                "json_mode": self.json_mode,
            }
        )
        if self.bound_tools:
            tool_name = self.bound_tools[-1]
            args = _dummy_value(self.tool_schemas.get(tool_name, {}))
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": tool_name,
                        "args": args,
                        "id": f"call-{len(self.recorder)}",
                    }
                ],
            )
        elif self.json_mode:
            message = AIMessage(content=json.dumps({"ok": True}))
        else:
            message = AIMessage(content=f"free-answer-{len(self.recorder)}")
        return ChatResult(generations=[ChatGeneration(message=message)])


def _config() -> RunnableConfig:
    return {"configurable": {"thread_id": "chain-session-schema-reuse"}}


def _request_texts(entry: dict[str, Any]) -> list[str]:
    return [str(message.content) for message in entry["messages"]]


@pytest.mark.asyncio
async def test_same_thread_schema_free_then_schema_a_then_schema_b_then_schema_free():
    model = _FakeStructuredModel()
    saver = InMemorySaver()
    config = _config()

    # Step A: schema-free child still uses the merged result/handoff envelope.
    agent_a = create_agent(
        model=model,
        tools=[],
        checkpointer=saver,
        system_prompt="SYS-A",
        response_format=_MERGED_FREE,
    )
    out_a = await agent_a.ainvoke(
        {"messages": [HumanMessage(content="step-A free", metadata={"origin": "user"})]}, config
    )
    assert out_a["structured_response"]["status"] == "stub"
    assert "handoff" in out_a["structured_response"]

    # Step B: schema A merged envelope on the same thread, new system prompt + response_format.
    agent_b = create_agent(
        model=model,
        tools=[],
        checkpointer=saver,
        system_prompt="SYS-B",
        response_format=_MERGED_A,
    )
    out_b = await agent_b.ainvoke(
        {"messages": [HumanMessage(content="step-B schemaA", metadata={"origin": "user"})]}, config
    )
    assert out_b["structured_response"]["alpha"] == "stub"
    assert "handoff" in out_b["structured_response"]
    call_b = model.recorder[-1]
    assert call_b["messages"][0].type == "system"
    assert call_b["messages"][0].content == "SYS-B"
    assert "step-A free" in _request_texts(call_b)
    assert call_b["tool_choice"] == "any"
    schema_a_tool = call_b["bound_tools"][-1]
    assert any(
        message.type == "tool" and "'alpha': 'stub'" in str(message.content)
        for message in out_b["messages"]
    )

    # Step C: a DIFFERENT merged schema on the same thread (different structured tool).
    agent_c = create_agent(
        model=model,
        tools=[],
        checkpointer=saver,
        system_prompt="SYS-C",
        response_format=_MERGED_B,
    )
    out_c = await agent_c.ainvoke(
        {"messages": [HumanMessage(content="step-C schemaB", metadata={"origin": "user"})]}, config
    )
    assert out_c["structured_response"]["beta"] == 1
    assert out_c["structured_response"]["ok"] is True
    assert "handoff" in out_c["structured_response"]
    call_c = model.recorder[-1]
    schema_b_tool = call_c["bound_tools"][-1]
    assert schema_b_tool != schema_a_tool, "each schema gets its own ToolStrategy tool name"
    assert "step-B schemaA" in _request_texts(call_c)
    # History still carries the previous structured-output tool call/message whose
    # tool is not bound on this request: the real-provider compatibility risk.
    assert any(
        message.type == "ai"
        and any(tc.get("name") == schema_a_tool for tc in (message.tool_calls or []))
        for message in call_c["messages"]
    )

    # Step D: back to the schema-free merged envelope on the same thread.
    agent_d = create_agent(
        model=model,
        tools=[],
        checkpointer=saver,
        system_prompt="SYS-D",
        response_format=_MERGED_FREE,
    )
    out_d = await agent_d.ainvoke(
        {"messages": [HumanMessage(content="step-D free", metadata={"origin": "user"})]}, config
    )
    assert out_d["structured_response"]["status"] == "stub"
    assert "handoff" in out_d["structured_response"]
    assert "beta" not in out_d["structured_response"]
    call_d = model.recorder[-1]
    assert call_d["bound_tools"], "the schema-free child still uses the merged envelope tool"
    assert "step-C schemaB" in _request_texts(call_d)
    assert call_d["messages"][0].content == "SYS-D"

    # The system prompt is never persisted into the checkpointed message list.
    final_messages = out_d["messages"]
    assert not any(isinstance(message, SystemMessage) for message in final_messages)
    assert [entry["messages"][0].content for entry in model.recorder] == [
        "SYS-A",
        "SYS-B",
        "SYS-C",
        "SYS-D",
    ]


@pytest.mark.asyncio
async def test_same_thread_level0_merged_schema_then_json_object_mode_then_schema_free():
    model = _FakeStructuredModel()
    saver = InMemorySaver()
    config = _config()

    # Level 0 merged schema first.
    level0 = create_agent(
        model=model,
        tools=[],
        checkpointer=saver,
        system_prompt="SYS-L0",
        response_format=_MERGED_A,
    )
    out0 = await level0.ainvoke(
        {"messages": [HumanMessage(content="step-level0", metadata={"origin": "user"})]}, config
    )
    assert out0["structured_response"]["alpha"] == "stub"
    assert "handoff" in out0["structured_response"]

    # Level 1/2 shape: response_format=None + model bound to json_object.
    json_model = model.bind(response_format={"type": "json_object"})
    level12 = create_agent(model=json_model, tools=[], checkpointer=saver, system_prompt="SYS-L1")
    out1 = await level12.ainvoke(
        {"messages": [HumanMessage(content="step-level1-json", metadata={"origin": "user"})]},
        config,
    )
    assert json.loads(str(out1["messages"][-1].content)) == {"ok": True}
    call1 = model.recorder[-1]
    assert call1["json_mode"] is True
    assert call1["bound_tools"] == []
    assert "step-level0" in _request_texts(call1)

    # Back to the schema-free merged envelope on the same thread.
    free = create_agent(
        model=model,
        tools=[],
        checkpointer=saver,
        system_prompt="SYS-FREE",
        response_format=_MERGED_FREE,
    )
    out2 = await free.ainvoke(
        {"messages": [HumanMessage(content="step-free-again", metadata={"origin": "user"})]},
        config,
    )
    assert out2["structured_response"]["status"] == "stub"
    assert "handoff" in out2["structured_response"]
    call2 = model.recorder[-1]
    assert call2["json_mode"] is False
    assert call2["bound_tools"]
    assert "step-level1-json" in _request_texts(call2)
