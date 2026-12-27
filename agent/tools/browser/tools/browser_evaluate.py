"""``browser_evaluate`` — one JavaScript expression, opt-in via ``allow_evaluate``."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import (
    MAIN_ONLY,
    BrowserPageInput,
    BrowserTool,
    guard,
    resolve_manager,
    withhold_blocked_page,
)


class EvaluateInput(BrowserPageInput):
    """Arguments of ``browser_evaluate``."""

    expression: str = Field(description="JavaScript expression (JSON-serializable result).")


class BrowserEvaluateTool(BrowserTool):
    name: str = "browser_evaluate"
    description: str = (
        "Run one JavaScript expression in the page and get its JSON value back. "
        "The escape hatch for what the typed tools cannot express (reading "
        "computed data, scrolling inside a container, extracting a table). The "
        "page is live: an expression can change it."
    )
    args_schema: ArgsSchema | None = EvaluateInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(self, expression: str, page: str | None = None, session_id: str = "") -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.evaluate(session_id, expression, page)
            withheld = await withhold_blocked_page(
                manager, session_id, page, str(outcome.get("url") or "")
            )
            if withheld is not None:
                return withheld
            tail = " (truncated)" if outcome.get("truncated") else ""
            return f"page {outcome.get('page')} result{tail}: {outcome.get('result')}"

        return await guard(operation)
