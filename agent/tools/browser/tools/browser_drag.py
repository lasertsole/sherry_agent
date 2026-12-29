"""``browser_drag`` — drag one snapshot element onto another."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, guard, resolve_manager


class DragInput(BrowserPageInput):
    """Arguments of ``browser_drag``."""

    ref: str = Field(description='The element to drag (e.g. "e1").')
    target_ref: str = Field(description='The drop target element (e.g. "e4").')


class BrowserDragTool(BrowserTool):
    name: str = "browser_drag"
    description: str = (
        "Drag the element named by ref onto the element named by target_ref "
        "(both from a fresh snapshot). It dispatches real mouse events, so "
        "pointer-based dragging works; an HTML5 drag-and-drop handler that "
        "only listens for dragstart/drop may not fire. Returns both refs."
    )
    args_schema: ArgsSchema | None = DragInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str,
        target_ref: str,
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.drag(session_id, ref=ref, target_ref=target_ref, page_id=page)
            source, target = outcome.get("dragged") or [ref, target_ref]
            return f"dragged [{source} → {target}] on page {outcome.get('page')}"

        return await guard(operation)
