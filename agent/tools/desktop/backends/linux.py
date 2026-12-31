"""Linux AT-SPI backend (``pyatspi``), dynamically imported on first use."""

from __future__ import annotations

import asyncio
from typing import Any

from ._semantic import SemanticBackend
from .base import AppInfo, DesktopState, UIElement, WindowInfo


def _pyatspi() -> Any:
    # optional Linux accessibility dependency (AT-SPI), installed per host
    from ._semantic import ensure_pyatspi_path

    ensure_pyatspi_path()
    import pyatspi  # pyright: ignore[reportMissingImports]

    return pyatspi


def _text_value(node: Any, name: str) -> str:
    """Read an editable/text node's value, distinct from its accessible name."""
    try:
        iface = node.queryText()
        if iface is None:
            return ""
        count = int(getattr(iface, "characterCount", -1))
        value = str(iface.getText(0, count if count >= 0 else -1) or "")
        if value.strip() and value != name:
            return value
    except Exception:  # noqa: BLE001 - not every node exposes the Text interface
        return ""
    return ""


def _state(atspi: Any, node: Any, state: str) -> bool:
    flag = getattr(atspi, state, None)
    if flag is None:
        return True
    try:
        return bool(node.getState().contains(flag))
    except Exception:  # noqa: BLE001 - not every node reports this state
        return True


def _elements(atspi: Any, node: Any) -> list[UIElement]:
    result: list[UIElement] = []
    stack = [node]
    while stack:
        current = stack.pop(0)
        try:
            actions = ()
            action_iface = current.queryAction()
            if action_iface is not None:
                actions = tuple(str(action_iface.getName(i)) for i in range(action_iface.nActions))
        except Exception:  # noqa: BLE001 - action interface is optional
            actions = ()
        tag = str(current.getRoleName() or "element")
        name = str(current.name or "")
        result.append(
            UIElement(
                index=len(result) + 1,
                tag=tag,
                name=name,
                value=_text_value(current, name),
                enabled=_state(atspi, current, "STATE_ENABLED"),
                visible=_state(atspi, current, "STATE_VISIBLE"),
                selected=_state(atspi, current, "STATE_SELECTED"),
                actions=actions,
                node=current,
            )
        )
        try:
            stack.extend(current.getChildAtIndex(i) for i in range(current.getChildCount()))
        except Exception:  # noqa: BLE001 - a subtree may vanish mid-walk
            continue
    return result


class LinuxBackend(SemanticBackend):
    name = "linux"

    def _find_app(self, name: str) -> tuple[Any, Any]:
        atspi = _pyatspi()
        desktop = atspi.Registry.getDesktop(0)
        for app in desktop:
            if str(app.name or "").lower() == name.lower():
                return atspi, app
        raise ValueError(f"no AT-SPI application named {name!r}")

    async def list_apps(self) -> list[AppInfo]:
        def work() -> list[AppInfo]:
            apps = []
            for app in _pyatspi().Registry.getDesktop(0):
                if app.name:
                    apps.append(AppInfo(str(app.name)))
            return apps[: self._max_apps()]

        return await asyncio.to_thread(work)

    async def list_windows(self, app: str) -> list[WindowInfo]:
        def work() -> list[WindowInfo]:
            _, native = self._find_app(app)
            windows = []
            for index, child in enumerate(native):
                if (
                    "frame" in str(child.getRoleName() or "").lower()
                    or "window" in str(child.getRoleName() or "").lower()
                ):
                    windows.append(WindowInfo(index, str(child.name or ""), app))
            return windows

        return await asyncio.to_thread(work)

    async def get_state(self, app: str, window_id: int | str | None = None) -> DesktopState:
        def work() -> DesktopState:
            _, native = self._find_app(app)
            target = native[int(window_id or 0)] if window_id is not None else native
            elements = _elements(_pyatspi(), target)
            return self.finalize_state(
                app,
                elements,
                window=str(getattr(target, "name", "") or ""),
            )

        return await asyncio.to_thread(work)

    async def click_element(self, app: str, index: int, delay_s: float = 0.0) -> dict:
        def work() -> dict:
            _, native = self._find_app(app)
            elements = _elements(_pyatspi(), native)
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range")
            elements[int(index) - 1].node.queryAction().doAction(0)
            return {"clicked_element": int(index), "app": app}

        return await asyncio.to_thread(work)

    async def drag_element(
        self, app: str, from_index: int, to_index: int, duration_s: float = 0.5
    ) -> dict:
        def work() -> tuple[int, int, int, int]:
            atspi, native = self._find_app(app)
            elements = _elements(atspi, native)
            points = []
            for index in (int(from_index), int(to_index)):
                if not 1 <= index <= len(elements):
                    raise ValueError(f"element index {index} is out of range")
                extents = elements[index - 1].node.queryComponent().getExtents(0)
                points.extend(
                    (int(extents.x + extents.width / 2), int(extents.y + extents.height / 2))
                )
            return points[0], points[1], points[2], points[3]

        x1, y1, x2, y2 = await asyncio.to_thread(work)
        await self.drag(x1, y1, x2, y2, duration_s)
        return {"dragged_element": [int(from_index), int(to_index)]}

    async def set_value(self, app: str, index: int, value: str) -> dict:
        def work() -> dict:
            _, native = self._find_app(app)
            elements = _elements(_pyatspi(), native)
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range")
            elements[int(index) - 1].node.queryEditableText().setTextContents(str(value))
            return {"set_value": int(index), "app": app}

        return await asyncio.to_thread(work)

    async def check_state(self, app: str, index: int, target: str) -> bool:
        def work() -> bool:
            atspi, native = self._find_app(app)
            elements = _elements(atspi, native)
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range")
            element = elements[int(index) - 1]
            name = str(target).strip().lower()
            if name in ("visible", "hidden"):
                visible = element.visible
                return visible if name == "visible" else not visible
            if name in ("enabled", "disabled"):
                enabled = element.enabled
                return enabled if name == "enabled" else not enabled
            raise ValueError(f"unsupported state target {target!r}")

        return await asyncio.to_thread(work)

    async def focus_app(self, app: str, window_id: int | str | None = None) -> dict:
        def work() -> dict:
            _, native = self._find_app(app)
            if window_id is not None:
                window = native[int(window_id)]
            else:
                window = next(
                    (
                        child
                        for child in native
                        if "frame" in str(child.getRoleName() or "").lower()
                        or "window" in str(child.getRoleName() or "").lower()
                    ),
                    native,
                )
            window.queryComponent().grabFocus()
            return {"focused": app}

        return await asyncio.to_thread(work)
