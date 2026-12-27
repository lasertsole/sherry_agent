"""The merged ``desktop`` tool: one surface over the CUA verbs.

The model sees a single tool; this module validates the flat action-shaped
arguments, asks for first-use approval, delegates to :class:`DesktopService`
and optionally attaches a fresh screenshot after a state-changing verb.
"""

from __future__ import annotations

from typing import Any, cast

from langchain.agents.middleware.human_in_the_loop import (
    ActionRequest,
    HITLRequest,
    ReviewConfig,
)
from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from agent.tools.pub_base import SessionId
from config.features import DESKTOP_AGENT, MEDIA_PIPELINE

from .._service import DesktopService
from ._shared import MAIN_ONLY

DESKTOP_ACTIONS: tuple[str, ...] = (
    "screenshot",
    "get_state",
    "click",
    "drag",
    "type",
    "press_key",
    "scroll",
    "list_apps",
    "list_windows",
    "focus_app",
    "set_value",
    "check_state",
)

_STATE_CHANGING: frozenset[str] = frozenset(
    {"click", "drag", "type", "press_key", "scroll", "focus_app", "set_value"}
)

_REQUIRED: dict[str, tuple[str, ...]] = {
    "get_state": ("app",),
    "list_windows": ("app",),
    "focus_app": ("app",),
    "set_value": ("app", "index", "value"),
    "check_state": ("app", "index"),
}

#: Sessions already approved in this process. A rejected call is never cached.
_APPROVED_SESSIONS: set[str] = set()


class DesktopInput(BaseModel):
    """Flat arguments; only the fields named by ``action`` are consumed."""

    action: str = Field(
        description=(
            "One of: screenshot, get_state, click, drag, type, press_key, scroll, "
            "list_apps, list_windows, focus_app, set_value, check_state. "
            "get_state/list_windows/focus_app→app; click→index or both x,y; "
            "drag→from_index+to_index or four coordinates; type→text; "
            "press_key→key (+modifiers); scroll→direction (+amount,x,y); "
            "set_value→app,index,value; check_state→app,index (+state_target)."
        ),
        json_schema_extra={"enum": list(DESKTOP_ACTIONS)},
    )
    app: str | None = Field(
        default=None, description="Application/window title for semantic verbs."
    )
    window_id: int | None = Field(
        default=None, description="Which window of the app; omit for the first one."
    )
    index: int | None = Field(
        default=None, description="1-based element index from get_state ([e3] → 3)."
    )
    x: int | None = Field(default=None, description="Screen pixel x for click/scroll.")
    y: int | None = Field(default=None, description="Screen pixel y for click/scroll.")
    from_x: int | None = Field(default=None, description="Drag start pixel x.")
    from_y: int | None = Field(default=None, description="Drag start pixel y.")
    to_x: int | None = Field(default=None, description="Drag end pixel x.")
    to_y: int | None = Field(default=None, description="Drag end pixel y.")
    from_index: int | None = Field(default=None, description="Drag source element index.")
    to_index: int | None = Field(default=None, description="Drag target element index.")
    button: str = Field(default="left", description="Mouse button for click: left/right/middle.")
    clicks: int = Field(default=1, ge=1, le=3, description="Number of clicks.")
    text: str | None = Field(default=None, description="Text to type; type.")
    key: str | None = Field(
        default=None,
        description="Named key (Enter, Tab, Escape, ArrowLeft, Space…) or one character.",
    )
    modifiers: list[str] = Field(
        default_factory=list, description="Held keys for press_key: ctrl/alt/shift/win."
    )
    direction: str = Field(default="down", description="Scroll direction: up/down/left/right.")
    amount: int = Field(default=3, ge=1, le=50, description="Wheel steps; scroll.")
    value: str | None = Field(default=None, description="New element value; set_value.")
    state_target: str = Field(
        default="visible",
        description="State to test: visible/hidden/enabled/disabled/selected/checked/unchecked.",
    )
    region: list[int] | None = Field(
        default=None,
        description="Screenshot crop as [left, top, width, height]; screenshot.",
    )
    scale: float = Field(
        default=1.0, ge=0.1, le=1.0, description="Screenshot scale factor; screenshot."
    )
    session_id: SessionId = ""


def _require_int(value: Any) -> int:
    """An element index from the model payload (required by the action schema)."""
    if value is None:
        raise ValueError("index is required for this desktop action")
    return int(value)


def _missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


