"""Fork infrastructure: ONE entry point for light and heavy forks.

Light fork (``mode="light"``)
    A no-checkpointer agent run in a lane: the task text (or a pre-built
    ``messages`` list) is its only context, nothing is written to the
    checkpoint DB, the result comes back in memory. Used by the background
    reviews (memory / skill / compression-todo / session-end salvage), the
    memory consolidation and the TaskFlow Gate C Phase 2 judgment.

Heavy fork (``mode="heavy"``)
    The inherited-context half of a forked SESSION: read the parent's
    checkpoint, cut it at a user turn (or at the last completed answer), mark
    every row model-only and return the list. The child session itself is a
    normal session — ``create_side_chat`` owns its lifecycle and the server's
    turn pipeline runs its first turn with these messages; this module never
    builds or runs an agent for heavy mode.

One construction, two modes: ``build_fork_agent`` is the only
``create_agent`` call the fork family uses, so the middleware shape
(:class:`ForkToolGate` → ToolCallNormalize → ToolGuardrails → IterationBudget)
and the no-checkpointer rule cannot drift between call sites.

Why this module lives under ``agent``: a light fork imports agent middleware,
models and the state port, and the import contracts forbid ``agent → server``
(and ``pub`` may not import agent). The heavy message helpers are pure and live
in ``pub/func/message/fork_context.py`` so the server's side-chat service can
share them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, override

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.prebuilt.tool_node import ToolCallRequest
from loguru import logger

__all__ = [
    "ForkMode",
    "ForkResult",
    "ForkSandboxGate",
    "ForkStateSchema",
    "ForkToolGate",
    "build_fork_agent",
    "build_fork_messages",
    "fork_agent",
]

ForkMode = Literal["light", "heavy"]

#: Lanes a fork can run in; ``"main"`` means "no lane acquire".
LaneName = Literal["main", "subagent", "background_review"]

#: The background reviews' iteration ceiling. Every current review runs at 90
#: except the two narrow ones (compression todo keeps 90 as well; the Phase 2
#: judgment passes 10).
DEFAULT_MAX_ITERATIONS = 90


@dataclass
class ForkResult:
    """Unified return for both fork modes.

    Light: ``session_id`` is the run's state identity, ``result_text`` the last
    non-empty message content.
    Heavy: ``session_id`` is the PARENT whose context was copied,
    ``result_text`` is empty and ``messages`` carries the marked inherited
    rows (the caller appends its own boundary and runs the child normally).
    """

    session_id: str
    result_text: str
    fork_mode: ForkMode
    messages: list[BaseMessage] | None = None
    #: Light mode: the final message object (carries usage metadata for the
    #: cache-hit diagnostics). ``None`` for heavy mode.
    last_message: BaseMessage | None = None


class ForkStateSchema(AgentState):
    """Agent state that carries the fork's ``session_id``."""

    session_id: str


class ForkToolGate(AgentMiddleware):
    """Tool gate for fork agents: a name allow-list or a metadata rule.

    Three modes, matching the gates the forks used before unification:

    * ``allowed_tool_names={...}`` — only those names run (the Gate C Phase 2
      read-only face);
    * ``allowed_metadata_key="k"`` — only tools whose metadata carries
      ``k is True`` run (the compression-todo and session-end faces);
    * neither — the legacy background-review rule: only tools tagged
      ``metadata["background_review"] is True`` run (memory review, the full
      tool face is bound for prefix-cache parity while this gate is the
      execution barrier).

    A fork that passes ``tool_gate=None`` to :func:`build_fork_agent` has no
    gate at all (the skill review binds its own three-tool face).
    """

    def __init__(
        self,
        allowed_tool_names: set[str] | None = None,
        allowed_metadata_key: str | None = None,
    ) -> None:
        super().__init__()
        self._allowed_names = set(allowed_tool_names) if allowed_tool_names is not None else None
        self._allowed_metadata_key = allowed_metadata_key

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Any]],
    ) -> ToolMessage | Any:
        logger.bind(middleware=type(self).__name__).debug("awrap_tool_call hook fired")
        tool_name: str = request.tool_call.get("name", "unknown")
        if not self._is_allowed(request.tool, tool_name):
            return ToolMessage(
                content=(
                    f"Tool [{tool_name}] is not allowed during a background review. "
                    "Execution has been skipped. Only tools permitted for this "
                    "background review may run; do not retry this tool or continue "
                    "the prior task."
                ),
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )
        return await handler(request)

    @staticmethod
    def _is_background_review_allowed(tool: Any) -> bool:
        """Legacy metadata rule: only tools tagged ``background_review: True`` pass."""
        metadata = getattr(tool, "metadata", None)
        if isinstance(metadata, dict):
            return bool(metadata.get("background_review", False))
        return False

    def _is_allowed(self, tool: Any, tool_name: str) -> bool:
        if self._allowed_names is not None:
            return tool_name in self._allowed_names
        metadata = getattr(tool, "metadata", None)
        if not isinstance(metadata, dict):
            return False
        if self._allowed_metadata_key is None:
            return self._is_background_review_allowed(tool)
        return metadata.get(self._allowed_metadata_key) is True


