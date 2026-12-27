"""Board tool builders (registered by ``agent.tools._MAIN_TOOLS_BUILDERS``)."""

from __future__ import annotations

from langchain_core.tools import BaseTool

from .board_attach import board_attach
from .board_comment import board_comment
from .board_create import board_create
from .board_dispatch import board_dispatch
from .board_list import board_list
from .board_move import board_move
from .board_show import board_show

__all__ = ["build_board_tools"]


def build_board_tools() -> list[BaseTool]:
    tools = [
        board_create,
        board_list,
        board_move,
        board_dispatch,
        board_show,
        board_comment,
        board_attach,
    ]
    from agent.tools.pub_base.tool_metadata import ensure_tool_metadata

    for tool in tools:
        ensure_tool_metadata(tool)
    return tools
