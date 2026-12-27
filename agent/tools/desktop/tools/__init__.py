"""The desktop tool family: one merged tool, registered only when opted in."""

from __future__ import annotations

from langchain_core.tools import BaseTool
from loguru import logger

from config.features import DESKTOP_AGENT

from .desktop_merged import DESKTOP_ACTIONS, DesktopInput, DesktopToolMerged

__all__ = [
    "DESKTOP_ACTIONS",
    "DesktopInput",
    "DesktopToolMerged",
    "build_desktop_tools",
]


def build_desktop_tools() -> list[BaseTool]:
    """The model-facing desktop set — empty while the feature is switched off."""
    if not DESKTOP_AGENT["enabled"]:
        return []
    tools: list[BaseTool] = [DesktopToolMerged()]
    logger.debug("Desktop tools registered: {}", [tool.name for tool in tools])
    return tools
