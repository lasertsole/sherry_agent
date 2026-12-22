"""Main-agent execution-advisor gate (5-read plan nudge, 7-read warn, 12-read escalate).

The counter is cumulative for ONE turn. Three advisory levels, never a block:

- ``plan_nudge_after`` (5 reads) — the agent has read a lot without ever
  planning: remind it to use ``todo`` (simple tasks) or
  ``taskflow(action="plan")`` (multi-step tasks). Only tools that are
  actually registered are mentioned.
- ``todo_count_escalate_after`` (7 todo items) — a ``todo``-only plan is
  already a complexity signal: nudge once to upgrade it into a TaskFlow DAG
  immediately, without waiting for more reads.
- ``warn_after`` (7 reads) — delegate the remaining work. When the turn already
  dispatched TaskFlow steps, the message says "wait/dispatch, don't keep
  reading" instead of naming ``sessions_spawn``; when it has a todo list but no
  TaskFlow, it says to upgrade the todos into a TaskFlow DAG.
- ``block_after`` (12 reads) — the escalated variant of the same split.

A hand-off resets the counter: an accepted/pending ``sessions_spawn``, or a
TaskFlow dispatch wave (``taskflow(action="dispatch")`` or the
``plan``/``resume``/``replan``/``update_steps`` auto-dispatch) — all spawn real children, so
the main agent may inspect/verify before a later cycle re-arms. A FAILED spawn
or dispatch does not reset. ``after_agent`` resets everything at the turn
boundary, including the plan-tracking flags: a new turn is a new task and must
be nudged to plan again.

The directive uses ``wrap_reminder`` / ``system_reminder_metadata`` so the
summarizer and the reminder scanners classify it as a system notice, not as a
user message. Browser debugging tools are excluded from counting: they are
neither reads nor writes under this pressure model. The middleware is installed
on the main agent only; ``_active`` also rejects child/swarm sessions
defensively.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from loguru import logger

from agent.middlewares.base import (
    AfterAgentHooksMixin,
    BeforeAgentHooksMixin,
    require_session_id,
)
from config.features import EXECUTION_ADVISOR
from pub.func.message.system_reminder import system_reminder_metadata, wrap_reminder
from runtime import state_register_mem

__all__ = ["ExecutionAdvisorGate"]

_STATE_KEY = "execution_advisor_state"

#: Tools whose success means structured delegation happened. The grouped
#: TaskFlow surface is ``taskflow``; ``taskflow_create`` is kept for an older
#: internal register.
_TASKFLOW_TOOLS = frozenset({"taskflow", "taskflow_create"})

#: Successful dispatch texts (see ``taskflow_dispatch._taskflow_dispatch_locked``
#: and ``taskflow_run_task``). An ``Error:`` answer never counts, even when it
#: mentions the partially dispatched ids.
_DISPATCH_MARKERS = (
    "auto-dispatched",
    "steps dispatched",
    "step dispatched",
    "status=accepted",
    "status=pending",
    "subagent spawned",
)


@dataclass
class _PressureState:
    read_calls: int = 0
    warned: bool = False
    escalated: bool = False
    #: The one-time "plan first" nudge already fired this turn.
    plan_nudged: bool = False
    #: The one-time "todo list is too large for solo execution" nudge.
    todo_count_escalated: bool = False
    #: Todo items observed at the most recent qualifying ``todo``.
    todo_count: int = 0
    #: ``todo`` was called this turn (planning happened).
    has_todowrite: bool = False
    #: A TaskFlow flow was created/planned this turn.
    has_taskflow: bool = False
    #: TaskFlow dispatched at least one step this turn (structured delegation).
    has_taskflow_dispatch: bool = False
    has_write: bool = False


def _active(session_id: str) -> bool:
    if not session_id:
        return False
    # Never active for a child, even if a future builder accidentally adds the
    # middleware to the child chain: the gate is a MAIN-agent contract.
    if ":subagent:" in session_id or ":swarm:" in session_id:
        return False
    # Eval opt-in is not tied to a legacy session prefix (no suite uses
    # ``evals-swe-`` any more): the env var alone enables the gate for any
    # non-child session. Child/swarm sessions were excluded above.
    if os.getenv("SHERRY_EVAL_EXECUTION_ADVISOR") == "1":
        return True
    if os.getenv("SHERRY_EVAL_DELEGATION_PRESSURE") == "1":  # legacy alias
        return True
    return bool(EXECUTION_ADVISOR["enabled"])


def _result_text(result: object) -> str:
    """Flatten a tool result's content to text (string or multimodal blocks)."""
    content = getattr(result, "content", result if isinstance(result, str) else "")
    if isinstance(content, list):
        content = " ".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
        )
    return str(content or "")


