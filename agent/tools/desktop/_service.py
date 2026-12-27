"""Verb implementations for the merged ``desktop`` tool.

The service caches one backend per process, applies the configured operation
budget to every call, saves screenshots under the gitignored runtime temp dir
and formats accessibility trees in the same ``[e3]`` shape as browser snapshots.
"""

from __future__ import annotations

import asyncio
import struct
import uuid
from pathlib import Path
from typing import Any

from config.features import DESKTOP_AGENT
from config.path import TEMP_DIR

from .backends.base import DesktopBackend, DesktopState
from .backends.factory import create_backend

_backend: DesktopBackend | None = None


def backend() -> DesktopBackend:
    global _backend
    if _backend is None:
        _backend = create_backend()
    return _backend


def reset_backend() -> None:
    """Drop the cached backend (tests and runtime reconfiguration)."""
    global _backend
    _backend = None


def set_backend(value: DesktopBackend | None) -> None:
    """Install a backend directly, bypassing platform probing."""
    global _backend
    _backend = value


async def _limited(awaitable: Any) -> Any:
    return await asyncio.wait_for(awaitable, timeout=float(DESKTOP_AGENT["op_timeout_s"]))


def _bool(value: bool) -> str:
    return "true" if value else "false"


def format_state(state: DesktopState) -> str:
    header = f"app: {state.app} (pid={state.pid})" if state.pid is not None else f"app: {state.app}"
    if state.window:
        header += f' window="{state.window}"'
    lines = [header, "elements:"]
    for index, element in enumerate(state.elements, 1):
        labels = [f"tag={element.tag}"]
        if element.name:
            labels.append(f"«{element.name}»")
        if element.value:
            labels.append(f"value={element.value!r}")
        labels.append(f"enabled={_bool(element.enabled)}")
        labels.append(f"visible={_bool(element.visible)}")
        if element.selected:
            labels.append("selected=true")
        if element.actions:
            labels.append(f"actions={','.join(element.actions)}")
        lines.append(f"  [e{index}] {' '.join(labels)}")
    if not state.elements:
        lines.append("  (no accessibility elements)")
    return "\n".join(lines)


def _png_size(payload: bytes) -> tuple[int, int]:
    if len(payload) >= 24 and payload[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", payload[16:24])
        return int(width), int(height)
    return 0, 0


async def _save_png(payload: bytes) -> Path:
    cap = int(DESKTOP_AGENT["screenshot_max_bytes"])
    if len(payload) > cap:
        raise ValueError(
            f"screenshot is {len(payload)} bytes, above the {cap}-byte desktop capture limit"
        )
    directory = TEMP_DIR / "desktop-captures"
    target = directory / f"capture-{uuid.uuid4().hex}.png"

    def work() -> None:
        directory.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)

    await asyncio.to_thread(work)
    return target


class DesktopService:
    """All desktop verbs, independent of the tool schema/HITL layer."""

    async def list_apps(self) -> str:
        apps = await _limited(backend().list_apps())
        lines = [f"apps ({len(apps)}):"]
        lines.extend(
            f"  {app.name}" + (f" (pid={app.pid})" if app.pid is not None else "") for app in apps
        )
        return "\n".join(lines)

    async def list_windows(self, app: str) -> str:
        windows = await _limited(backend().list_windows(app))
        lines = [f"windows for {app} ({len(windows)}):"]
        lines.extend(f"  [{w.id}] {w.title}" for w in windows)
        return "\n".join(lines)

    async def get_state(self, app: str, window_id: int | None = None) -> str:
        return format_state(await _limited(backend().get_state(app, window_id)))

    async def screenshot(
        self,
        app: str | None = None,
        window_id: int | None = None,
        region: tuple[int, int, int, int] | None = None,
        scale: float = 1.0,
    ) -> str | tuple[str, Path]:
        payload = await _limited(backend().screenshot(app, window_id, region, float(scale)))
        width, height = _png_size(payload)
        path = await _save_png(payload)
        size = f"{width}×{height}" if width and height else f"{len(payload)} bytes"
        text = f"desktop screenshot saved: {path} ({size})."
        return text, path

    async def click(
        self,
        *,
        app: str | None = None,
        index: int | None = None,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        clicks: int = 1,
    ) -> str:
        instance = backend()
        delay = float(DESKTOP_AGENT["click_delay_s"])
        if index is not None:
            if not app:
                raise ValueError("app is required when clicking an element index")
            result = await _limited(instance.click_element(app, int(index), delay))
        else:
            if x is None or y is None:
                raise ValueError("click needs index or both x and y")
            result = await _limited(instance.click(int(x), int(y), button, int(clicks), delay))
        return f"desktop click: {result}"

    async def drag(
        self,
        *,
        app: str | None = None,
        from_index: int | None = None,
        to_index: int | None = None,
        from_x: int | None = None,
        from_y: int | None = None,
        to_x: int | None = None,
        to_y: int | None = None,
    ) -> str:
        instance = backend()
        if from_index is not None and to_index is not None:
            if not app:
                raise ValueError("app is required when dragging element indices")
            result = await _limited(instance.drag_element(app, int(from_index), int(to_index)))
        else:
            if from_x is None or from_y is None or to_x is None or to_y is None:
                raise ValueError("drag needs from_index+to_index or all four coordinates")
            result = await _limited(
                instance.drag(
                    int(from_x),
                    int(from_y),
                    int(to_x),
                    int(to_y),
                )
            )
        return f"desktop drag: {result}"

    async def type(self, text: str) -> str:
        result = await _limited(backend().type_text(text))
        return f"desktop type: {result}"

    async def press_key(self, key: str, modifiers: tuple[str, ...] = ()) -> str:
        result = await _limited(backend().press_key(key, modifiers))
        return f"desktop press_key: {result}"

    async def scroll(self, direction: str, amount: int, x: int | None, y: int | None) -> str:
        result = await _limited(backend().scroll(direction, int(amount), x, y))
        return f"desktop scroll: {result}"

    async def set_value(self, app: str, index: int, value: str) -> str:
        result = await _limited(backend().set_value(app, int(index), value))
        return f"desktop set_value: {result}"

    async def check_state(self, app: str, index: int, target: str) -> str:
        value = await _limited(backend().check_state(app, int(index), target))
        return f"desktop check_state: {target}={_bool(bool(value))}"

    async def focus_app(self, app: str, window_id: int | None = None) -> str:
        result = await _limited(backend().focus_app(app, window_id))
        return f"desktop focus_app: {result}"
