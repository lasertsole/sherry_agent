"""Platform backends for native desktop automation."""

from .base import AppInfo, DesktopBackend, DesktopState, UIElement, WindowInfo
from .factory import create_backend
from .pixel import PixelBackend

__all__ = [
    "AppInfo",
    "DesktopBackend",
    "DesktopState",
    "PixelBackend",
    "UIElement",
    "WindowInfo",
    "create_backend",
]
