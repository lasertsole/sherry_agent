"""Three action-dispatch tools over the existing TaskFlow module functions.

The 19 taskflow_* tools are thin wrappers around one SQLite flow store; the
model previously paid for 18 schemas. This module exposes three grouped
surfaces instead:

- ``taskflow``    — lifecycle and budget (create / plan / finish / fail /
  cancel / replan / set_waiting / budget)
- ``taskflow``    — step work (run_task / update_steps / dispatch / resume
  / wait_all)
- ``taskflow_inspect`` — read-only reporting (summary / progress / list)

The original module tools stay intact: tests and internal callers keep their
Python entry points (notably ``delivery.py``'s direct ``taskflow_resume``
import), while the merged classes only validate and dispatch. Parameters are
matched against each module function's real signature, so a shared flat model
can never forward ``expected_revision`` to ``taskflow_create`` or a newer
field the dispatcher does not know about.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, ClassVar

from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from pydantic import BaseModel, Field

from agent.tools.pub_base import SessionId
from ._shared import tool_coroutine
from .taskflow_budget import taskflow_budget
from .taskflow_cancel import taskflow_cancel
from .taskflow_complete_step import taskflow_complete_step
from .taskflow_create import taskflow_create
from .taskflow_dispatch import taskflow_dispatch
from .taskflow_fail import taskflow_fail
from .taskflow_finish import taskflow_finish
from .taskflow_list import taskflow_list
from .taskflow_plan import taskflow_plan
from .taskflow_progress import taskflow_progress
from .taskflow_replan import taskflow_replan
from .taskflow_resume import taskflow_resume
from .taskflow_run_task import taskflow_run_task
from .taskflow_set_waiting import taskflow_set_waiting
from .taskflow_summary import taskflow_summary
from .taskflow_update_steps import taskflow_update_steps
from .taskflow_wait_all import taskflow_wait_all
from .taskflow_template import taskflow_load_template, taskflow_save_template

FLOW_ACTIONS = (
    "create",
    "plan",
    "finish",
    "fail",
    "cancel",
    "replan",
    "set_waiting",
    "budget",
    "save_as_template",
    "load_from_template",
)
STEP_ACTIONS = ("run_task", "update_steps", "dispatch", "resume", "complete_step", "wait_all")
INSPECT_ACTIONS = ("summary", "progress", "list")

_FLOW_TOOLS: dict[str, BaseTool] = {
    "create": taskflow_create,
    "plan": taskflow_plan,
    "finish": taskflow_finish,
    "fail": taskflow_fail,
    "cancel": taskflow_cancel,
    "replan": taskflow_replan,
    "set_waiting": taskflow_set_waiting,
    "budget": taskflow_budget,
    "save_as_template": taskflow_save_template,
    "load_from_template": taskflow_load_template,
}
_STEP_TOOLS: dict[str, BaseTool] = {
    "run_task": taskflow_run_task,
    "update_steps": taskflow_update_steps,
    "dispatch": taskflow_dispatch,
    "resume": taskflow_resume,
    "complete_step": taskflow_complete_step,
    "wait_all": taskflow_wait_all,
}
_INSPECT_TOOLS: dict[str, BaseTool] = {
    "summary": taskflow_summary,
    "progress": taskflow_progress,
    "list": taskflow_list,
}
_GLOBAL_ACTION_TOOL: dict[str, str] = {
    **{action: "taskflow" for action in FLOW_ACTIONS},
    **{action: "taskflow" for action in STEP_ACTIONS},
    **{action: "taskflow_inspect" for action in INSPECT_ACTIONS},
}

# Signatures cannot express "empty string is missing" for these. A group means
# "at least one of these must be present" (resume accepts a key or a result).
_ONE_OF_REQUIRED: dict[str, tuple[tuple[str, ...], ...]] = {
    "resume": (("child_session_key", "result", "approval_context"),),
}
# The old taskflow_budget surface took action=query|set. Keep those accepted
# as aliases so a model that remembers the old shape reaches the budget action
# instead of burning a retry on an unknown action.
_BUDGET_ACTION_ALIASES: set[str] = {"query", "set"}


class TaskflowFlowInput(BaseModel):
    """Lifecycle and budget parameters; only the action's own fields are used."""

    action: str = Field(
        description=(
            "One of: create, plan, finish, fail, cancel, replan, set_waiting, budget, "
            "save_as_template, load_from_template. Required fields by action: create→flow_id; "
            "plan→goal; finish/fail/cancel/set_waiting/replan→flow_id; budget→flow_id; "
            "save_as_template→flow_id,name; load_from_template→name,flow_id. "
            "cancel also accepts rollback_files=false to keep files unchanged."
        ),
        json_schema_extra={
            "enum": [
                "create",
                "plan",
                "finish",
                "fail",
                "cancel",
                "replan",
                "set_waiting",
                "budget",
                "save_as_template",
                "load_from_template",
            ]
        },
    )
    flow_id: str | None = Field(
        default=None,
        description="Flow id. create: a new id; plan: optional existing/planned id; every other action: required.",
    )
    goal: str | None = Field(default=None, description="Goal to decompose into steps (plan).")
    description: str | None = Field(
        default=None, description="Human-readable flow description (create)."
    )
    ack_dup: bool | None = Field(
        default=None,
        description=(
            "create/plan: set True to skip the duplicate-goal check after reviewing "
            "the possible-duplicate warning."
        ),
    )
    initial_state: dict | None = Field(
        default=None, description="Initial state object stored on the flow (create)."
    )
    environment: dict | None = Field(
        default=None,
        description=(
            "Task-level facts stored on the flow and injected into every step child's "
            "system prompt (create). Values may be credential REFERENCES (keychain://...) "
            "— secrets are never stored or resolved here."
        ),
    )
    deadline_hours: float | None = Field(
        default=None,
        description="Overall deadline in hours; an expired flow is failed by the sweeper (create).",
    )
    resumed_from: str | None = Field(
        default=None,
        description="Predecessor flow id this flow replaces; the predecessor is marked superseded (create).",
    )
    todo_content: str | None = Field(
        default=None,
        description="Pending todo that roots the flow's GC; defaults to description (create).",
    )
    todo_category: str | None = Field(
        default=None, description="Category of the root todo; default quick (create)."
    )
    name: str | None = Field(
        default=None,
        description="Template name (save_as_template/load_from_template); 1-64 safe filename chars.",
    )
    context: str | None = Field(default=None, description="Extra planning context (plan).")
    max_steps: int | None = Field(
        default=None, description="Maximum planned steps; default 8 (plan)."
    )
    summary: str | None = Field(default=None, description="Completion summary (finish).")
    reason: str | None = Field(
        default=None, description="Failure, cancellation, or replan reason (fail/cancel/replan)."
    )
    wait_reason: str | None = Field(
        default=None, description="What the flow is waiting for (set_waiting)."
    )
    blocked_step_id: str | None = Field(
        default=None, description="Step that triggered the replan (replan)."
    )
    keep_done: bool | None = Field(
        default=None, description="Keep completed steps unchanged on replan; default true."
    )
    expected_revision: int | None = Field(
        default=None,
        description="Optimistic-lock revision from taskflow_inspect; pass on mutations to fail fast on concurrent writers.",
    )
    rollback_files: bool | None = Field(
        default=None,
        description=(
            "cancel: roll files changed during the flow back to its start checkpoint "
            "(default true; false keeps every file)."
        ),
    )
    budget_action: str | None = Field(
        default=None, description="For action=budget only: query (default) or set."
    )
    token_budget: int | None = Field(
        default=None, description="Positive token cap for budget_action=set."
    )
    session_id: SessionId = ""


