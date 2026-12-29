"""Windows UIA backend (``pywinauto``), dynamically imported on first use."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ._semantic import SemanticBackend
from .base import AppInfo, DesktopState, UIElement, WindowInfo


def _desktop() -> Any:
    # optional Windows automation dependency, installed per host
    from pywinauto import Desktop  # pyright: ignore[reportMissingImports]

    return Desktop(backend="uia")


def _actions(element: Any) -> tuple[str, ...]:
    names = []
    for label, attribute in (
        ("invoke", "iface_invoke"),
        ("select", "iface_selection_item"),
        ("expand", "iface_expand_collapse"),
        ("value", "iface_value"),
    ):
        if getattr(element, attribute, None) is not None:
            names.append(label)
    return tuple(names)


def _elements(window: Any) -> list[UIElement]:
    elements: list[UIElement] = []
    for index, child in enumerate(window.descendants()):
        try:
            selected = bool(child.is_selected()) if hasattr(child, "is_selected") else False
            elements.append(
                UIElement(
                    index=index + 1,
                    tag=str(child.friendly_class_name()),
                    name=str(child.window_text()),
                    value=str(child.legacy_properties().get("Value", "") or ""),
                    enabled=bool(child.is_enabled()),
                    visible=bool(child.is_visible()),
                    selected=selected,
                    actions=_actions(child),
                )
            )
        except Exception:  # noqa: BLE001 - a stale UIA node must not kill the tree
            continue
    return elements


class WindowsBackend(SemanticBackend):
    name = "win32"

    def _window(self, app: str, window_id: int | str | None = None) -> Any:
        windows = _desktop().windows(title_re=f".*{app}.*")
        if not windows:
            raise ValueError(f"no window for application {app!r}")
        if window_id is None:
            return windows[0]
        for window in windows:
            if str(window.handle) == str(window_id):
                return window
        raise ValueError(f"no window with id {window_id!r} for {app!r}")

    async def list_apps(self) -> list[AppInfo]:
        def work() -> list[AppInfo]:
            apps: dict[int, AppInfo] = {}
            for window in _desktop().windows():
                try:
                    pid = int(window.process_id())
                except Exception:  # noqa: BLE001 - a closed window has no pid
                    continue
                apps.setdefault(pid, AppInfo(str(window.window_text()), pid))
            return list(apps.values())[: self._max_apps()]

        return await asyncio.to_thread(work)

    async def list_windows(self, app: str) -> list[WindowInfo]:
        def work() -> list[WindowInfo]:
            windows = _desktop().windows(title_re=f".*{app}.*")
            return [WindowInfo(w.handle, str(w.window_text()), app) for w in windows]

        return await asyncio.to_thread(work)

    async def get_state(self, app: str, window_id: int | str | None = None) -> DesktopState:
        def work() -> DesktopState:
            window = self._window(app, window_id)
            return self.finalize_state(
                app,
                _elements(window),
                window=str(window.window_text()),
                pid=int(window.process_id()),
            )

        return await asyncio.to_thread(work)

    async def click_element(self, app: str, index: int, delay_s: float = 0.0) -> dict:
        def work() -> dict:
            elements = self._window(app).descendants()
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range (1..{len(elements)})")
            elements[int(index) - 1].click_input()
            if delay_s:
                time.sleep(delay_s)
            return {"clicked_element": int(index), "app": app}

        return await asyncio.to_thread(work)

    async def drag_element(
        self, app: str, from_index: int, to_index: int, duration_s: float = 0.5
    ) -> dict:
        def work() -> dict:
            elements = self._window(app).descendants()
            if not 1 <= int(from_index) <= len(elements):
                raise ValueError(f"source index {from_index} is out of range")
            if not 1 <= int(to_index) <= len(elements):
                raise ValueError(f"target index {to_index} is out of range")
            elements[int(from_index) - 1].drag_mouse_input(elements[int(to_index) - 1])
            return {"dragged_element": [int(from_index), int(to_index)]}

        return await asyncio.to_thread(work)

    async def set_value(self, app: str, index: int, value: str) -> dict:
        def work() -> dict:
            elements = self._window(app).descendants()
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range")
            element = elements[int(index) - 1]
            if hasattr(element, "set_edit_text"):
                element.set_edit_text(str(value))
            else:
                element.iface_value.SetValue(str(value))
            return {"set_value": int(index), "app": app}

        return await asyncio.to_thread(work)

    async def check_state(self, app: str, index: int, target: str) -> bool:
        def work() -> bool:
            elements = self._window(app).descendants()
            if not 1 <= int(index) <= len(elements):
                raise ValueError(f"element index {index} is out of range")
            element = elements[int(index) - 1]
            name = str(target).strip().lower()
            if name == "visible":
                return bool(element.is_visible())
            if name == "hidden":
                return not bool(element.is_visible())
            if name == "enabled":
                return bool(element.is_enabled())
            if name == "disabled":
                return not bool(element.is_enabled())
            if name in ("selected", "checked") and hasattr(element, "is_selected"):
                return bool(element.is_selected())
            if name == "unchecked" and hasattr(element, "is_selected"):
                return not bool(element.is_selected())
            raise ValueError(f"unsupported state target {target!r}")

        return await asyncio.to_thread(work)

    async def focus_app(self, app: str, window_id: int | str | None = None) -> dict:
        def work() -> dict:
            window = self._window(app, window_id)
            window.set_focus()
            return {"focused": app, "title": str(window.window_text())}

        return await asyncio.to_thread(work)
