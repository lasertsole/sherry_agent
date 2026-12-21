"""Keep the merged handoff/result response_format on every child model call.

The current step's business schema lives in the child session's state register
(``StateKey.STEP_OUTPUT_SCHEMA``, written by the subagent lifecycle at run
start). On each model call the middleware merges it with the handoff and result
fields (``inject_handoff_and_result_into_schema``) and ensures
``request.response_format`` carries that envelope. At level 0 and for
schema-free children, ``_build_child_agent`` already declares the same merged
envelope on ``create_agent`` (LangChain 1.3 ToolStrategy requires its tool
declared upfront, and the middleware preserves the request's declared strategy
identity); if a request arrives without a structured strategy the middleware
overrides it with the merged schema.

For the degraded level 1/2 JSON-mode path the model already carries its own
``response_format={"type": "json_object"}``; there ``inject_response_format`` is
False so the middleware leaves the request untouched and relies on the
system/task prompt plus post-run merged-schema validation instead of forcing a
tool_choice.
"""

from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentMiddleware
from loguru import logger

from agent.tools.subagent.handoff_schema import inject_handoff_and_result_into_schema
from runtime import StateKey, state_register_db, state_register_mem

__all__ = ["StructuredOutputInjectMiddleware"]


class StructuredOutputInjectMiddleware(AgentMiddleware):
    """Keep the step schema + handoff/result envelope on each child model call."""

    def __init__(self, *, inject_response_format: bool = True) -> None:
        super().__init__()
        self._inject_response_format = bool(inject_response_format)

    @staticmethod
    def _session_id(request: Any) -> str:
        state = getattr(request, "state", None)
        if isinstance(state, dict):
            return str(state.get("session_id") or "")
        return str(getattr(state, "session_id", "") or "")

    @staticmethod
    def _step_schema(session_id: str) -> dict | None:
        if not session_id:
            return None
        value = state_register_mem.get_state(session_id, StateKey.STEP_OUTPUT_SCHEMA, None)
        if isinstance(value, dict):
            return value
        try:
            value = state_register_db.get_state(session_id, StateKey.STEP_OUTPUT_SCHEMA, None)
        except Exception:  # noqa: BLE001 - state read is advisory
            value = None
        return value if isinstance(value, dict) else None

    def _prepare_request(self, request: Any) -> Any:
        if not self._inject_response_format:
            return request
        session_id = self._session_id(request)
        schema = self._step_schema(session_id)
        merged = inject_handoff_and_result_into_schema(schema)
        # The child agent is compiled with the same merged schema (LangChain
        # 1.3 ToolStrategy requires its tools declared up front). create_agent
        # stores it as an AutoStrategy/ToolStrategy wrapper whose ``schema`` is
        # the merged dict; returning the original request preserves the
        # identity-based ToolStrategy setup that declared its structured tool.
        current = request.response_format
        if current == merged or getattr(current, "schema", None) == merged:
            return request
        if getattr(current, "schema", None) is not None:
            # Do not swap an already-declared LangChain strategy for a
            # different schema: ToolStrategy rejects undeclared structured tools.
            return request
        return request.override(response_format=merged)

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        try:
            prepared = self._prepare_request(request)
        except Exception:  # noqa: BLE001 - malformed request must not break the call
            logger.debug("StructuredOutputInject prepare failed (fail-open)", exc_info=True)
            prepared = request
        return handler(prepared)

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        try:
            prepared = self._prepare_request(request)
        except Exception:  # noqa: BLE001 - malformed request must not break the call
            logger.debug("StructuredOutputInject prepare failed (fail-open)", exc_info=True)
            prepared = request
        return await handler(prepared)