class ForkSandboxGate(AgentMiddleware):
    """Force sandbox constraints on a verification fork running in a worktree.

    - ``terminal``: rewrite ``sandbox=True`` (the agent cannot turn it off) and
      fail closed when no sandbox backend exists.
    - ``patch_file``: blocked (a fork may only create NEW test files).
    - ``write_file``: only new files inside the worktree.
    - ``read_file``: only inside the worktree (external paths would raise HITL,
      which hangs in the background lane).
    - other tools: pass through (code_intel follows the derived session's
      project_dir = worktree).
    """

    def __init__(self, worktree_dir: Any, venv_dir: Any = None) -> None:
        super().__init__()
        self._worktree = Path(worktree_dir).resolve()
        self._venv_dir = Path(venv_dir) if venv_dir is not None else None

    def _inside(self, file_path: str) -> bool:
        p = Path(file_path)
        resolved = (self._worktree / p).resolve() if not p.is_absolute() else p.resolve()
        try:
            resolved.relative_to(self._worktree)
            return True
        except ValueError:
            return False

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Any]],
    ) -> ToolMessage | Any:
        tool_name: str = request.tool_call.get("name", "")
        args = dict(request.tool_call.get("args", {}) or {})

        def _err(msg: str) -> ToolMessage:
            return ToolMessage(
                content=msg,
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )

        if tool_name == "terminal":
            if not args.get("sandbox", False):
                args["sandbox"] = True
                request = request.override(tool_call={**request.tool_call, "args": args})
            from agent.tools.pub_base.sandbox import get_backend, read_policy

            if get_backend(read_policy()) is None:
                return _err(
                    "Sandbox is required for terminal in a verification fork, but no "
                    "sandbox backend is available. Use read_file for read-only verification."
                )
            return await handler(request)

        if tool_name == "patch_file":
            return _err(
                "patch_file is blocked in a verification fork — only new test files "
                "may be created with write_file."
            )

        if tool_name in ("write_file", "read_file"):
            fp = str(args.get("file_path") or args.get("path") or "")
            if fp and not self._inside(fp):
                verb = "write" if tool_name == "write_file" else "read"
                return _err(
                    f"{tool_name} is restricted to the worktree directory "
                    f"({self._worktree}); cannot {verb} {fp}."
                )
            if tool_name == "write_file" and fp:
                target = (
                    (self._worktree / fp).resolve()
                    if not Path(fp).is_absolute()
                    else Path(fp).resolve()
                )
                if target.exists():
                    return _err(
                        f"Cannot modify existing file {fp} in a verification fork — "
                        "only new test files are allowed."
                    )
        return await handler(request)


def build_fork_agent(
    *,
    model: Any,
    system_prompt: str,
    tools: Sequence[BaseTool],
    tool_gate: ForkToolGate | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    extra_middleware: Sequence[Any] | None = None,
) -> Any:
    """Build one fork agent (the family's ONLY ``create_agent`` call).

    No checkpointer on purpose: a light fork's result never reaches the main
    graph or its checkpoint, so there is nothing to clean up.
    """
    from agent.middlewares import IterationBudget, ToolCallNormalize, ToolGuardrails

    middleware: list[Any] = []
    if tool_gate is not None:
        middleware.append(tool_gate)
    middleware.extend(
        [
            ToolCallNormalize(),
            ToolGuardrails(),
            IterationBudget(max(1, int(max_iterations))),
        ]
    )
    if extra_middleware:
        middleware.extend(extra_middleware)
    return create_agent(
        model=model,
        state_schema=ForkStateSchema,
        system_prompt=system_prompt,
        middleware=middleware,
        tools=list(tools),
    )


