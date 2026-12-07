"""``browser_select`` — choose an option of a native ``<select>``."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, guard, resolve_manager


class SelectInput(BrowserPageInput):
    """Arguments of ``browser_select``."""

    ref: str = Field(description='The <select> element ref from a snapshot (e.g. "e5").')
    value: str | None = Field(default=None, description="Option VALUE to select.")
    label: str | None = Field(default=None, description="Visible option label to select.")
    option_index: int | None = Field(
        default=None, ge=0, description="Zero-based option index to select."
    )


class BrowserSelectTool(BrowserTool):
    name: str = "browser_select"
    description: str = (
        "Select one option of a native <select> dropdown by value, visible "
        "label, or zero-based index. Fires input/change events so the page "
        "reacts. For a custom (non-<select>) dropdown, click it and then click "
        "the option instead. Returns the selected value."
    )
    args_schema: ArgsSchema | None = SelectInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str,
        value: str | None = None,
        label: str | None = None,
        option_index: int | None = None,
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.select_option(
                session_id,
                ref=ref,
                value=value,
                label=label,
                option_index=option_index,
                page_id=page,
            )
            selected = outcome.get("selected")
            shown = outcome.get("label") or ""
            suffix = f" («{shown}»)" if shown else ""
            return f"selected {selected!r}{suffix} on page {outcome.get('page')}"

        return await guard(operation)
