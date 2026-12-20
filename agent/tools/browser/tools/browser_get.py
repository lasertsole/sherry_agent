"""``browser_get`` — read one element's text/html/value/attribute/rect."""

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


class GetInput(BrowserPageInput):
    """Arguments of ``browser_get``."""

    ref: str = Field(description='Element ref from a snapshot (e.g. "e3").')
    get_target: str = Field(
        default="text",
        description="What to read: text / html / value / attr / rect / all.",
    )
    attr: str | None = Field(default=None, description="Attribute name when get_target='attr'.")


class BrowserGetTool(BrowserTool):
    name: str = "browser_get"
    description: str = (
        "Read one property of a snapshot element: its text, html, form value, "
        "an attribute (get_target='attr' + attr='href'), bounding rect, or "
        "all of them. Prefer browser_snapshot for a whole-page read."
    )
    args_schema: ArgsSchema | None = GetInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str,
        get_target: str = "text",
        attr: str | None = None,
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.get_element_info(
                session_id, ref=ref, target=get_target, attr=attr, page_id=page
            )
            withheld = await withhold_blocked_page(
                manager, session_id, page, str(outcome.get("url") or "")
            )
            if withheld is not None:
                return withheld
            lines = [f"[{ref}] <{outcome.get('tag') or '?'}> on page {outcome.get('page')}"]
            if "text" in outcome:
                lines.append(f"text: {outcome['text']}")
            if "html" in outcome:
                lines.append(f"html: {outcome['html']}")
            if "value" in outcome:
                lines.append(f"value: {outcome['value']!r}")
            if "attr" in outcome:
                lines.append(f"attr[{attr}]: {outcome['attr']!r}")
            if "rect" in outcome:
                rect = outcome["rect"] or {}
                lines.append(
                    "rect: "
                    f"x={rect.get('x')} y={rect.get('y')} "
                    f"w={rect.get('width')} h={rect.get('height')}"
                )
            return "\n".join(lines)

        return await guard(operation)