class DesktopToolMerged(BaseTool):
    """Model-facing CUA tool with first-use approval."""

    name: str = "desktop"
    description: str = (
        "Control native desktop applications (not web pages). Choose action: "
        "screenshot→capture the whole screen (optional region/scale); "
        "get_state→read the accessibility tree as [e1]-style elements; "
        "click→index or x,y; drag→from_index+to_index or four coordinates; "
        "type→text; press_key→key (+modifiers); scroll→direction (+amount,x,y); "
        "list_apps; list_windows→app; focus_app→app; set_value→app,index,value; "
        "check_state→app,index (+state_target). Read get_state/screenshot before "
        "acting and verify after. Requires system accessibility permission on macOS."
    )
    args_schema: ArgsSchema | None = DesktopInput
    metadata: dict[str, Any] | None = MAIN_ONLY

    def _run(self, *args: Any, **kwargs: Any) -> str:
        raise RuntimeError("desktop tools are asynchronous — invoke them through the agent graph")

    @staticmethod
    def _approve(action: str, kwargs: dict[str, Any], session_id: str) -> str | None:
        """Suspend once per session for an approval card; ``None`` means proceed."""
        if not int(DESKTOP_AGENT.get("require_approval", 1) or 0):
            return None
        key = session_id or "_anonymous"
        if key in _APPROVED_SESSIONS:
            return None
        preview = {
            name: kwargs[name]
            for name in ("app", "index", "x", "y", "text", "key", "value")
            if not _missing(kwargs.get(name))
        }
        request = HITLRequest(
            action_requests=[
                ActionRequest(
                    name="desktop",
                    args={"action": action, **preview},
                    description=f"Allow desktop automation ({action})? This controls a native app.",
                )
            ],
            review_configs=[
                ReviewConfig(action_name="desktop", allowed_decisions=["approve", "reject"])
            ],
        )
        response = interrupt(request)
        decisions = response.get("decisions", []) if isinstance(response, dict) else []
        decision = decisions[0].get("type") if decisions else ""
        if decision in ("approve", "yolo"):
            _APPROVED_SESSIONS.add(key)
            return None
        return f"Error: desktop action='{action}' was declined by the user"

    async def _arun(self, action: str, **kwargs: Any) -> str | list[dict[str, Any]]:
        service = DesktopService()
        if action not in DESKTOP_ACTIONS:
            return (
                f"Error: desktop has unknown action '{action}'. "
                f"Available: {', '.join(DESKTOP_ACTIONS)}."
            )

        missing = [name for name in _REQUIRED.get(action, ()) if _missing(kwargs.get(name))]
        if action == "click" and _missing(kwargs.get("index")):
            if kwargs.get("x") is None or kwargs.get("y") is None:
                missing.append("index or (x and y)")
        if action == "drag":
            if _missing(kwargs.get("from_index")) or _missing(kwargs.get("to_index")):
                if any(kwargs.get(name) is None for name in ("from_x", "from_y", "to_x", "to_y")):
                    missing.append("from_index+to_index or all four coordinates")
        if action == "type" and _missing(kwargs.get("text")):
            missing.append("text")
        if action == "press_key" and _missing(kwargs.get("key")):
            missing.append("key")
        if missing:
            return f"Error: desktop action='{action}': missing {', '.join(missing)}"

        session_id = str(kwargs.get("session_id", "") or "")
        declined = self._approve(action, kwargs, session_id)
        if declined is not None:
            return declined

        try:
            result = await self._dispatch(service, action, kwargs)
            if (
                action in _STATE_CHANGING
                and int(DESKTOP_AGENT.get("auto_screenshot", 0) or 0)
                and MEDIA_PIPELINE.get("main_llm_native_multimodal") != "false"
            ):
                captured = await service.screenshot()
                if isinstance(captured, tuple):
                    from agent.middlewares.media_pipeline.tool_media import native_image_content

                    return native_image_content(session_id, f"{result}\n{captured[0]}", captured[1])
            return result
        except Exception as exc:  # noqa: BLE001 - tool boundary returns readable text
            return f"Error: desktop action='{action}' failed: {type(exc).__name__}: {exc}"

    async def _dispatch(
        self, service: DesktopService, action: str, kwargs: dict[str, Any]
    ) -> str | list[dict[str, Any]]:
        app = kwargs.get("app")
        index = kwargs.get("index")
        window_id = kwargs.get("window_id")
        if action == "screenshot":
            region = kwargs.get("region")
            captured = await service.screenshot(
                app,
                window_id,
                cast("tuple[int, int, int, int]", tuple(int(v) for v in region))
                if region
                else None,
                float(kwargs.get("scale", 1.0)),
            )
            if isinstance(captured, tuple):
                from agent.middlewares.media_pipeline.tool_media import native_image_content

                return native_image_content(
                    str(kwargs.get("session_id", "") or ""), captured[0], captured[1]
                )
            return captured
        if action == "get_state":
            return await service.get_state(str(app), window_id)
        if action == "list_apps":
            return await service.list_apps()
        if action == "list_windows":
            return await service.list_windows(str(app))
        if action == "focus_app":
            return await service.focus_app(str(app), window_id)
        if action == "click":
            return await service.click(
                app=app,
                index=index,
                x=kwargs.get("x"),
                y=kwargs.get("y"),
                button=str(kwargs.get("button", "left")),
                clicks=int(kwargs.get("clicks", 1)),
            )
        if action == "drag":
            return await service.drag(
                app=app,
                from_index=kwargs.get("from_index"),
                to_index=kwargs.get("to_index"),
                from_x=kwargs.get("from_x"),
                from_y=kwargs.get("from_y"),
                to_x=kwargs.get("to_x"),
                to_y=kwargs.get("to_y"),
            )
        if action == "type":
            return await service.type(str(kwargs.get("text", "")))
        if action == "press_key":
            return await service.press_key(
                str(kwargs.get("key", "")), tuple(kwargs.get("modifiers", ()) or ())
            )
        if action == "scroll":
            return await service.scroll(
                str(kwargs.get("direction", "down")),
                int(kwargs.get("amount", 3)),
                kwargs.get("x"),
                kwargs.get("y"),
            )
        if action == "set_value":
            return await service.set_value(
                str(app), _require_int(index), str(kwargs.get("value", ""))
            )
        if action == "check_state":
            return await service.check_state(
                str(app), _require_int(index), str(kwargs.get("state_target", "visible"))
            )
        raise ValueError(f"unsupported desktop action {action!r}")


__all__ = ["DESKTOP_ACTIONS", "DesktopInput", "DesktopToolMerged"]
