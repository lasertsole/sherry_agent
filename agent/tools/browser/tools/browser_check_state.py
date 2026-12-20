"""``browser_check_state`` — a boolean state of one element."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, guard, resolve_manager


class CheckStateInput(BrowserPageInput):
    """Arguments of ``browser_check_state``."""

    ref: str = Field(description='Element ref from a snapshot (e.g. "e3").')
    state_target: str = Field(
        default="visible",
        description=(
            "State to test: visible / hidden / enabled / disabled / checked / "
            "unchecked / editable / focused."
        ),
    )


class BrowserCheckStateTool(BrowserTool):
    name: str = "browser_check_state"
    description: str = (
        "Test one boolean state of a snapshot element (visible, hidden, "
        "enabled, disabled, checked, unchecked, editable, focused) and return "
        "true/false. Use it to verify the page before acting, instead of "
        "screenshotting."
    )
    args_schema: ArgsSchema | None = CheckStateInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str,
        state_target: str = "visible",
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.check_state(
                session_id, ref=ref, state=state_target, page_id=page
            )
            flag = "true" if outcome.get("value") else "false"
            return f"[{ref}] {outcome.get('state')} = {flag} on page {outcome.get('page')}"

        return await guard(operation)
