"""Per-call response_format injection middleware tests."""

from __future__ import annotations


import pytest
from langchain.agents.middleware import ModelRequest

from agent.middlewares.structured_output_inject.core import StructuredOutputInjectMiddleware
from runtime import StateKey, state_register_mem

pytestmark = [pytest.mark.unit]

_SESSION = "agent:main:subagent:inject-test"
_SCHEMA = {
    "type": "object",
    "properties": {"count": {"type": "integer"}},
    "required": ["count"],
    "additionalProperties": False,
}


def _request(session_id: str = _SESSION, response_format=None) -> ModelRequest:
    return ModelRequest(
        model=object(),
        messages=[],
        state={"session_id": session_id},
        response_format=response_format,
    )


@pytest.fixture(autouse=True)
def _clean_schema():
    state_register_mem.delete_state(_SESSION, StateKey.STEP_OUTPUT_SCHEMA)
    yield
    state_register_mem.delete_state(_SESSION, StateKey.STEP_OUTPUT_SCHEMA)


def test_wrap_model_call_injects_business_schema_plus_handoff() -> None:
    state_register_mem.set_state(_SESSION, StateKey.STEP_OUTPUT_SCHEMA, _SCHEMA)
    seen: list[ModelRequest] = []
    middleware = StructuredOutputInjectMiddleware()

    def _handler(request: ModelRequest):
        seen.append(request)
        return "ok"

    assert middleware.wrap_model_call(_request(), _handler) == "ok"
    sent = seen[0].response_format
    assert sent["properties"]["count"] == {"type": "integer"}
    assert "handoff" in sent["properties"]
    assert "handoff" in sent["required"]


def test_missing_business_schema_injects_unified_schema() -> None:
    seen: list[ModelRequest] = []

    def _handler(request: ModelRequest):
        seen.append(request)
        return "ok"

    StructuredOutputInjectMiddleware().wrap_model_call(_request(), _handler)

    sent = seen[0].response_format
    assert sent["required"] == ["status", "summary", "handoff"]
    assert "handoff" in sent["properties"]


def test_inject_response_format_false_leaves_request_untouched() -> None:
    state_register_mem.set_state(_SESSION, StateKey.STEP_OUTPUT_SCHEMA, _SCHEMA)
    seen: list[ModelRequest] = []

    def _handler(request: ModelRequest):
        seen.append(request)
        return "ok"

    req = _request(response_format=None)
    StructuredOutputInjectMiddleware(inject_response_format=False).wrap_model_call(req, _handler)

    assert seen[0] is req
    assert seen[0].response_format is None


@pytest.mark.asyncio
async def test_async_wrap_model_call_awaits_and_injects() -> None:
    state_register_mem.set_state(_SESSION, StateKey.STEP_OUTPUT_SCHEMA, _SCHEMA)
    seen: list[ModelRequest] = []

    async def _handler(request: ModelRequest):
        seen.append(request)
        return "ok"

    result = await StructuredOutputInjectMiddleware().awrap_model_call(_request(), _handler)

    assert result == "ok"
    assert "handoff" in seen[0].response_format["properties"]


def test_schema_is_scoped_to_the_request_session() -> None:
    other = "agent:main:subagent:other-session"
    state_register_mem.set_state(_SESSION, StateKey.STEP_OUTPUT_SCHEMA, _SCHEMA)
    seen: list[ModelRequest] = []

    def _handler(request: ModelRequest):
        seen.append(request)
        return "ok"

    StructuredOutputInjectMiddleware().wrap_model_call(_request(other), _handler)

    sent = seen[0].response_format
    assert "count" not in sent["properties"]
    assert sent["required"] == ["status", "summary", "handoff"]
