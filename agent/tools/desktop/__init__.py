"""Native desktop automation (CUA): one opt-in ``desktop`` merged tool."""

from .tools import (
    DESKTOP_ACTIONS,
    DesktopInput,
    DesktopToolMerged,
    build_desktop_tools,
)

__all__ = [
    "DESKTOP_ACTIONS",
    "DesktopInput",
    "DesktopToolMerged",
    "build_desktop_tools",
]
