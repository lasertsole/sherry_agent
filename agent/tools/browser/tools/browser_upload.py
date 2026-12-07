"""``browser_upload`` — attach local files to a file input."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, guard, resolve_manager


class UploadInput(BrowserPageInput):
    """Arguments of ``browser_upload``."""

    ref: str = Field(description='The <input type="file"> element ref (e.g. "e1").')
    files: list[str] = Field(
        description="Absolute local file paths to attach (at most 20; each must exist)."
    )


class BrowserUploadTool(BrowserTool):
    name: str = "browser_upload"
    description: str = (
        "Attach local files to a page's file input by snapshot ref "
        "(DOM.setFileInputFiles — no OS dialog). Pass absolute paths; a "
        "missing file is refused with its name. Returns how many were attached."
    )
    args_schema: ArgsSchema | None = UploadInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    async def _arun(
        self,
        ref: str,
        files: list[str],
        page: str | None = None,
        session_id: str = "",
    ) -> str:
        async def operation() -> str:
            manager = resolve_manager()
            outcome = await manager.upload_file(session_id, ref=ref, files=files, page_id=page)
            names = ", ".join(str(name) for name in outcome.get("files") or [])
            return (
                f"uploaded {outcome.get('uploaded')} file(s) to [{ref}] "
                f"({names}) on page {outcome.get('page')}"
            )

        return await guard(operation)
