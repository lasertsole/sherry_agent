"""Small stateless helpers shared by the spawn pipeline.

Task-name sanitization, the acceptance note, the initial user-message envelope,
thinking-level precedence, and depth/concurrency limit checks are pure functions
with no shared state; they live together here instead of in one-function modules.
"""

import re
import warnings

from ..capabilities import extract_depth_from_session_key, is_subagent_session
from ..config import get_config


def normalize_subagent_task_name(task_name: str | None) -> str | None:
    """Sanitize a task name: replace illegal chars with underscores, collapse repeats, truncate to 64 chars."""
    if task_name is None:
        return None
    normalized = task_name.strip()
    if not normalized:
        return None
    # Replace non-alphanumeric/underscore/hyphen chars
    normalized = re.sub(r"[^a-zA-Z0-9_-]", "_", normalized)
    # Collapse consecutive underscores into one
    normalized = re.sub(r"_+", "_", normalized)
    # Truncate and strip leading/trailing underscores
    return normalized.strip("_")[:64] or None


def resolve_spawn_accepted_note(
    agent_session_key: str | None = None,
) -> str:
    """Return the acceptance note text for a spawned sub-agent."""
    if agent_session_key:
        return (
            "Subagent spawned in run mode. DO NOT poll for results — "
            "the result will be delivered to you automatically when complete. "
            "Use sessions_yield() to wait for completion."
        )

    return (
        "Subagent spawned in run mode. DO NOT poll for results — "
        "the result will be delivered to you automatically when complete."
    )


def build_subagent_initial_user_message(
    task: str,
    depth: int = 1,
    max_depth: int = 3,
    context: str | None = None,
) -> str:
    """Assemble the first user message with a structured header, task body, and optional context."""
    parts = []

    header_lines = ["[Subagent Context]"]
    header_lines.append(f"Depth: {depth}/{max_depth}")
    parts.append("\n".join(header_lines))

    task_section = f"[Subagent Task]\n{task}"
    parts.append(task_section)

    if context:
        parts.append(f"[Subagent Additional Context]\n{context}")

    parts.append("Begin. Execute the assigned task to completion.")

    return "\n\n".join(parts)


def resolve_thinking_override(
    requester_thinking: str | None = None,
    target_agent_thinking: str | None = None,
    explicit_override: str | None = None,
) -> str | None:
    """Resolve the effective thinking level using the 3-layer precedence hierarchy."""
    if explicit_override and explicit_override.strip():
        return explicit_override.strip()

    if requester_thinking and requester_thinking.strip():
        return requester_thinking.strip()

    if target_agent_thinking and target_agent_thinking.strip():
        return target_agent_thinking.strip()

    return None


def resolve_initial_session_patch(thinking: str | None) -> dict:
    """Build a session-patch dict that injects the thinkingLevel key when a thinking override is active."""
    if not thinking or not thinking.strip():
        return {}
    return {"thinkingLevel": thinking.strip()}


def get_subagent_depth(session_key: str) -> int:
    """Return the nesting depth for a session; 0 for non-sub-agent sessions.

    Tries the run record's depth field first, then falls back to extracting
    depth from the session key string.
    """
    from ..registry import get_run_by_child_session_key

    run = get_run_by_child_session_key(session_key)
    if run is not None and run.depth > 0:
        return run.depth

    if not is_subagent_session(session_key):
        return 0
    return extract_depth_from_session_key(session_key)


def validate_spawn_depth(parent_depth: int) -> tuple[bool, str]:
    """Check whether spawning one more level would exceed the configured max depth."""
    config = get_config()
    child_depth = parent_depth + 1
    if child_depth > config.max_spawn_depth:
        return False, f"Spawn depth {child_depth} exceeds max {config.max_spawn_depth}"
    return True, ""


def validate_concurrent_children(current_count: int) -> tuple[bool, str]:
    """Check whether the parent already has the maximum allowed concurrent children."""
    config = get_config()
    if current_count >= config.max_children_per_agent:
        return (
            False,
            f"Concurrent children {current_count} already at max {config.max_children_per_agent}",
        )
    return True, ""


def validate_global_concurrent(current_count: int) -> tuple[bool, str]:
    """[DEPRECATED] Global concurrency is now queued by the SUBAGENT lane.

    Kept for backward compatibility (same signature and result as before); the
    spawn pipeline no longer calls it, because over-limit runs queue as PENDING
    instead of being refused. Use ``runtime.lane.LaneType.SUBAGENT`` for the
    live global limit.
    """
    warnings.warn(
        "validate_global_concurrent is deprecated; global concurrency is queued by "
        "LaneType.SUBAGENT",
        DeprecationWarning,
        stacklevel=2,
    )
    config = get_config()
    if current_count >= config.max_concurrent:
        return (
            False,
            f"Global concurrent subagents {current_count} already at max {config.max_concurrent}",
        )
    return True, ""
