"""Tool-output pruning with one-line summaries.

When `prune_tool_outputs` clears an oversized historical tool result it
replaces the content with a tool-specific one-line summary instead of the
opaque `_PRUNE_MARKER`, so the model keeps a trace of what ran and how large
the output was.
"""

import re
from typing import Any

from config.features import SUMMARIZATION
from langchain_core.messages import (
    BaseMessage,
    ToolMessage,
    AIMessage,
)
from pub.func.estimate_tokens import estimate_text_tokens

PRUNE_PROTECT_TOKENS = SUMMARIZATION["prune_protect_tokens"]
PRUNE_MIN_REDUCTION_TOKENS = SUMMARIZATION["prune_min_reduction_tokens"]

_PRUNE_MARKER = "[Old tool result content cleared]"
_SUMMARY_LC_SOURCE = "summarization"
_SUMMARY_MAX_CHARS = 200


# === Tool-output summary templates ===


def _extract_exit_code(result_text: str) -> str:
    """Extract the exit code from common shell-output formats, else 'unknown'."""
    match = re.search(r"[Ee]xit\s*[Cc]ode[:\s]+(\d+)", result_text)
    if match:
        return match.group(1)
    return "unknown"


def _count_lines(text: str) -> int:
    """Count non-empty lines (0 for blank or whitespace-only text)."""
    return text.count("\n") + 1 if text.strip() else 0


#: Tools whose result has a specialized one-line shape. Everything else uses
#: the tool's own ``metadata["prune_summary"]`` prefix (falling back to its
#: name), so adding a tool never requires editing this module.
_LINE_COUNT_TOOLS: frozenset[str] = frozenset({"read_file", "python_repl", "execute_code"})


def _summarize_tool_result(tool: Any, tool_name: str, result_text: str) -> str:
    """Return a one-line summary of a pruned tool result.

    The prefix comes from the tool metadata, not a name list here. A few
    results carry structured facts (an exit code, a line count) worth keeping.
    """
    meta = getattr(tool, "metadata", None)
    prefix = (meta.get("prune_summary") if isinstance(meta, dict) else None) or tool_name
    try:
        if tool_name == "terminal":
            summary = f"[{prefix}] exit_code={_extract_exit_code(result_text)}, output {len(result_text)} chars"
        elif tool_name in _LINE_COUNT_TOOLS:
            summary = (
                f"[{prefix}] output {len(result_text)} chars, {_count_lines(result_text)} lines"
            )
        else:
            summary = f"[{prefix}] {len(result_text)} chars"
        if len(summary) > _SUMMARY_MAX_CHARS:
            summary = summary[: _SUMMARY_MAX_CHARS - 3] + "..."
        return summary
    except Exception:
        return f"[{prefix}] output {len(result_text)} chars"


def _is_summary_message(msg: BaseMessage) -> bool:
    return getattr(msg, "additional_kwargs", {}).get("lc_source") == _SUMMARY_LC_SOURCE


def _find_tool_name(messages: list[BaseMessage], target_idx: int, tc_id: str) -> str:
    if not tc_id:
        return ""
    for i in range(target_idx - 1, -1, -1):
        msg = messages[i]
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            for tc in msg.tool_calls:
                if tc.get("id") == tc_id:
                    return tc.get("name", "")
    return ""


def prune_tool_outputs(
    messages: list[BaseMessage],
    protect_tokens: int = PRUNE_PROTECT_TOKENS,
    min_reduction_tokens: int = PRUNE_MIN_REDUCTION_TOKENS,
    protected_tools: set[str] | None = None,
    estimator=None,
    tools_by_name: dict[str, Any] | None = None,
) -> tuple[list[BaseMessage], int]:
    protected = protected_tools or set()
    if estimator is None:

        def _default_estimator(msgs):
            return sum(estimate_text_tokens(str(getattr(m, "content", ""))) for m in msgs)

        estimator = _default_estimator

    total_tool_tokens = 0
    pruned_tokens = 0
    to_prune: list[tuple[int, str]] = []

    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if _is_summary_message(msg):
            break
        if not isinstance(msg, ToolMessage):
            continue

        tc_id = getattr(msg, "tool_call_id", "")
        tool_name = _find_tool_name(messages, i, tc_id)
        if tool_name in protected:
            continue
        if getattr(msg, "status", "") == "compacted":
            continue

        content_str = str(getattr(msg, "content", ""))
        token_est = estimate_text_tokens(content_str)
        total_tool_tokens += token_est

        if total_tool_tokens <= protect_tokens:
            continue

        to_prune.append((i, tool_name))
        pruned_tokens += token_est

    if pruned_tokens < min_reduction_tokens or not to_prune:
        return messages, 0

    result = list(messages)
    for idx, tool_name in to_prune:
        msg = result[idx]
        content = msg.content if isinstance(msg.content, str) else str(msg.content)
        try:
            summary = _summarize_tool_result(
                (tools_by_name or {}).get(tool_name), tool_name, content
            )
        except Exception:
            # `_summarize_tool_result` absorbs template failures itself; this
            # guard is the last-resort fallback if summarization dies outright.
            summary = _PRUNE_MARKER
        result[idx] = msg.model_copy(
            update={
                "content": summary,
                "additional_kwargs": {
                    **getattr(msg, "additional_kwargs", {}),
                    "status": "compacted",
                    "original_length": len(content),
                },
            }
        )

    return result, pruned_tokens
