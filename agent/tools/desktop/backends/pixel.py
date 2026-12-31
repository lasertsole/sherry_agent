"""Level-1 pixel backend: screenshots, coordinate input and keyboard injection.

Every third-party import is deferred to the call that needs it. That keeps the
opt-in-off server free of display libraries, and it lets a display-less CI
still import, lint and unit-test this module with mocked factories.
"""

from __future__ import annotations

import asyncio
import io
import os
import sys
from typing import Any

from .base import AppInfo, DesktopBackend, WindowInfo

_KEY_NAMES = {
    "enter": "enter",
    "return": "enter",
    "tab": "tab",
    "escape": "esc",
    "esc": "esc",
    "backspace": "backspace",
    "delete": "delete",
    "arrowup": "up",
    "up": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "pageup": "page_up",
    "pagedown": "page_down",
    "home": "home",
    "end": "end",
    "space": "space",
}
_MODIFIER_NAMES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "cmd",
    "super": "cmd",
    "cmd": "cmd",
}


def _pyautogui() -> Any:
    import pyautogui

    return pyautogui


def _mss() -> Any:
    import mss

    return mss


def _keyboard() -> tuple[Any, Any]:
    from pynput.keyboard import Controller, Key

    return Controller(), Key


def _psutil() -> Any:
    import psutil

    return psutil


def _pygetwindow() -> Any:
    import pygetwindow

    return pygetwindow