class ExecutionAdvisorGate(AfterAgentHooksMixin, BeforeAgentHooksMixin, AgentMiddleware):
    """Nudge a plan at 5 reads, warn at 7, escalate at 12, reset on a hand-off."""

    def __init__(self) -> None:
        super().__init__()
        #: (has todo, has taskflow_*) — built lazily: constructing the
        #: main tool list at import would run every tool builder for nothing.
        self._tool_availability: tuple[bool, bool] | None = None
        self._tools_by_name: dict[str, Any] | None = None
        #: In-memory only: None=unprobed; False=no code-intel wording in this graph build.
        self._code_intel_ready: bool | None = None

    def _code_intel_hint(self) -> str:
        """Code-intel hint for subagent workers; empty string when unavailable (in-memory cache, never persisted)."""
        if self._code_intel_ready is None:
            try:
                from agent.middlewares.terminal_gate.availability import (
                    code_intel_ready,
                )

                self._code_intel_ready = code_intel_ready()
            except Exception:  # noqa: BLE001 - wording enhancement must not affect the gate
                self._code_intel_ready = False
        if not self._code_intel_ready:
            return ""
        return (
            "\nEXPLORE subagents carry code-intel tools (explore, callers, "
            "callees, semantic_code_search, ast_grep_search, LSP); executor "
            "subagents also have lsp_goto_definition / lsp_find_references / "
            "ast_grep_search / lsp_format. Use them for ANY code repository, "
            "regardless of size — they are more precise than read_file + grep "
            "for code exploration. Delegate the search instead of grepping "
            "yourself."
        )

    @staticmethod
    def _session_id(state: AgentState) -> str:
        return require_session_id(state, "ExecutionAdvisorGate: session_id is required")

    def _get(self, session_id: str) -> _PressureState:
        state = state_register_mem.get_state(session_id, _STATE_KEY, None)
        return state if isinstance(state, _PressureState) else _PressureState()

    def _save(self, session_id: str, state: _PressureState) -> None:
        state_register_mem.set_state(session_id, _STATE_KEY, state)

    def _planning_tools(self) -> tuple[bool, bool]:
        """Whether ``todo`` / a TaskFlow planning tool are registered (cached once)."""
        if self._tool_availability is None:
            try:
                from agent.tools import build_main_tools

                tools = build_main_tools()
                items = tools if isinstance(tools, list) else [tools]
                names = {str(getattr(tool, "name", "")) for tool in items}
                self._tools_by_name = {str(getattr(tool, "name", "")): tool for tool in items}
                self._tool_availability = ("todo" in names, bool(names & _TASKFLOW_TOOLS))
            except Exception:  # noqa: BLE001 - availability is best-effort
                logger.exception("ExecutionAdvisorGate: tool availability probe failed")
                self._tool_availability = (False, False)
                self._tools_by_name = {}
        return self._tool_availability

    # ── turn lifecycle ──────────────────────────────────────────────────────
    def _before_agent_impl(self, state: AgentState) -> None:
        # No reset here: the counter is cumulative across every graph
        # invocation inside one turn (including HITL resumes). after_agent owns
        # the reset. A missing state naturally starts at zero.
        return

    def _after_agent_impl(self, state: AgentState) -> None:
        try:
            session_id = self._session_id(state)
            if not _active(session_id):
                return
            # A fresh state clears read_calls, the warn/escalate latches AND the
            # plan-tracking flags: the next turn is a new task and must be
            # nudged to plan again.
            self._save(session_id, _PressureState())
        except Exception:  # noqa: BLE001 - the turn-end hook must never fail a turn
            logger.exception("ExecutionAdvisorGate: after_agent failed; continuing")

    # ── directives ──────────────────────────────────────────────────────────
    def _directive(self, content: str) -> HumanMessage:
        return HumanMessage(
            content=wrap_reminder("execution_advisor", content),
            metadata=system_reminder_metadata("execution_advisor"),
        )

    def _plan_message(self, calls: int) -> str:
        has_todowrite, has_taskflow = self._planning_tools()
        tips: list[str] = []
        if has_todowrite:
            tips.append("- For simple tasks: use `todo` to track your steps.")
        if has_taskflow:
            tips.append(
                "- For complex multi-step tasks with dependencies: use "
                '`taskflow(action="plan")` to create a structured DAG that '
                "dispatches steps to subagents and tracks completion."
            )
        return (
            f"PLANNING NUDGE: You have made {calls} read/exploration calls "
            "without creating a task plan. Before diving deeper, consider:\n"
            + "\n".join(tips)
            + "\nA plan helps you track progress, delegate effectively, and avoid "
            "missing steps."
            + self._code_intel_hint()
            + "\nThis is advisory — proceed without a plan if the task "
            "is simple enough."
        )

    def _todo_count_escalate_message(self, todo_count: int) -> str:
        """One-time upgrade hint for a large todo-only plan."""
        _, has_taskflow = self._planning_tools()
        if not has_taskflow:
            return ""
        return (
            f"You created a todo list with {todo_count} items.\n"
            "A task this large benefits from parallel delegation: "
            '`taskflow(action="plan")` converts your todos into a DAG that '
            "auto-dispatches each step to a subagent — `wait_all` waits for the whole "
            "flow to finish or stop while the subagents do the reading and editing.\n"
            "This is advisory — continue with `todo` if the steps are quick "
            "and sequential."
        )

    def _warn_message(self, calls: int, gate: _PressureState) -> str:
        if gate.has_taskflow_dispatch:
            return (
                f"You have made {calls} read calls while your TaskFlow subagents are "
                "working.\nInstead of reading extensively yourself, consider:\n"
                '- `taskflow(action="wait_all")` to wait for the whole flow to '
                "finish or stop (it follows auto-dispatched waves).\n"
                "Only if a ready step remains because auto-dispatch failed/disabled, "
                'retry it with `taskflow(action="dispatch")`.\n'
                "Let your subagents do the reading — you focus on coordination."
            )
        if gate.has_todowrite and not gate.has_taskflow:
            return (
                f"You have made {calls} read calls with a todo list but no task delegation.\n"
                "Your todo list tracks steps but does not parallelize them — you are "
                "executing every step yourself.\n"
                '`taskflow(action="plan")` converts your todos into a subagent DAG: '
                "each step runs in a child agent, you collect results via `wait_all`.\n"
                "This is advisory — tools remain available."
            )
        no_write_suffix = ""
        if not gate.has_write:
            no_write_suffix = (
                "\nYou have not written any code yet. If you have enough context, "
                "START WRITING CODE using write_file or patch_file."
            )
        return (
            f"You have made {calls} read/exploration calls this turn.\n"
            "Consider delegating the remaining work: call `sessions_spawn` with\n"
            "functional_role='explore' for read-only research, or 'executor' for\n"
            "implementation/test work. Tools remain available."
            + self._code_intel_hint()
            + no_write_suffix
        )

    def _escalated_message(self, calls: int, gate: _PressureState) -> str:
        if gate.has_taskflow_dispatch:
            return (
                "[DELEGATION PRESSURE — ESCALATED]\n\n"
                f"You have made {calls} read calls while TaskFlow subagents are "
                "working.\nSTOP reading. Your subagents are doing the work.\n"
                'Call `taskflow(action="wait_all")` to wait for the whole flow to '
                "finish or stop; auto-resume injects results.\n"
                "Do not continue reading on your own."
            )
        if gate.has_todowrite and not gate.has_taskflow:
            return (
                "[DELEGATION PRESSURE — ESCALATED]\n\n"
                f"You have made {calls} read calls while executing a todo list yourself.\n"
                "STOP doing all the work alone.\n"
                '`taskflow(action="plan")` auto-dispatches ready steps to a subagent — '
                "you collect results, not read every file.\n"
                "Tools remain available, but continuing to execute every step alone "
                "will waste the turn's time budget."
            )
        no_write_suffix = ""
        if not gate.has_write:
            no_write_suffix = (
                "\n\nYou have NOT written any code yet (no write_file/patch_file calls). "
                "STOP exploring. START WRITING CODE now using write_file or patch_file "
                "to implement the feature."
            )
        return (
            "[DELEGATION PRESSURE — ESCALATED]\n\n"
            f"You have made {calls} read/exploration calls this turn — well beyond\n"
            "what a main agent should spend on exploration before delegating.\n"
            "Delegate NOW: call `sessions_spawn` with functional_role='explore'\n"
            "for read-only research, or 'executor' for implementation/test work.\n"
            "Then use `sessions_messages` / `subagents_list` / `sessions_yield` to\n"
            "collect the result. Tools remain available, but continuing to read\n"
            "instead of delegating will waste the turn's time budget."
            + self._code_intel_hint()
            + no_write_suffix
        )

    @staticmethod
    def _pressure_value(tool: object) -> str:
        """Read ``delegation_pressure`` from the tool's own metadata."""
        meta = getattr(tool, "metadata", None)
        return str(meta.get("delegation_pressure", "")) if isinstance(meta, dict) else ""

    def _excluded(self, tool: object) -> bool:
        return self._pressure_value(tool) == "exclude"

    @staticmethod
    def _spawn_accepted(result: object) -> bool:
        """True only for a positively accepted/pending ``sessions_spawn`` result.

        A failed spawn must not release the pressure: the model still has no
        delegated work and should correct the spawn contract instead of
        returning to its read loop.
        """
        status = str(getattr(result, "status", "") or "").lower()
        if status in {"error", "failed"}:
            return False
        text = _result_text(result).lower()
        return any(
            marker in text
            for marker in (
                "subagent spawned",
                "status=accepted",
                "status=pending",
            )
        )

    @staticmethod
    def _taskflow_dispatched(result: object) -> bool:
        """True when a TaskFlow call really spawned child work.

        A dispatch answer that starts with ``Error:`` never counts (the plan's
        kill criterion: a failed batch must not release the pressure).
        """
        status = str(getattr(result, "status", "") or "").lower()
        if status in {"error", "failed"}:
            return False
        text = _result_text(result)
        if text.lstrip().lower().startswith("error"):
            return False
        lowered = text.lower()
        return any(marker in lowered for marker in _DISPATCH_MARKERS)

    # ── tool hooks ──────────────────────────────────────────────────────────
    def _pre_tool(self, request: ToolCallRequest) -> ToolMessage | None:
        session_id = str((request.state or {}).get("session_id") or "")
        if not _active(session_id):
            return None
        tool = getattr(request, "tool", None)
        tool_name_raw = str(request.tool_call.get("name", "") or "")
        if tool is None:
            if self._tools_by_name is None:
                self._planning_tools()
            tool = self._tools_by_name.get(tool_name_raw) if self._tools_by_name else None
        pv = self._pressure_value(tool)
        if pv == "exclude":
            return None
        if pv == "count":
            state = self._get(session_id)
            state.read_calls += 1
            self._save(session_id, state)
        return None  # never refuse — the gate advises, never blocks

    def _post_tool(self, request: ToolCallRequest, result: Any) -> None:
        session_id = str((request.state or {}).get("session_id") or "")
        if not _active(session_id):
            return
        name = str(request.tool_call.get("name") or "")
        state = self._get(session_id)

        if name in ("write_file", "patch_file"):
            if not state.has_write:
                state.has_write = True
                self._save(session_id, state)

        if name == "todo":
            if not state.has_todowrite:
                state.has_todowrite = True
                self._save(session_id, state)
            status = str(getattr(result, "status", "") or "").lower()
            if (
                status not in {"error", "failed"}
                and not state.has_taskflow
                and not state.todo_count_escalated
            ):
                # A large todo list is a direct complexity signal: nudge at
                # todo return time rather than waiting for more reads.
                try:
                    from agent.tools.todolist.registry.store_sqlite import get_todos_sync

                    state.todo_count = len(get_todos_sync(session_id) or [])
                    if state.todo_count >= int(EXECUTION_ADVISOR["todo_count_escalate_after"]):
                        state.todo_count_escalated = True
                except Exception:  # noqa: BLE001 - best-effort advisory signal
                    logger.debug("ExecutionAdvisorGate: todo count query failed")
            self._save(session_id, state)
        elif name in _TASKFLOW_TOOLS:
            if not state.has_taskflow:
                state.has_taskflow = True
            # Once a structured plan exists, a pending todo-size hint is stale
            # even if this call did not dispatch anything yet.
            state.todo_count_escalated = False
            dispatched = self._taskflow_dispatched(result)
            if dispatched:
                state.has_taskflow_dispatch = True
            self._save(session_id, state)
            if dispatched:
                # A TaskFlow dispatch wave is a hand-off exactly like an
                # accepted spawn: restart the read count so the main agent can
                # inspect/verify. ``plan_nudged`` stays (the plan exists).
                state.read_calls = 0
                state.warned = False
                state.escalated = False
                state.todo_count_escalated = False
                self._save(session_id, state)
                logger.info(
                    "ExecutionAdvisorGate: TaskFlow dispatch reset the pressure count session={}",
                    session_id,
                )
                return

        if name == "sessions_spawn" and self._spawn_accepted(result):
            # A successful hand-off is the gate's purpose. Restart the count so
            # the main agent can inspect/verify; a later 7/12 cycle re-arms.
            # A failed spawn is not a hand-off and does not reset.
            self._save(session_id, _PressureState())
            logger.info(
                "ExecutionAdvisorGate: accepted spawn reset the pressure count session={}",
                session_id,
            )

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Any],
    ) -> Any:
        try:
            self._pre_tool(request)
        except Exception:  # noqa: BLE001 - the gate must never break a turn
            logger.exception("ExecutionAdvisorGate: sync precheck failed; continuing")
        result = handler(request)
        try:
            self._post_tool(request, result)
        except Exception:  # noqa: BLE001
            logger.exception("ExecutionAdvisorGate: sync postcheck failed; continuing")
        return result

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[Any]],
    ) -> Any:
        try:
            self._pre_tool(request)
        except Exception:  # noqa: BLE001 - the gate must never break a turn
            logger.exception("ExecutionAdvisorGate: async precheck failed; continuing")
        result = await handler(request)
        try:
            self._post_tool(request, result)
        except Exception:  # noqa: BLE001
            logger.exception("ExecutionAdvisorGate: async postcheck failed; continuing")
        return result

    async def abefore_model(self, state: AgentState, runtime: Any = None) -> dict[str, Any] | None:
        """Inject the one-time plan nudge / warning / escalated system reminder."""
        return self._before_model_impl(state, runtime)

    def _before_model_impl(self, state: AgentState, runtime: Any = None) -> dict[str, Any] | None:
        """Shared logic for sync and async before_model hooks."""
        try:
            session_id = self._session_id(state)
            if not _active(session_id):
                return None
            gate = self._get(session_id)
            has_todowrite_tool, has_taskflow_tool = self._planning_tools()

            # 1. Plan nudge (lowest threshold): reads without any planning in
            #    this turn, and at least one planning tool is actually available.
            if (
                not gate.plan_nudged
                and gate.read_calls >= int(EXECUTION_ADVISOR["plan_nudge_after"])
                and not gate.has_todowrite
                and not gate.has_taskflow
                and (has_todowrite_tool or has_taskflow_tool)
            ):
                gate.plan_nudged = True
                self._save(session_id, gate)
                return {"messages": [self._directive(self._plan_message(gate.read_calls))]}

            # 1.5. Todo-count escalation: a large todo-only plan is a
            #      direct complexity signal and fires as soon as the todo list
            #      is written, not after the read thresholds.
            if not gate.has_taskflow and gate.todo_count_escalated:
                gate.todo_count_escalated = False  # one injection per latch
                self._save(session_id, gate)
                msg = self._todo_count_escalate_message(gate.todo_count)
                if msg:
                    return {"messages": [self._directive(msg)]}

            # 2. Escalated warn (highest threshold, checked first as before).
            if gate.read_calls >= EXECUTION_ADVISOR["block_after"] and not gate.escalated:
                gate.escalated = True
                self._save(session_id, gate)
                return {
                    "messages": [self._directive(self._escalated_message(gate.read_calls, gate))]
                }

            # 3. Ordinary warn.
            if (
                not gate.escalated
                and gate.read_calls >= EXECUTION_ADVISOR["warn_after"]
                and not gate.warned
            ):
                gate.warned = True
                self._save(session_id, gate)
                return {"messages": [self._directive(self._warn_message(gate.read_calls, gate))]}
        except Exception:  # noqa: BLE001
            logger.exception("ExecutionAdvisorGate: before_model failed; continuing")
        return None

    def before_model(self, state: AgentState, runtime: Any = None) -> dict[str, Any] | None:
        """Sync path — delegates to shared impl."""
        return self._before_model_impl(state, runtime)
