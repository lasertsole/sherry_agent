"""The merged browser surface: one ``browser`` tool over seventeen verbs.

The per-verb classes are thin shells over the same ``BrowserManager``. The model
sees one ``browser`` tool for the seventeen everyday verbs (``navigate`` /
``snapshot`` / ``click`` / ``type`` / ``press`` / ``scroll`` / ``screenshot`` /
``console`` / ``network`` / ``hover`` / ``select`` / ``check`` / ``drag`` /
``upload`` / ``wait`` / ``get`` / ``check_state``); ``browser_evaluate`` stays a
SEPARATE, opt-in tool because it registers only under ``allow_evaluate`` and
must keep disappearing entirely while the escape hatch is off.

The original per-verb classes remain the handlers (their text formatting and
``guard`` error contract are the behavior under test); this module only
validates the action-shaped arguments and delegates. A handler is called with
exactly the parameters its own ``_arun`` accepts, so a shared flat schema can
never forward ``ref`` to ``navigate`` or ``expression`` to ``click``.
"""

from __future__ import annotations

import inspect
from typing import Any

from langchain_core.tools import ArgsSchema
from pydantic import Field

from config.features import BROWSER_AGENT, MEDIA_PIPELINE

from ._shared import MAIN_ONLY, BrowserPageInput, BrowserTool, resolve_manager
from .browser_check import BrowserCheckTool
from .browser_check_state import BrowserCheckStateTool
from .browser_click import BrowserClickTool
from .browser_console import BrowserConsoleTool
from .browser_drag import BrowserDragTool
from .browser_get import BrowserGetTool
from .browser_hover import BrowserHoverTool
from .browser_navigate import BrowserNavigateTool
from .browser_network import BrowserNetworkTool
from .browser_press import BrowserPressTool
from .browser_screenshot import BrowserScreenshotTool
from .browser_scroll import BrowserScrollTool
from .browser_select import BrowserSelectTool
from .browser_snapshot import BrowserSnapshotTool
from .browser_type import BrowserTypeTool
from .browser_upload import BrowserUploadTool
from .browser_wait import BrowserWaitTool

BROWSER_ACTIONS: tuple[str, ...] = (
    "navigate",
    "snapshot",
    "click",
    "type",
    "press",
    "scroll",
    "screenshot",
    "console",
    "network",
    "hover",
    "select",
    "check",
    "drag",
    "upload",
    "wait",
    "get",
    "check_state",
)

_HANDLERS: dict[str, BrowserTool] = {
    "navigate": BrowserNavigateTool(),
    "snapshot": BrowserSnapshotTool(),
    "click": BrowserClickTool(),
    "type": BrowserTypeTool(),
    "press": BrowserPressTool(),
    "scroll": BrowserScrollTool(),
    "screenshot": BrowserScreenshotTool(),
    "console": BrowserConsoleTool(),
    "network": BrowserNetworkTool(),
    "hover": BrowserHoverTool(),
    "select": BrowserSelectTool(),
    "check": BrowserCheckTool(),
    "drag": BrowserDragTool(),
    "upload": BrowserUploadTool(),
    "wait": BrowserWaitTool(),
    "get": BrowserGetTool(),
    "check_state": BrowserCheckStateTool(),
}

#: Verbs whose execution can change what the page looks like; with
#: ``auto_screenshot`` on, their answer carries a fresh capture.
_PAGE_CHANGING_ACTIONS: frozenset[str] = frozenset(
    {
        "navigate",
        "click",
        "type",
        "press",
        "scroll",
        "hover",
        "select",
        "check",
        "drag",
        "upload",
    }
)

# The action's own required fields; click/hover/select/wait are special.
_REQUIRED: dict[str, tuple[str, ...]] = {
    "navigate": ("url",),
    "type": ("text",),
    "press": ("keys",),
    "check": ("ref",),
    "drag": ("ref", "target_ref"),
    "upload": ("ref", "files"),
    "get": ("ref",),
    "check_state": ("ref",),
}