class TaskflowStepInput(BaseModel):
    """Step execution parameters; only the action's own fields are used."""

    action: str = Field(
        description=(
            "One of: run_task, update_steps, dispatch, resume, complete_step, wait_all. "
            "Required fields by action: run_task→flow_id,task; update_steps→flow_id,steps; "
            "dispatch→flow_id,step_ids; resume→flow_id,child_session_key or result; "
            "complete_step→flow_id,step_id,result (the MAIN session did the work); "
            "wait_all→flow_id."
        ),
        json_schema_extra={
            "enum": ["run_task", "update_steps", "dispatch", "resume", "complete_step", "wait_all"]
        },
    )
    flow_id: str | None = Field(default=None, description="Target flow id.")
    task: str | None = Field(
        default=None, description="Step task text dispatched to the child (run_task)."
    )
    label: str | None = Field(default=None, description="Short step label (run_task).")
    expected_revision: int | None = Field(
        default=None,
        description="Optimistic-lock revision from taskflow_inspect; pass on mutations to fail fast on concurrent writers.",
    )
    depends_on: list[str] | None = Field(
        default=None,
        description="Prerequisite step ids; the step stays blocked until every one is done (run_task/update_steps).",
    )
    validation_criteria: str | None = Field(
        default=None,
        description="Natural-language acceptance criteria, judged on resume (run_task/resume).",
    )
    retry_policy: dict | None = Field(
        default=None,
        description="Failure-aware retry: {max_retries, retry_delay_seconds, retry_on} (run_task).",
    )
    aggregate_deps: bool | None = Field(
        default=None,
        description="Append dependency results to the dispatched task text (synthesis step).",
    )
    response_schema: dict | None = Field(
        default=None,
        description="JSON Schema the child's structured result must satisfy (Tier 1 gate).",
    )
    expected_params: dict | None = Field(
        default=None, description="Structured inputs recorded for the report (run_task)."
    )
    input_bindings: dict | None = Field(
        default=None,
        description="Map a param to 'step-A.structured_result.files' to append upstream values to the task (run_task).",
    )
    file_deps: list[str] | None = Field(
        default=None,
        description="Project-relative source files whose changes should trigger re-verification of this step.",
    )
    expected_evidence_chain: list[dict] | None = Field(
        default=None,
        description="Causal evidence contract (id/type/target/depends_on) verified by CompletionJudge.",
    )
    allowed_paths: list[str] | None = Field(
        default=None,
        description="Files/directories this step's child may modify; violations are hard failures.",
    )
    judge_criteria: str | None = Field(
        default=None, description="Semantic acceptance criteria for the step judge (Tier 2)."
    )
    self_evaluate: bool | None = Field(
        default=None,
        description=(
            "Opt into scored self-evaluation (1-10) instead of the binary judge; "
            "requires judge_criteria. score >= min_score passes (run_task)."
        ),
    )
    self_eval_min_score: int | None = Field(
        default=None, description="Passing score for self_evaluate, 1-10 (default 7, run_task)."
    )
    self_eval_max_retries: int | None = Field(
        default=None,
        description="Score-retry cap before a forced pass for self_evaluate (default 5, run_task).",
    )
    judge_model: str | None = Field(
        default=None, description="Optional judge model override (run_task/resume)."
    )
    functional_role: str | None = Field(
        default=None,
        description="Child mode: executor / explore.",
    )
    step_model: str | None = Field(
        default=None, description="Optional child model override (run_task)."
    )
    step_timeout_seconds: float | None = Field(
        default=None, description="Per-step child wall-clock timeout (run_task)."
    )
    priority: int | None = Field(default=None, description="Dispatch ordering hint (run_task).")
    auto: bool | None = Field(
        default=None,
        description=(
            "run_task: True (default) = auto-dispatch when deps met; False = hold this step "
            "for manual dispatch after main-agent review."
        ),
    )
    child_session_key: str | None = Field(
        default=None, description="Completed child session key (resume)."
    )
    result: str | None = Field(default=None, description="Child result text to inject (resume).")
    token_usage: dict | None = Field(
        default=None,
        description="Child spend: {input_tokens, output_tokens, model_name} (resume).",
    )
    structured_result: dict | None = Field(
        default=None,
        description="Pre-parsed structured result to validate instead of parsing result text (resume).",
    )
    step_outcome: str | None = Field(
        default=None,
        description=(
            "success / failure / partial / skipped / blocked; outranks the result gates "
            "(resume). blocked keeps the partial result and the dependents blocked. "
            "approved (with approval_context) re-dispatches the step after a human "
            "approval of a bubbled high-risk keyword."
        ),
    )
    step_id: str | None = Field(
        default=None,
        description="Step id (resume with approval_context: which step to re-dispatch).",
    )
    approval_context: dict | None = Field(
        default=None,
        description=(
            "After the user approves a step child's [NEEDS_APPROVAL] bubble: "
            "{keyword, tool} (optionally args_hash) re-dispatches that step with the "
            "approval. Requires step_outcome='approved'."
        ),
    )
    auto_dispatch: bool | None = Field(
        default=None,
        description=(
            "Dispatch every ready step after resume (unlocked downstream + siblings), replan, or update_steps; default true."
        ),
    )
    steps: list[dict] | None = Field(
        default=None,
        description=(
            "COMPLETE replacement step list (update_steps). Each step needs step_id, task, "
            "depends_on, status (ready|blocked|dispatched|done); optional auto=false holds "
            "the step for manual dispatch after upstream review."
        ),
    )
    step_ids: list[str] | None = Field(
        default=None, description="Ready step ids to dispatch (dispatch)."
    )
    poll_interval_seconds: float | None = Field(
        default=None,
        description=(
            "wait_all poll interval (bounded fallback behind terminal events); default 0.5."
        ),
    )
    session_id: SessionId = ""


