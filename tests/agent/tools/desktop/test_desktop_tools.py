"""CUA desktop tool: opt-in gating, verb dispatch, approval and backend fallback."""

from __future__ import annotations
from tests.agent.tools._helpers import json_schema
from tests.agent.tools._helpers import meta
from collections.abc import Iterator

import struct
from typing import Any

import pytest

from agent.tools import _MAIN_TOOLS_BUILDERS
from agent.tools.desktop import (
    DESKTOP_ACTIONS,
    DesktopToolMerged,
    build_desktop_tools,
)
from agent.tools.desktop._service import format_state, reset_backend, set_backend
from agent.tools.desktop.backends.base import (
    AppInfo,
    DesktopBackend,
    DesktopState,
    UIElement,
    WindowInfo,
)
from agent.tools.desktop.backends.factory import create_backend
from agent.tools.desktop.backends.pixel import PixelBackend, _resolve_key
from config.features import DESKTOP_AGENT

pytestmark = [pytest.mark.unit]

_SESSION = "sess-desktop-tools"


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", 0)

    header = struct.pack(">IIBBBBB", 2, 3, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


class FakeBackend(DesktopBackend):
    name = "fake"
    calls: list[tuple[str, tuple[Any, ...]]]

    def __init__(self) -> None:
        self.calls = []
        self.approval_asked: list[str] = []

    @property
    def semantic(self) -> bool:
        return True

    async def list_apps(self) -> list[AppInfo]:
        self.calls.append(("list_apps", ()))
        return [AppInfo("Notes", 42)]

    async def list_windows(self, app: str) -> list[WindowInfo]:
        self.calls.append(("list_windows", (app,)))
        return [WindowInfo(1, "Untitled", app)]

    async def get_state(self, app: str, window_id: int | str | None = None) -> DesktopState:
        self.calls.append(("get_state", (app, window_id)))
        return DesktopState(
            app,
            window="Untitled",
            pid=42,
            elements=(UIElement(1, "button", "Save", enabled=True, actions=("invoke",)),),
        )

    async def screenshot(self, app=None, window_id=None, region=None, scale=1.0) -> bytes:
        self.calls.append(("screenshot", (app, region, scale)))
        return _png()

    async def click(self, x, y, button="left", clicks=1, delay_s=0.0) -> dict:
        self.calls.append(("click", (x, y, button)))
        return {"clicked": True}

    async def click_element(self, app, index, delay_s=0.0) -> dict:
        self.calls.append(("click_element", (app, index)))
        return {"clicked_element": index}

    async def type_text(self, text: str) -> dict:
        self.calls.append(("type_text", (text,)))
        return {"typed_chars": len(text)}

    async def press_key(self, key: str, modifiers: tuple[str, ...] = ()) -> dict:
        self.calls.append(("press_key", (key, modifiers)))
        return {"pressed": key}

    async def check_state(self, app, index, target: str) -> bool:
        self.calls.append(("check_state", (app, index, target)))
        return True


@pytest.fixture()
def fake_backend() -> Iterator[FakeBackend]:
    instance = FakeBackend()
    set_backend(instance)
    yield instance
    reset_backend()


@pytest.fixture(autouse=True)
def _desktop_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(DESKTOP_AGENT, "enabled", 1)
    monkeypatch.setitem(DESKTOP_AGENT, "require_approval", 0)
    monkeypatch.setitem(DESKTOP_AGENT, "auto_screenshot", 0)


def test_config_defaults_and_registration() -> None:
    assert DESKTOP_AGENT["enabled"] == 1
    assert DESKTOP_AGENT["state_max_elements"] == 200
    assert DESKTOP_AGENT["state_max_text_chars"] == 140
    assert DESKTOP_AGENT["backend_hint_env_var"] == "SHERRY_DESKTOP_BACKEND"
    assert build_desktop_tools in _MAIN_TOOLS_BUILDERS


def test_opt_in_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(DESKTOP_AGENT, "enabled", 0)
    assert build_desktop_tools() == []
    from skills.loader import _feature_off_skill_names

    assert "desktop" in _feature_off_skill_names()


def test_skill_visible_when_enabled() -> None:
    from skills.loader import _feature_off_skill_names

    assert "desktop" not in _feature_off_skill_names()


def test_schema_and_metadata() -> None:
    tools = build_desktop_tools()
    assert len(tools) == 1
    tool = tools[0]
    assert tool.name == "desktop"
    assert meta(tool)["scope"] == "main_only"
    assert set(json_schema(tool.args_schema)["properties"]["action"]["enum"]) == set(
        DESKTOP_ACTIONS
    )


@pytest.mark.asyncio
async def test_unknown_action_and_missing_parameters(fake_backend: FakeBackend) -> None:
    tool = DesktopToolMerged()
    assert "unknown action" in str(await tool._arun(action="nope"))
    assert "missing" in str(await tool._arun(action="get_state"))
    assert "missing" in str(await tool._arun(action="click", x=10))
    assert not fake_backend.calls


@pytest.mark.asyncio
async def test_dispatch_verbs(fake_backend: FakeBackend) -> None:
    tool = DesktopToolMerged()
    assert "Notes" in str(await tool._arun(action="list_apps", session_id=_SESSION))
    assert "Untitled" in str(await tool._arun(action="get_state", app="Notes", session_id=_SESSION))
    assert "clicked" in str(await tool._arun(action="click", index=1, app="Notes"))
    assert "typed_chars" in str(await tool._arun(action="type", text="hello"))
    assert "pressed" in str(await tool._arun(action="press_key", key="Enter"))
    assert "true" in str(await tool._arun(action="check_state", app="Notes", index=1))
    assert ("click_element", ("Notes", 1)) in fake_backend.calls


@pytest.mark.asyncio
async def test_screenshot_saves_png(fake_backend: FakeBackend) -> None:
    result = await DesktopToolMerged()._arun(action="screenshot", session_id=_SESSION)
    text = result if isinstance(result, str) else " ".join(str(block) for block in result)
    assert "desktop screenshot saved:" in text
    assert "2×3" in text
    assert ("screenshot", (None, None, 1.0)) in fake_backend.calls


@pytest.mark.asyncio
async def test_approval_reject_stops_before_backend(
    monkeypatch: pytest.MonkeyPatch, fake_backend: FakeBackend
) -> None:
    monkeypatch.setitem(DESKTOP_AGENT, "require_approval", 1)
    monkeypatch.setattr(
        "agent.tools.desktop.tools.desktop_merged.interrupt",
        lambda _request: {"decisions": [{"type": "reject"}]},
    )
    result = await DesktopToolMerged()._arun(action="list_apps", session_id=_SESSION)
    assert "declined" in str(result)
    assert not fake_backend.calls


@pytest.mark.asyncio
async def test_approval_asked_once_per_session(
    monkeypatch: pytest.MonkeyPatch, fake_backend: FakeBackend
) -> None:
    monkeypatch.setitem(DESKTOP_AGENT, "require_approval", 1)
    asked: list[str] = []

    def approve(request: Any) -> dict:
        asked.append(request["action_requests"][0]["args"]["action"])
        return {"decisions": [{"type": "approve"}]}

    monkeypatch.setattr("agent.tools.desktop.tools.desktop_merged.interrupt", approve)
    tool = DesktopToolMerged()
    await tool._arun(action="list_apps", session_id=_SESSION)
    await tool._arun(action="list_apps", session_id=_SESSION)
    assert asked == ["list_apps"]


def test_state_formatting_clips_and_indexes() -> None:
    state = DesktopState(
        "Notes",
        window="Untitled",
        pid=7,
        elements=(
            UIElement(9, "button", "Save", value="x", actions=("invoke",)),
            UIElement(10, "edit", "Body"),
        ),
    )
    text = format_state(state)
    assert "app: Notes (pid=7)" in text
    assert "[e1] tag=button «Save»" in text
    assert "[e2] tag=edit" in text
    assert "actions=invoke" in text


def test_factory_fallback_and_pinning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(DESKTOP_AGENT, "backend_hint", "pixel")
    assert isinstance(create_backend(), PixelBackend)
    monkeypatch.setitem(DESKTOP_AGENT, "backend_hint", "win32")
    with pytest.raises(RuntimeError, match="not installed"):
        create_backend()


def test_key_resolution() -> None:
    class Key:
        enter = "ENTER"
        esc = "ESC"
        ctrl = "CTRL"

    assert _resolve_key("Enter", Key) == "ENTER"
    assert _resolve_key("Escape", Key) == "ESC"
    assert _resolve_key("a", Key) == "a"
    with pytest.raises(ValueError, match="unsupported key"):
        _resolve_key("F13", Key)


@pytest.mark.asyncio
async def test_pixel_linux_windows_and_focus(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.tools.desktop.backends import pixel

    monkeypatch.setattr(pixel.sys, "platform", "linux")
    monkeypatch.setattr(
        pixel,
        "_x11_windows",
        lambda: [(101, "Sherry Notes"), (102, "Other Window")],
    )
    focused: list[int] = []

    def focus(window_id: int) -> bool:
        focused.append(window_id)
        return True

    monkeypatch.setattr(pixel, "_x11_focus_window", focus)
    backend = PixelBackend()
    windows = await backend.list_windows("notes")
    assert windows == [WindowInfo(id=101, title="Sherry Notes", app="notes")]
    result = await backend.focus_app("Sherry Notes")
    assert result == {"focused": "Sherry Notes", "title": "Sherry Notes"}
    assert focused == [101]
    await backend.focus_app("Other Window", 102)
    assert focused[-1] == 102
    with pytest.raises(ValueError, match="no window"):
        await backend.focus_app("Missing")
