"""``browser_wait`` — wait for an element, selector, or page text."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, guard, resolve_manager


class WaitInput(BrowserPageInput):
    """Arguments of ``browser_wait``."""

    ref: str | None = Field(default=None, description='Element ref to wait for (e.g. "e5").')
    wait_text: str | None = Field(
        default=None, description="Visible page text to wait for (substring)."
    )
    wait_selector: str | None = Field(
        default=None, description="CSS selector to wait for (e.g. '#results')."
    )
    timeout_s: float | None = Field(
        default=None,
        ge=0.1,
        le=120,
        description="Maximum seconds to wait (default 5; capped at 120).",
    )


class BrowserWaitTool(BrowserTool):
    name: str = "browser_wait"
    description: str = (
        "Wait until an element (ref), a CSS selector, or a piece of visible "
        "text appears; polls up to timeout_s (default 5 s). Use it after a "
        "click/navigation that loads content asynchronously. Returns how long "
        "it waited, or an Error when the budget expires."
    )
    args_schema: ArgsSchema | None = WaitInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str | None = None,
        wait_text: str | None = None,
        wait_selector: str | None = None,
        timeout_s: float | None = None,
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.wait_for(
                session_id,
                ref=ref,
                text=wait_text,
                selector=wait_selector,
                timeout=timeout_s,
                page_id=page,
            )
            return (
                f"waited {outcome.get('waited_s')}s for {outcome.get('matched')} "
                f"on page {outcome.get('page')}"
            )

        return await guard(operation)