class TaskflowInput(TaskflowFlowInput, TaskflowStepInput):
    """Union of the lifecycle and step schemas for the merged ``taskflow`` tool."""

    action: str = Field(
        description=(
            "One of: create, plan, finish, fail, cancel, replan, set_waiting, budget, "
            "save_as_template, load_from_template, run_task, update_steps, dispatch, "
            "resume, complete_step, wait_all. Only the chosen action's fields are used "
            "(cancel additionally accepts rollback_files=false to keep files)."
        ),
        json_schema_extra={"enum": [*FLOW_ACTIONS, *STEP_ACTIONS]},
    )


class TaskflowInspectInput(BaseModel):
    """Read-only reporting parameters."""

    action: str = Field(
        description=(
            "One of: summary, progress, list. Required fields by action: "
            "summary→flow_id; progress→flow_id; list→none."
        ),
        json_schema_extra={"enum": ["summary", "progress", "list"]},
    )
    flow_id: str | None = Field(default=None, description="Target flow id (summary/progress).")
    status_filter: str | None = Field(
        default=None,
        description="list filter: active (running+waiting, default) | all | running | waiting | done | failed | cancelled.",
    )
    session_id: SessionId = ""


def _accepted_and_required(tool: BaseTool, action: str) -> tuple[set[str], list[str]]:
    """Read the module function's real signature, not a hand-maintained table."""
    parameters = inspect.signature(tool_coroutine(tool)).parameters
    accepted = {name for name in parameters if name not in {"session_id", "run_manager"}}
    required = [
        name
        for name, parameter in parameters.items()
        if name not in {"session_id", "run_manager"}
        and parameter.default is inspect.Parameter.empty
    ]
    return accepted, required


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or value == []


