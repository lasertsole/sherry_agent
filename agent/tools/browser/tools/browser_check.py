"""``browser_check`` — check or uncheck a checkbox/radio."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, guard, resolve_manager


class CheckInput(BrowserPageInput):
    """Arguments of ``browser_check``."""

    ref: str = Field(description='The checkbox/radio element ref (e.g. "e2").')
    checked: bool = Field(
        default=True, description="Desired state: true checks it, false unchecks it."
    )


class BrowserCheckTool(BrowserTool):
    name: str = "browser_check"
    description: str = (
        "Check or uncheck a checkbox (or check a radio) by snapshot ref. It "
        "clicks the element, so input/change events fire and the page reacts. "
        "A radio cannot be unchecked directly — use another radio in the group. "
        "Returns the resulting state."
    )
    args_schema: ArgsSchema | None = CheckInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str,
        checked: bool = True,
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.set_checked(session_id, ref=ref, checked=checked, page_id=page)
            state = "checked" if outcome.get("checked") else "unchecked"
            changed = "changed" if outcome.get("changed") else "unchanged"
            return f"{state} [{ref}] ({changed}) on page {outcome.get('page')}"

        return await guard(operation)
