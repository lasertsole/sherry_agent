"""``browser_hover`` — move the mouse over a snapshot ref or a viewport point."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, guard, resolve_manager


class HoverInput(BrowserPageInput):
    """Arguments of ``browser_hover``."""

    ref: str | None = Field(default=None, description='Element ref from a snapshot (e.g. "e5").')
    x: float | None = Field(
        default=None, description="Viewport x, when hovering by coordinate instead of ref."
    )
    y: float | None = Field(
        default=None, description="Viewport y, when hovering by coordinate instead of ref."
    )


class BrowserHoverTool(BrowserTool):
    name: str = "browser_hover"
    description: str = (
        'Move the mouse over an element by its snapshot ref (e.g. "e5"), or a '
        "viewport x/y point. Use it to reveal hover menus / tooltips before "
        "acting. Returns what was hovered."
    )
    args_schema: ArgsSchema | None = HoverInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str | None = None,
        x: float | None = None,
        y: float | None = None,
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.hover(session_id, ref=ref, x=x, y=y, page_id=page)
            return f"hovered [{outcome.get('hovered')}] on page {outcome.get('page')}"

        return await guard(operation)