def _error(tool_name: str, action: str, message: str, accepted: set[str] | None = None) -> str:
    suffix = f" Accepted parameters: {', '.join(sorted(accepted))}." if accepted else ""
    return f"Error: {tool_name} action='{action}': {message}.{suffix}"


class _MergedTaskflowTool(BaseTool):
    """Shared validation + dispatch for the three grouped tools."""

    action_tools: ClassVar[dict[str, BaseTool]] = {}
    tool_label: ClassVar[str] = "taskflow"

    def _unknown_action(self, action: str) -> str:
        if action in _BUDGET_ACTION_ALIASES:
            return (
                f"Error: {self.name} does not support action '{action}'. "
                f"Use taskflow(action='budget', budget_action='{action}') instead."
            )
        suggestion = _GLOBAL_ACTION_TOOL.get(action)
        if suggestion and suggestion != self.name:
            return (
                f"Error: {self.name} does not support action '{action}'. "
                f"Use {suggestion}(action='{action}') instead."
            )
        return (
            f"Error: {self.name} has unknown action '{action}'. "
            f"Available: {', '.join(sorted(self.action_tools))}."
        )

    def _normalize_action(self, action: str, kwargs: dict[str, Any]) -> str:
        """Accept the old taskflow_budget(action=query|set) shape as an alias."""
        if self.name == "taskflow" and action in _BUDGET_ACTION_ALIASES:
            if not kwargs.get("budget_action"):
                kwargs["budget_action"] = action
            return "budget"
        return action

    def _resolve(
        self, action: str, session_id: str, kwargs: dict[str, Any]
    ) -> tuple[dict, str | None]:
        tool = self.action_tools.get(action)
        if tool is None:
            return {}, self._unknown_action(action)
        if action == "wait_all":
            # The whole-flow wait is bounded only by the auto-computed DAG
            # critical-path timeout; a model/caller-supplied short override
            # must not wake the main agent mid-flow.
            kwargs.pop("timeout_seconds", None)
        accepted, required = _accepted_and_required(tool, action)
        payload: dict[str, Any] = {}
        for name in accepted:
            if name == "action":
                continue  # the module's own action (budget) is mapped below
            value = kwargs.get(name)
            if value is not None:
                payload[name] = value
        if action == "budget" and "action" in accepted and kwargs.get("budget_action") is not None:
            payload["action"] = kwargs["budget_action"]
        missing = [name for name in required if _is_missing(payload.get(name))]
        if not missing:
            for group in _ONE_OF_REQUIRED.get(action, ()):
                if all(_is_missing(payload.get(name)) for name in group):
                    missing.append(" or ".join(group))
        if missing:
            return payload, _error(
                self.name,
                action,
                f"missing required parameter(s): {', '.join(missing)}",
                accepted,
            )
        payload["session_id"] = session_id
        return payload, None

    async def _dispatch_async(self, action: str, session_id: str, kwargs: dict[str, Any]) -> str:
        action = self._normalize_action(action, kwargs)
        payload, error = self._resolve(action, session_id, kwargs)
        if error is not None:
            return error
        tool = self.action_tools[action]
        try:
            result = await tool_coroutine(tool)(**payload)
        except Exception as exc:  # noqa: BLE001 - tool boundary returns readable text
            return f"Error: {self.name} action='{action}' failed: {type(exc).__name__}: {exc}"
        return str(result)

    def _run(self, action: str, session_id: str = "", **kwargs: Any) -> str:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._dispatch_async(action, session_id, kwargs))
        return (
            f"Error: {self.name} is async; call it with await/ainvoke instead of a "
            "synchronous invoke inside a running event loop."
        )

    async def _arun(self, action: str, session_id: str = "", **kwargs: Any) -> str:
        return await self._dispatch_async(action, session_id, kwargs)


