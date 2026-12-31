from langchain_core.tools import BaseTool
from .file_tools import (
    build_read_file_tool as build_read_file_tool,
    build_write_file_tool as build_write_file_tool,
    build_patch_file_tool as build_patch_file_tool,
    build_search_files_tool as build_search_files_tool,
)
from .skill_tools import (
    build_skill_list_tool as build_skill_list_tool,
    build_skill_manage_tool as build_skill_manage_tool,
    build_skill_view_tool as build_skill_view_tool,
)
from collections.abc import Callable
from .coordination_tools import build_coordination_tools
from .mcp_plugin import build_mcp_tools
from .wasm_plugin import build_wasm_tools
from .browser import build_browser_tools
from .desktop import build_desktop_tools
from .terminal import build_terminal_bg_tool as build_terminal_bg_tool
from .terminal import build_terminal_tool as build_terminal_tool
from .subagent.tools.runtime_tools import build_subagent_runtime_tools
from .web import build_web_tool as build_web_tool
from .email.tool import build_email_tool as build_email_tool
from .image_gen import build_image_gen_tool as build_image_gen_tool
from .python_repl import build_python_repl_tool
from .question import build_question_tool
from .high_risk_guard import build_high_risk_guard_tool
from .compact_now import build_compact_now_tool
from .plan_mode import build_plan_mode_tools
from .memory import build_memory_tool, memory_store as memory_store
from .message_search import build_message_search_tool
from .taskflow import build_taskflow_tools
from .todolist import build_todolist_tools
from .ldw.tool import build_workflow_replay_tool


def tool_flatten(
    builders: list[Callable[[], BaseTool | list[BaseTool]]],
) -> list[BaseTool]:
    """Call each builder; if result is a list, extend; otherwise append."""
    tools: list[BaseTool] = []
    for b in builders:
        result = b()
        if isinstance(result, list):
            tools.extend(result)
        else:
            tools.append(result)
    return tools


_MAIN_TOOLS_BUILDERS: list[Callable[[], BaseTool | list[BaseTool]]] = [
    build_python_repl_tool,
    build_read_file_tool,
    build_write_file_tool,
    build_patch_file_tool,
    build_search_files_tool,
    build_memory_tool,
    build_web_tool,
    build_email_tool,
    build_image_gen_tool,
    build_terminal_tool,
    build_terminal_bg_tool,
    build_coordination_tools,
    build_mcp_tools,
    build_wasm_tools,
    build_browser_tools,
    build_desktop_tools,
    build_skill_manage_tool,
    build_skill_list_tool,
    build_skill_view_tool,
    build_message_search_tool,
    build_subagent_runtime_tools,
    build_taskflow_tools,
    build_todolist_tools,
    build_question_tool,
    build_high_risk_guard_tool,
    build_plan_mode_tools,
    build_compact_now_tool,
    build_workflow_replay_tool,
]


def build_main_tools() -> list[BaseTool]:
    """Core tools + subagent, each with a complete metadata contract."""
    from .pub_base.tool_metadata import ensure_tool_metadata

    tools = tool_flatten(_MAIN_TOOLS_BUILDERS)
    for tool in tools:
        ensure_tool_metadata(tool)
    return tools