class BrowserInput(BrowserPageInput):
    """Arguments of the merged ``browser`` tool; only the action's fields are used."""

    action: str = Field(
        description=(
            "One of: navigate, snapshot, click, type, press, scroll, screenshot, "
            "console, network, hover, select, check, drag, upload, wait, get, "
            "check_state. Required: navigate→url; click→ref or both x,y; "
            "type→text; press→keys; hover→ref or both x,y; select→ref plus one "
            "of value/label/option_index; check→ref (+checked); drag→ref and "
            "target_ref; upload→ref and files; wait→ref or wait_text or "
            "wait_selector; get→ref (+get_target/attr); check_state→ref "
            "(+state_target)."
        ),
        json_schema_extra={"enum": list(BROWSER_ACTIONS)},
    )
    url: str | None = Field(
        default=None, description="Absolute URL to open (https://… or http://…); navigate."
    )
    max_elements: int | None = Field(
        default=None,
        ge=1,
        le=1000,
        description="Cap on interactive elements (default 200); snapshot.",
    )
    ref: str | None = Field(
        default=None, description='Element ref from a snapshot (e.g. "e5"); click/type.'
    )
    x: float | None = Field(default=None, description="Viewport x, when clicking by coordinate.")
    y: float | None = Field(default=None, description="Viewport y, when clicking by coordinate.")
    button: str = Field(default="left", description="Mouse button: left / middle / right; click.")
    double: bool = Field(default=False, description="Double click; click.")
    text: str | None = Field(
        default=None,
        description="Text to type into the focused element (or the one named by ref); type.",
    )
    submit: bool = Field(default=False, description="Press Enter after typing; type.")
    keys: str | None = Field(
        default=None,
        description=(
            "One named key: Enter / Tab / Escape / Backspace / Delete / ArrowUp / ArrowDown / "
            "ArrowLeft / ArrowRight / PageUp / PageDown / Home / End / Space; press."
        ),
    )
    delta_y: float = Field(
        default=0, description="Vertical wheel delta (positive scrolls down); scroll."
    )
    delta_x: float = Field(default=0, description="Horizontal wheel delta; scroll.")
    full_page: bool = Field(
        default=False, description="Capture beyond the viewport (whole page); screenshot."
    )
    level: str = Field(
        "all",
        description="Console level filter: all / error / warn / info / debug; console.",
    )
    include_exceptions: bool = Field(
        True, description="Include uncaught JS exceptions with their stack; console."
    )
    min_status: int = Field(400, ge=0, le=599, description="Lowest HTTP status to report; network.")
    include_failures: bool = Field(
        True, description="Include requests that never completed; network."
    )
    limit: int = Field(100, ge=1, le=200, description="Newest entries to return; console/network.")
    value: str | None = Field(default=None, description="Option VALUE to select; select.")
    option_label: str | None = Field(
        default=None, description="Visible option label to select; select."
    )
    option_index: int | None = Field(
        default=None, ge=0, description="Zero-based option index; select."
    )
    checked: bool = Field(
        default=True, description="Desired checkbox state (false unchecks); check."
    )
    target_ref: str | None = Field(
        default=None, description="The drop target ref; drag (with ref = the source)."
    )
    files: list[str] | None = Field(
        default=None, description="Absolute local file paths to attach; upload."
    )
    wait_text: str | None = Field(
        default=None, description="Visible page text to wait for (substring); wait."
    )
    wait_selector: str | None = Field(
        default=None, description="CSS selector to wait for (e.g. '#done'); wait."
    )
    timeout_s: float | None = Field(
        default=None,
        ge=0.1,
        le=120,
        description="Wait budget in seconds (default 5, cap 120); wait.",
    )
    get_target: str = Field(
        default="text",
        description="What to read: text / html / value / attr / rect / all; get.",
    )
    attr: str | None = Field(
        default=None, description="Attribute name when get_target='attr'; get."
    )
    state_target: str = Field(
        default="visible",
        description=(
            "State to test: visible / hidden / enabled / disabled / checked / "
            "unchecked / editable / focused; check_state."
        ),
    )