class TaskflowTool(_MergedTaskflowTool):
    name: str = "taskflow"
    description: str = (
        "TaskFlow DAG orchestration. Choose action, then pass that action's fields. "
        "Lifecycle: create(flow_id), plan(goal), finish/fail/cancel/set_waiting/replan(flow_id), "
        "budget(flow_id, budget_action=query|set), save_as_template(flow_id,name), "
        "load_from_template(name,flow_id). "
        "Steps: run_task(flow_id,task), update_steps(flow_id,steps COMPLETE list), "
        "dispatch(flow_id,step_ids), resume(flow_id,child_session_key or result), wait_all(flow_id). "
        "plan registers steps AND auto-dispatches the initial ready set; dependents stay blocked. "
        "run_task dispatches a detached child; depends_on blocks until prerequisites are done; "
        "response_schema/judge_criteria gate the result on resume; resume, replan, and update_steps "
        "auto-dispatch their ready steps unless auto_dispatch=false; a step with auto=false is "
        "held READY for main-agent review and explicit dispatch even when deps complete; "
        "wait_all waits for the WHOLE flow — "
        "following auto-dispatched waves and retry replacements until no dispatched "
        "steps remain or the flow is terminal (its timeout is auto-computed from the "
        "DAG critical path and cannot be shortened; polling only this flow's children). "
        "Pass expected_revision on mutations to fail fast; a conflict returns the latest revision. "
        "cancel rolls back the flow's file changes by default; pass rollback_files=false to keep them. "
        "create/plan warn about a similar ACTIVE flow: reuse it, or re-call with ack_dup=true. "
        "Terminal actions reject later mutations."
    )
    args_schema: ArgsSchema | None = TaskflowInput
    action_tools: ClassVar[dict[str, BaseTool]] = {**_FLOW_TOOLS, **_STEP_TOOLS}
    tool_label: ClassVar[str] = "taskflow"


class TaskflowInspectTool(_MergedTaskflowTool):
    name: str = "taskflow_inspect"
    description: str = (
        "Read-only TaskFlow reporting, safe to run alongside other tools. Choose action: "
        "summary (flow_id) returns status, revision, steps and results; "
        "progress (flow_id) returns completion percentage, counts and next steps; "
        "list (optional status_filter) returns this session's flows."
    )
    args_schema: ArgsSchema | None = TaskflowInspectInput
    action_tools: ClassVar[dict[str, BaseTool]] = _INSPECT_TOOLS
    tool_label: ClassVar[str] = "taskflow_inspect"


TASKFLOW_MERGED_TOOLS: list[BaseTool] = [
    TaskflowTool(),
    TaskflowInspectTool(),
]

__all__ = [
    "FLOW_ACTIONS",
    "INSPECT_ACTIONS",
    "STEP_ACTIONS",
    "TASKFLOW_MERGED_TOOLS",
    "TaskflowFlowInput",
    "TaskflowInspectInput",
    "TaskflowInspectTool",
    "TaskflowInput",
    "TaskflowStepInput",
    "TaskflowTool",
]