async def fork_agent(
    *,
    mode: ForkMode = "light",
    session_id: str,
    system_prompt: str = "",
    task: str = "",
    model: Any | None = None,
    tools: Sequence[BaseTool] | None = None,
    tool_gate: ForkToolGate | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    lane: LaneName = "background_review",
    messages: list[BaseMessage] | None = None,
    state_extras: dict[str, Any] | None = None,
    fork_turn_num: int | None = None,
    sandbox: bool = False,
    skip_inherited_marks: bool = False,
) -> ForkResult:
    """Run a light fork, or build a heavy fork's inherited context.

    Args:
        mode: ``"light"`` (default) or ``"heavy"``.
        session_id: Light — the state identity to run under (the main session
            or a derived key such as ``"<sid>::compression-todo"``). Heavy —
            the PARENT session to copy from.
        system_prompt: The parent agent's system prompt (prefix-cache parity).
        task: Light — the task text when ``messages`` is not given. Heavy —
            unused (the inherited rows are the context).
        model: Light only; required there.
        tools: Light only. ``None`` binds ``get_agent_tools()``.
        tool_gate: Light only. ``None`` = no gate.
        max_iterations: Light only, the fork's iteration ceiling.
        lane: Light only. ``"main"`` skips lane acquisition.
        messages: Light — a pre-built message list (wins over ``task``).
            Heavy — an override for the inherited list.
        state_extras: Light — extra input-state keys (e.g.
            ``memory_origin_session``).
        fork_turn_num: Heavy only — the branch cut (user-turn ordinal);
            ``None`` cuts at the last completed answer.
        sandbox: Light only — run the fork in an isolated worktree cut from the
            project's shadow snapshot, with terminal forced to sandboxed and
            file writes restricted to new files inside the worktree. Falls
            back to an unsandboxed fork when no snapshot/store is available
            (fail-open); a missing sandbox backend fails terminal closed.

    Returns:
        ``ForkResult``; ``messages`` is populated for heavy mode only.
    """
    if mode == "heavy":
        inherited = (
            messages
            if messages is not None
            else await build_fork_messages(
                session_id,
                fork_turn_num=fork_turn_num,
                skip_inherited_marks=skip_inherited_marks,
            )
        )
        return ForkResult(
            session_id=session_id,
            result_text="",
            fork_mode="heavy",
            messages=inherited,
        )

    if model is None:
        raise ValueError("fork_agent(mode='light') requires a model")
    if tools is None:
        from agent import get_agent_tools

        tools = get_agent_tools()
    input_messages = messages if messages is not None else [HumanMessage(content=task)]

    worktree_dir: Path | None = None
    sandbox_gate: ForkSandboxGate | None = None
    drift_reminder: Any | None = None
    run_session_id = session_id
    if sandbox:
        # Fail-open: without a shadow snapshot we still run the verification,
        # just without the worktree sandbox (Phase 1 remains the safety net).
        from agent.tools.pub_base.path_utils import session_workspace_root
        from agent.tools.pub_base.shadow_git import (
            take_snapshot,
            worktree_add,
            worktree_remove,
        )
        from runtime.session.project_dir import write_project_dir

        project_root = session_workspace_root(session_id)
        if project_root is None:
            logger.warning("fork sandbox: no project_root; running unsandboxed")
        else:
            base_sha = (
                take_snapshot(Path(project_root), "fork-baseline", session_id=session_id) or ""
            )
            worktree_dir = worktree_add(Path(project_root), session_id=session_id)
            if worktree_dir is None:
                logger.warning("fork sandbox: worktree creation failed; running unsandboxed")
            else:
                run_session_id = f"{session_id}::fork-verify"
                # Copy the parent's private notes into the fork session so the
                # verification run sees the findings its parent accumulated.
                try:
                    import shutil as _shutil

                    from agent.tools.plan_notes.path import plan_notes_dir

                    parent_notes = plan_notes_dir(session_id)
                    fork_notes = plan_notes_dir(run_session_id)
                    if parent_notes.is_dir() and not fork_notes.exists():
                        _shutil.copytree(parent_notes, fork_notes)
                        logger.debug("Forked notes dir: {} → {}", parent_notes, fork_notes)
                except Exception:  # noqa: BLE001 - fail-open: fork without notes
                    logger.debug("fork sandbox: notes copy skipped", exc_info=True)
                # All workspace-rooted tools now see the worktree.
                write_project_dir(run_session_id, worktree_dir)
                from runtime.session.worktree import register_worktree_session

                register_worktree_session(
                    run_session_id,
                    source_root=str(project_root),
                    base_sha=base_sha,
                    worktree_dir=str(worktree_dir),
                )
                venv = Path(project_root) / ".venv"
                sandbox_gate = ForkSandboxGate(
                    worktree_dir, venv_dir=venv if venv.is_dir() else None
                )
                from agent.middlewares.worktree_drift import WorktreeDriftReminder

                drift_reminder = WorktreeDriftReminder()
                logger.info("fork sandbox: worktree at {}", worktree_dir)

    sandbox_middleware = [gate for gate in (sandbox_gate, drift_reminder) if gate is not None]
    agent = build_fork_agent(
        model=model,
        system_prompt=system_prompt,
        tools=tools,
        tool_gate=tool_gate,
        max_iterations=max_iterations,
        extra_middleware=sandbox_middleware or None,
    )
    input_state: dict[str, Any] = {"session_id": run_session_id}
    if state_extras:
        input_state.update(state_extras)
    input_state["messages"] = input_messages
    try:
        result_text, last_message = await _run_in_lane(agent, input_state, lane)
    finally:
        if worktree_dir is not None:
            from agent.tools.pub_base.shadow_git import (
                clear_session_state,
                worktree_remove,
            )

            worktree_remove(worktree_dir)
            try:
                clear_session_state(run_session_id)
                from runtime.session.worktree import clear_worktree_session

                clear_worktree_session(run_session_id)
                if run_session_id != session_id:
                    from agent.tools.plan_notes.path import remove_plan_notes_dir

                    remove_plan_notes_dir(run_session_id)
            except Exception:  # noqa: BLE001 - cleanup is best-effort
                logger.debug("fork sandbox: state cleanup skipped for {}", run_session_id)
    return ForkResult(
        session_id=run_session_id,
        result_text=result_text,
        fork_mode="light",
        last_message=last_message,
    )


