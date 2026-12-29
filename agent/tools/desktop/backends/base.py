"""Platform-neutral CUA backend contract and the small value objects it moves.

Every verb the model can call maps to one method here. Level-1 (pixel) methods
are universal; level-2 (semantic) methods raise a readable ``RuntimeError`` in
the pixel-only backend and are overridden by the platform accessibility
backends. Nothing in this package imports a desktop library at module scope:
imports happen inside the methods so an opt-in-off server pays no import cost
and a machine without the optional accessibility package still boots.
"""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AppInfo:
    """One running application (L3)."""

    name: str
    pid: int | None = None
    window: str = ""


@dataclass(frozen=True)
class WindowInfo:
    """One window of an application (L3)."""

    id: int | str
    title: str
    app: str


@dataclass(frozen=True)
class UIElement:
    """One accessibility node (L2), indexed for the model as ``[e3]``."""

    index: int
    tag: str
    name: str
    value: str = ""
    enabled: bool = True
    visible: bool = True
    selected: bool = False
    actions: tuple[str, ...] = ()
    #: Opaque platform handle; never serialized to the model.
    node: Any = None


@dataclass(frozen=True)
class DesktopState:
    """The formatted accessibility tree for one app/window (L2)."""

    app: str
    window: str = ""
    elements: tuple[UIElement, ...] = ()
    pid: int | None = None


class DesktopBackend(ABC):
    """The interface every platform backend implements."""

    name: str = "base"

    def __init__(self) -> None:
        """Backends are constructed lazily by :func:`create_backend`."""

    @property
    def semantic(self) -> bool:
        """Whether this backend can read an accessibility tree."""
        return False

    async def list_apps(self) -> list[AppInfo]:
        raise RuntimeError(f"{self.name} cannot list native applications")

    async def list_windows(self, app: str) -> list[WindowInfo]:
        raise RuntimeError(f"{self.name} cannot list windows (accessibility unavailable)")

    async def get_state(self, app: str, window_id: int | str | None = None) -> DesktopState:
        raise RuntimeError(f"{self.name} has no accessibility tree; use screenshot + coordinates")

    async def screenshot(
        self,
        app: str | None = None,
        window_id: int | str | None = None,
        region: tuple[int, int, int, int] | None = None,
        scale: float = 1.0,
    ) -> bytes:
        raise RuntimeError(f"{self.name} cannot capture the screen")

    async def click(
        self, x: int, y: int, button: str = "left", clicks: int = 1, delay_s: float = 0.0
    ) -> dict:
        raise RuntimeError(f"{self.name} cannot inject mouse clicks")

    async def click_element(self, app: str, index: int, delay_s: float = 0.0) -> dict:
        raise RuntimeError(f"{self.name} has no element index {index}; use x/y coordinates")

    async def drag(
        self, from_x: int, from_y: int, to_x: int, to_y: int, duration_s: float = 0.5
    ) -> dict:
        raise RuntimeError(f"{self.name} cannot inject mouse drags")

    async def drag_element(
        self, app: str, from_index: int, to_index: int, duration_s: float = 0.5
    ) -> dict:
        raise RuntimeError(f"{self.name} cannot drag accessibility elements")

    async def type_text(self, text: str) -> dict:
        raise RuntimeError(f"{self.name} cannot inject keyboard input")

    async def press_key(self, key: str, modifiers: tuple[str, ...] = ()) -> dict:
        raise RuntimeError(f"{self.name} cannot inject keyboard input")

    async def scroll(self, direction: str, amount: int, x: int | None, y: int | None) -> dict:
        raise RuntimeError(f"{self.name} cannot inject mouse wheel events")

    async def set_value(self, app: str, index: int, value: str) -> dict:
        raise RuntimeError(f"{self.name} cannot set element values")

    async def check_state(self, app: str, index: int, target: str) -> bool:
        raise RuntimeError(f"{self.name} cannot read element state")

    async def focus_app(self, app: str, window_id: int | str | None = None) -> dict:
        raise RuntimeError(f"{self.name} cannot focus an application window")
