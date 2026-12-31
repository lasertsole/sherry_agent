"""macOS Accessibility backend (``atomacos``), dynamically imported on first use."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ._semantic import SemanticBackend
from .base import AppInfo, DesktopState, UIElement, WindowInfo


def _atomacos() -> Any:
    # optional macOS accessibility dependency, installed per host
    import atomacos  # pyright: ignore[reportMissingImports]

    return atomacos


def _app(name: str) -> Any:
    module = _atomacos()
    found = None
    for lookup in (module.getAppRefByLocalizedName, module.getAppRefByBundleId):
        try:
            found = lookup(name)
        except Exception:  # noqa: BLE001 - one lookup style may not match this app
            continue
        if found is not None:
            return found
    # A script/Tk fixture may run under a generic process name while its window
    # carries the requested title; match the AX window title as a fallback.
    wanted = name.casefold()
    try:
        running = module.getRunningApps()
    except Exception:  # noqa: BLE001 - inaccessible app list means no match
        running = []
    for app in running:
        try:
            windows = getattr(app, "AXWindows", ()) or ()
            if any(wanted in str(getattr(w, "AXTitle", "") or "").casefold() for w in windows):
                return app
        except Exception:  # noqa: BLE001 - skip an app whose AX tree vanished
            continue
    raise ValueError(f"no running application named {name!r}")


def _walk(node: Any, index_start: int) -> list[UIElement]:
    result: list[UIElement] = []
    stack = [node]
    while stack:
        current = stack.pop(0)
        role = str(getattr(current, "AXRole", "element") or "element")
        title = getattr(current, "AXTitle", "") or ""
        value = getattr(current, "AXValue", "") or ""
        actions = getattr(current, "AXActions", ()) or ()
        result.append(
            UIElement(
                index=index_start + len(result),
                tag=str(role).removeprefix("AX"),
                name=str(title),
                value=str(value),
                enabled=bool(getattr(current, "AXEnabled", True)),
                visible=not bool(getattr(current, "AXHidden", False)),
                actions=tuple(str(action) for action in actions),
                node=current,
            )
        )
        children = getattr(current, "AXChildren", ()) or ()
        stack.extend(children)
    return result


class MacBackend(SemanticBackend):
    name = "darwin"

    async def list_apps(self) -> list[AppInfo]:
        def work() -> list[AppInfo]:
            module = _atomacos()
            apps = []
            for app in module.getRunningApps():
                name = str(getattr(app, "AXTitle", "") or getattr(app, "localizedName", ""))
                if name:
                    apps.append(AppInfo(name))
            return apps[: self._max_apps()]

        return await asyncio.to_thread(work)

    async def list_windows(self, app: str) -> list[WindowInfo]:
        def work() -> list[WindowInfo]:
            windows = getattr(_app(app), "AXWindows", ()) or ()
            return [
                WindowInfo(i, str(getattr(w, "AXTitle", "")), app) for i, w in enumerate(windows)
            ]

        return await asyncio.to_thread(work)

    async def get_state(self, app: str, window_id: int | str | None = None) -> DesktopState:
        def work() -> DesktopState:
            native = _app(app)
            windows = getattr(native, "AXWindows", ()) or ()
            window = windows[int(window_id or 0)] if windows else native
            elements = _walk(window, 1)
            window_title = str(getattr(window, "AXTitle", "") or "")
            return self.finalize_state(app, elements, window=window_title)

        return await asyncio.to_thread(work)

    async def click_element(self, app: str, index: int, delay_s: float = 0.0) -> dict:
        def work() -> dict:
            elements = _walk(_app(app), 1)
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range")
            target = elements[int(index) - 1].node
            if target is None:
                raise ValueError(f"element index {index} has no clickable node")
            target.AXPress()
            if delay_s:
                time.sleep(delay_s)
            return {"clicked_element": int(index), "app": app}

        return await asyncio.to_thread(work)

    async def drag_element(
        self, app: str, from_index: int, to_index: int, duration_s: float = 0.5
    ) -> dict:
        def work() -> tuple[int, int, int, int]:
            elements = _walk(_app(app), 1)
            points = []
            for index in (int(from_index), int(to_index)):
                if not 1 <= index <= len(elements):
                    raise ValueError(f"element index {index} is out of range")
                node = elements[index - 1].node
                position = node.AXPosition
                size = node.AXSize
                points.extend((int(position.x + size.width / 2), int(position.y + size.height / 2)))
            return points[0], points[1], points[2], points[3]

        x1, y1, x2, y2 = await asyncio.to_thread(work)
        await self.drag(x1, y1, x2, y2, duration_s)
        return {"dragged_element": [int(from_index), int(to_index)]}

    async def set_value(self, app: str, index: int, value: str) -> dict:
        def work() -> dict:
            elements = _walk(_app(app), 1)
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range")
            target = elements[int(index) - 1].node
            if target is None:
                raise ValueError(f"element index {index} has no settable node")
            target.AXValue = str(value)
            return {"set_value": int(index), "app": app}

        return await asyncio.to_thread(work)

    async def check_state(self, app: str, index: int, target: str) -> bool:
        def work() -> bool:
            node = _walk(_app(app), 1)[int(index) - 1].node
            name = str(target).strip().lower()
            if node is None:
                raise ValueError(f"element index {index} has no state")
            if name == "visible":
                return not bool(getattr(node, "AXHidden", False))
            if name == "hidden":
                return bool(getattr(node, "AXHidden", False))
            if name in ("enabled", "disabled"):
                enabled = bool(getattr(node, "AXEnabled", True))
                return enabled if name == "enabled" else not enabled
            raise ValueError(f"unsupported state target {target!r}")

        return await asyncio.to_thread(work)

    async def focus_app(self, app: str, window_id: int | str | None = None) -> dict:
        def work() -> dict:
            native = _app(app)
            activator = getattr(native, "activate", None)
            if callable(activator):
                activator()
            return {"focused": app}

        return await asyncio.to_thread(work)