def _accepted(handler: BrowserTool) -> set[str]:
    """The parameter names this handler's ``_arun`` actually accepts."""
    parameters = inspect.signature(handler._arun).parameters
    return {name for name in parameters if name not in {"self", "session_id", "run_manager"}}


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _error(action: str, message: str) -> str:
    required = _REQUIRED.get(action, ())
    suffix = f" Required: {', '.join(required)}." if required else ""
    return f"Error: browser action='{action}': {message}.{suffix}"


class BrowserToolMerged(BrowserTool):
    """The model-facing ``browser`` tool over the seven common verbs."""

    name: str = "browser"
    description: str = (
        "Control the session's live browser page. Choose action, then pass that action's fields: "
        "navigate→url; snapshot→read page text plus [e5]-style refs; click→ref or both x,y; "
        "type→text (optional ref/submit); press→keys; scroll→delta_y; screenshot→full_page; "
        "console→read console + JS exceptions; network→read failed requests; "
        "hover→ref or x,y; select→ref + value/label/option_index; check→ref + checked; "
        "drag→ref + target_ref; upload→ref + files; wait→ref/wait_text/wait_selector "
        "(+timeout_s); get→ref + get_target (+attr); check_state→ref + state_target. "
        "Snapshot before acting; refs die on navigation."
    )
    args_schema: ArgsSchema | None = BrowserInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    def _unknown_action(self, action: str) -> str:
        if action == "evaluate":
            return (
                "Error: browser action='evaluate' is not part of this tool; use the separate "
                "browser_evaluate tool (available only when the escape hatch is enabled)."
            )
        return (
            f"Error: browser has unknown action '{action}'. "
            f"Available: {', '.join(BROWSER_ACTIONS)}."
        )

    async def _arun(self, action: str, **kwargs: Any) -> str | list[dict[str, Any]]:
        handler = _HANDLERS.get(action)
        if handler is None:
            return self._unknown_action(action)

        missing = [name for name in _REQUIRED.get(action, ()) if _is_missing(kwargs.get(name))]
        if action in ("click", "hover") and _is_missing(kwargs.get("ref")):
            if kwargs.get("x") is None or kwargs.get("y") is None:
                missing.append("ref or (x and y)")
        if action == "select":
            if _is_missing(kwargs.get("ref")):
                missing.append("ref")
            if (
                kwargs.get("value") is None
                and _is_missing(kwargs.get("option_label"))
                and kwargs.get("option_index") is None
            ):
                missing.append("value, option_label, or option_index")
        if action == "wait" and (
            _is_missing(kwargs.get("ref"))
            and _is_missing(kwargs.get("wait_text"))
            and _is_missing(kwargs.get("wait_selector"))
        ):
            missing.append("ref, wait_text, or wait_selector")
        if missing:
            return _error(action, f"missing required parameter(s): {', '.join(missing)}")

        accepted = _accepted(handler)
        payload = {
            name: value for name, value in kwargs.items() if name in accepted and value is not None
        }
        payload["session_id"] = kwargs.get("session_id", "")
        try:
            result = await handler._arun(**payload)
            if (
                isinstance(result, str)
                and not result.startswith("Error:")
                and action in _PAGE_CHANGING_ACTIONS
                and int(BROWSER_AGENT.get("auto_screenshot", 0) or 0)
                # "false" means the operator said NEVER attach media; an
                # auto-capture must respect it like every other media path.
                and MEDIA_PIPELINE.get("main_llm_native_multimodal") != "false"
            ):
                block = await resolve_manager().auto_screenshot_block(
                    kwargs.get("session_id", "") or "", kwargs.get("page")
                )
                if block is not None:
                    return [{"type": "text", "text": result}, block]
            return result
        except Exception as exc:  # noqa: BLE001 - tool boundary returns readable text
            return f"Error: browser action='{action}' failed: {type(exc).__name__}: {exc}"


__all__ = ["BROWSER_ACTIONS", "BrowserInput", "BrowserToolMerged"]