def _x11_window_title(display: Any, window: Any) -> str:
    """Best-effort X11 title: EWMH UTF-8 name, legacy WM_NAME, then Xlib."""
    from Xlib import X

    for atom_name in ("_NET_WM_NAME", "WM_NAME"):
        try:
            atom = display.intern_atom(atom_name)
            prop = window.get_full_property(atom, X.AnyPropertyType)
            if prop is None or not prop.value:
                continue
            value = prop.value
            if isinstance(value, bytes):
                return value.decode("utf-8", "replace").strip()
            return str(value).strip()
        except Exception:  # noqa: BLE001 - one malformed window must not fail the scan
            continue
    try:
        return str(window.get_wm_name() or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _x11_windows() -> list[tuple[int, str]]:
    """All top-level X11 windows with a non-empty title, as (id, title)."""
    from Xlib import X, display

    connection = display.Display()
    try:
        root = connection.screen().root
        prop = root.get_full_property(connection.intern_atom("_NET_CLIENT_LIST"), X.AnyPropertyType)
        ids = [int(value) for value in prop.value] if prop is not None and prop.value else []
        if not ids:
            ids = [int(child.id) for child in root.query_tree().children]
        windows: list[tuple[int, str]] = []
        for window_id in ids:
            try:
                window = connection.create_resource_object("window", window_id)
                title = _x11_window_title(connection, window)
            except Exception:  # noqa: BLE001 - the window can vanish mid-scan
                continue
            if title:
                windows.append((window_id, title))
        return windows
    finally:
        connection.close()


def _x11_focus_window(window_id: int) -> bool:
    """Raise and focus one X11 window through EWMH plus direct input focus."""
    from Xlib import X, display
    from Xlib.protocol import event

    connection = display.Display()
    try:
        window = connection.create_resource_object("window", int(window_id))
        root = connection.screen().root
        window.raise_window()
        message = event.ClientMessage(
            window=window,
            client_type=connection.intern_atom("_NET_ACTIVE_WINDOW"),
            data=(32, [1, X.CurrentTime, 0, 0, 0]),
        )
        root.send_event(
            message,
            event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask,
        )
        connection.sync()
        window.set_input_focus(X.RevertToParent, X.CurrentTime)
        connection.sync()
        return True
    except Exception:  # noqa: BLE001 - surface an actionable error to the caller
        return False
    finally:
        connection.close()


def _resolve_key(key: str, key_class: Any) -> Any:
    name = str(key).strip().lower()
    attr = _KEY_NAMES.get(name)
    if attr is not None:
        return getattr(key_class, attr)
    if len(name) == 1:
        return name
    raise ValueError(f"unsupported key {key!r}; use a named key or a single character")


def _png(payload: bytes, scale: float) -> bytes:
    if scale >= 1.0:
        return payload
    from PIL import Image

    with Image.open(io.BytesIO(payload)) as image:
        resized = image.resize(
            (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
        )
        out = io.BytesIO()
        resized.save(out, format="PNG")
        return out.getvalue()


class PixelBackend(DesktopBackend):
    """Cross-platform level-1 control; semantic verbs stay unavailable."""

    name = "pixel"

    async def list_apps(self) -> list[AppInfo]:
        def work() -> list[AppInfo]:
            psutil = _psutil()
            apps: list[AppInfo] = []
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    info = proc.info
                except Exception:  # noqa: BLE001 - a process may exit mid-scan
                    continue
                if info.get("name"):
                    apps.append(AppInfo(str(info["name"]), int(info["pid"])))
            return apps[: self._max_apps()]

        return await asyncio.to_thread(work)

    @staticmethod
    def _max_apps() -> int:
        from config.features import DESKTOP_AGENT

        return int(DESKTOP_AGENT["state_max_elements"])

    async def list_windows(self, app: str) -> list[WindowInfo]:
        def work() -> list[WindowInfo]:
            if sys.platform.startswith("linux"):
                wanted = str(app).strip().lower()
                return [
                    WindowInfo(id=window_id, title=title, app=app)
                    for window_id, title in _x11_windows()
                    if not wanted or wanted in title.lower()
                ]
            windows = _pygetwindow().getWindowsWithTitle(app)
            return [WindowInfo(id=i, title=w.title, app=app) for i, w in enumerate(windows)]

        return await asyncio.to_thread(work)

    async def screenshot(
        self,
        app: str | None = None,
        window_id: int | str | None = None,
        region: tuple[int, int, int, int] | None = None,
        scale: float = 1.0,
    ) -> bytes:
        def work() -> bytes:
            mss = _mss()
            display = os.environ.get("DISPLAY")
            kwargs = {"display": display} if sys.platform.startswith("linux") and display else {}
            with mss.mss(**kwargs) as capture:
                if region is None:
                    area = capture.monitors[0]
                else:
                    left, top, width, height = region
                    area = {
                        "left": int(left),
                        "top": int(top),
                        "width": int(width),
                        "height": int(height),
                    }
                shot = capture.grab(area)
                return _png(mss.tools.to_png(shot.rgb, shot.size), scale)

        return await asyncio.to_thread(work)

    async def click(
        self, x: int, y: int, button: str = "left", clicks: int = 1, delay_s: float = 0.0
    ) -> dict:
        def work() -> dict:
            pyautogui = _pyautogui()
            pyautogui.click(int(x), int(y), button=button, clicks=max(1, int(clicks)))
            if delay_s:
                pyautogui.sleep(delay_s)
            return {"clicked": True, "x": int(x), "y": int(y), "button": button}

        return await asyncio.to_thread(work)

    async def drag(
        self, from_x: int, from_y: int, to_x: int, to_y: int, duration_s: float = 0.5
    ) -> dict:
        def work() -> dict:
            pyautogui = _pyautogui()
            pyautogui.moveTo(int(from_x), int(from_y))
            pyautogui.dragTo(int(to_x), int(to_y), duration=max(0.0, duration_s))
            return {"dragged": True, "to": {"x": int(to_x), "y": int(to_y)}}

        return await asyncio.to_thread(work)

    async def type_text(self, text: str) -> dict:
        def work() -> dict:
            controller, _ = _keyboard()
            controller.type(str(text))
            return {"typed_chars": len(str(text))}

        return await asyncio.to_thread(work)

    async def press_key(self, key: str, modifiers: tuple[str, ...] = ()) -> dict:
        def work() -> dict:
            controller, key_class = _keyboard()
            held = []
            for modifier in modifiers:
                attr = _MODIFIER_NAMES.get(str(modifier).strip().lower())
                if attr is None:
                    raise ValueError(f"unsupported modifier {modifier!r}")
                item = getattr(key_class, attr)
                held.append(item)
                controller.press(item)
            try:
                controller.press(_resolve_key(key, key_class))
                controller.release(_resolve_key(key, key_class))
            finally:
                for item in reversed(held):
                    controller.release(item)
            return {"pressed": key, "modifiers": list(modifiers)}

        return await asyncio.to_thread(work)

    async def scroll(self, direction: str, amount: int, x: int | None, y: int | None) -> dict:
        def work() -> dict:
            pyautogui = _pyautogui()
            if x is not None and y is not None:
                pyautogui.moveTo(int(x), int(y))
            steps = max(1, int(amount))
            direction_name = str(direction).strip().lower()
            if direction_name == "down":
                pyautogui.scroll(-steps)
            elif direction_name == "up":
                pyautogui.scroll(steps)
            elif direction_name == "left":
                pyautogui.hscroll(-steps)
            elif direction_name == "right":
                pyautogui.hscroll(steps)
            else:
                raise ValueError(f"unsupported scroll direction {direction!r}")
            return {"scrolled": direction_name, "amount": steps}

        return await asyncio.to_thread(work)

    async def focus_app(self, app: str, window_id: int | str | None = None) -> dict:
        def work() -> dict:
            if sys.platform.startswith("linux"):
                wanted = str(app).strip().lower()
                windows = _x11_windows()
                matches = [
                    (wid, title) for wid, title in windows if not wanted or wanted in title.lower()
                ]
                if not matches:
                    raise ValueError(f"no window titled {app!r}")
                target = matches[0]
                if window_id is not None:
                    wanted_id = str(window_id)
                    by_id = next((item for item in windows if str(item[0]) == wanted_id), None)
                    if by_id is not None:
                        target = by_id
                    else:
                        try:
                            target = windows[int(window_id)]
                        except (ValueError, IndexError) as exc:
                            raise ValueError(f"window_id {window_id!r} is out of range") from exc
                if not _x11_focus_window(target[0]):
                    raise ValueError(f"could not focus window {target[0]}: {target[1]!r}")
                return {"focused": app, "title": target[1]}
            windows = _pygetwindow().getWindowsWithTitle(app)
            if not windows:
                raise ValueError(f"no window titled {app!r}")
            window = windows[int(window_id or 0)]
            window.activate()
            return {"focused": app, "title": window.title}

        return await asyncio.to_thread(work)