async def build_fork_messages(
    parent_session_id: str,
    *,
    fork_turn_num: int | None = None,
    skip_inherited_marks: bool = False,
) -> list[BaseMessage]:
    """The parent checkpoint's inherited rows for a heavy fork.

    Reads the LIVE transcript (post-compaction, exactly what the parent model
    saw) through the state port, cuts it at ``fork_turn_num`` (``None`` = the
    last completed answer), and marks every row with the side-chat context key.
    ``skip_inherited_marks=True`` returns the raw messages instead so a TaskFlow
    branch fork keeps byte-identical content for prefix-cache hits. An empty
    parent yields ``[]`` — the caller decides its fallback.
    """
    from agent.state_port import read_messages
    from pub.func.message.fork_context import history_up_to_turn, mark_inherited

    parent_messages = list(await read_messages(parent_session_id))
    if not parent_messages:
        return []
    rows = history_up_to_turn(parent_messages, fork_turn_num)
    if skip_inherited_marks:
        return list(rows)
    return [mark_inherited(message) for message in rows]


async def _run_in_lane(
    agent: Any, input_state: dict[str, Any], lane: LaneName
) -> tuple[str, BaseMessage | None]:
    """Invoke the fork agent under the requested lane; return (text, last message).

    The fork runs with an explicit EMPTY operator scope: it is unattended, so a
    tool that would suspend for human approval must refuse instead. Without
    this, the VERIFY light fork interrupted on an external path and the whole
    Phase 2 verdict was lost to the fail-open boundary.
    """
    from agent.middlewares.humanInTheLoop.approval_scope import operator_scope

    if lane == "main":
        with operator_scope(None):
            result = await agent.ainvoke(input=input_state)
    else:
        from runtime.lane import LaneType, lane_slot

        lane_type = LaneType.SUBAGENT if lane == "subagent" else LaneType.BACKGROUND_REVIEW
        async with lane_slot(lane_type):
            with operator_scope(None):
                result = await agent.ainvoke(input=input_state)

    result_messages = result.get("messages", []) if isinstance(result, dict) else []
    last_message: BaseMessage | None = None
    for msg in reversed(result_messages):
        if last_message is None and isinstance(msg, BaseMessage):
            last_message = msg
        content = getattr(msg, "content", None)
        if isinstance(content, str) and content.strip():
            return content, msg
        if isinstance(content, list):
            # Multimodal content: keep the text blocks in order.
            text = "".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ).strip()
            if text:
                return text, msg
    return "", last_message
