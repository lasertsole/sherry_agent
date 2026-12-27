"""``taskflow_plan`` — decompose a goal into a dependency-ordered flow.

The plan half of the loop closure: instead of hand-authoring a step list, the
model states the goal and this tool asks an auxiliary LLM (temperature 0) for a
dependency-ordered decomposition, creates the flow, registers every step
BLOCKED/READY, and dispatches the initial ready set (the no-dependency siblings)
through the same batch dispatch path a manual call uses. The model reviews the
printed plan while those children run; ``resume``, ``replan`` and
``update_steps`` auto-dispatch their ready steps too, so ``taskflow_dispatch``
is only for a failed spawn retry or an explicit ``auto_dispatch=False`` hold.
"""

from __future__ import annotations

import hashlib
import json

from langchain_core.tools import tool
from loguru import logger

from agent.tools.pub_base import SessionId
from config.features import TASKFLOW_INFRA

from ..config import StepStatus
from ..registry import store_sqlite
from ..registry.store_sqlite import FlowExistsError
from ._plan_guard import (
    format_plan_violations as format_plan_violations,
    reduce_transitive_deps as reduce_transitive_deps,
    validate_plan_against_constraints as validate_plan_against_constraints,
)
from ._shared import (
    bind_flow_todo,
    compensate_flow_without_todo,
    default_state,
    is_auto_dispatch_step,
    is_terminal,
    manual_dispatch_checkpoint_hint,
    new_step,
    refresh_step_chains,
    requester_session_key,
    stamp_creator_flow_context,
    stamp_flow_checkpoint,
    step_status,
)

#: Steps beyond this are dropped (the planner is told, but never trusted).
PLAN_MAX_STEPS = 12

_SYSTEM_PROMPT = """You decompose a goal into a dependency-ordered step list for a DAG executor.

Return ONLY a JSON array of steps, in an order where dependencies come first:

[{"step_id": "step-1", "task": "...", "depends_on": [], \
"judge_criteria": "optional acceptance criteria", "response_schema": {optional JSON schema}, \
"skills": ["optional", "skill-names"], "file_deps": ["optional/project-relative-files"], \
"expected_evidence_chain": [{"id": "fetch-spec", "type": "data_source", "target": "https://...", "description": "why", "expected_output": "what", "depends_on": null}], \
"allowed_paths": ["optional/project-relative-files-or-dirs"]}]

Rules:
* ``step_id`` values are unique and stable ("step-1", "step-2", ...).
* ``depends_on`` may only reference steps defined EARLIER in your array. Never \
create a cycle.
* Each ``task`` is a self-contained instruction for a worker agent: what to do, \
what to produce. Include the concrete artefact or command when it is known.
* When an Original user request is provided, EVERY requirement it states must \
be covered by the step tasks (named API/fields, edge cases, error behavior, \
tests, docs). Do not silently drop a clause when writing the plan.
* Preserve the original request's generality. Never narrow a general syntax, \
type, API, or behavior to only the concrete examples listed in the request \
(for example, turning a general type expression into a single identifier). \
When a step extends an existing parser/grammar/AST/schema, instruct the \
worker to reuse the repository's existing construct or helper for that \
syntax instead of inventing a narrower token, field, or format.
* Preserve the original request's LITERAL semantics: do NOT invent semantic \
rules, ordered value tables, field orders, defaults, or canonical orderings \
the request does not state. If a value order or formatting contract is defined \
by repository metadata/spec/tests, instruct the worker to derive it from that \
source instead of writing an invented table into the task. Follow the request's \
explicit wording even when a shorter or broader interpretation seems convenient.
* When a task defines explicit ordering, precedence, or scope interactions \
between operations, preserve the exact ordering and scope semantics stated by \
the request. Require the verification step to exercise those interactions \
under relevant restricted/partial inputs.
* Verification must check any externally defined ordering, format, or value \
contract against repository metadata/spec/tests, not only round-trip or \
self-authored expectations.
* If a step adds tests, tell the worker to prefix new test functions and helpers \
with a unique task/agent-specific prefix (for example `TestAgent_` / `agent_`) so \
they cannot collide with existing or downstream test suites.
* Add ``judge_criteria`` when a step's result can be checked objectively; add \
``response_schema`` when the step must return structured JSON.
* Add ``skills`` when an existing skill's SKILL.md should be handed to the \
worker as its instructions (name the skill EXACTLY as the skills index spells \
it). The system prepends those SKILL.md files to the step's task when it is \
dispatched, so the task text itself should stay focused on the deliverable.
* Add ``file_deps`` when this step verifies code that other steps may change: \
list the project-relative source files its verification depends on. The \
finish-time regression gate replays this step's verification first when one \
of those files was written by another step.
* Add ``expected_evidence_chain`` as a CAUSAL chain, not a flat checklist: \
every node needs ``id``, ``type`` (``data_source`` / ``file_modification`` / \
``verification``) and ``target``; ``depends_on`` names the preceding node id \
or is null for the chain head. The child sees this contract at dispatch time, \
and CompletionJudge checks its coverage and boundary against real tool calls.
* Add ``allowed_paths`` to declare the files/directories the child may modify. \
Changes outside this boundary are hard failures. Omit the field only when the \
step legitimately has no filesystem scope.
* ``depends_on`` lists ONLY direct prerequisites — never repeat transitive \
ancestors (when step-3 depends on step-2 which depends on step-1, step-3 \
lists only step-2). It is for REAL data dependencies only (a step that consumes \
another step's output). Independent steps MAY be siblings so they can run \
concurrently, but do not split work solely to create parallelism; keep the \
plan as small and coherent as the task needs.
* Verification/test-only work is NOT a separate step by default: fold running \
tests or checks into the adjacent implementation step's task. Only create a \
dedicated verification step when it needs an independent role or isolated \
environment; simple checks belong in the implementation step or in the main \
agent's own verification.
* For a dedicated verification step, require boundary evidence: its \
``judge_criteria`` or ``expected_evidence_chain`` must cover at least one \
boundary (restricted/partial configuration, default/empty input, ordering or \
scope-end interaction, counter/state classification) and map back to the \
original requirements.
* A step may carry ``"auto": false`` to prevent auto-dispatch: the step is NOT \
auto-dispatched when its dependencies complete. The main agent must review \
upstream results and explicitly dispatch it (possibly with an adjusted task). \
Use this for checkpoint steps where the main agent should inspect previous \
results before this step runs. Default is ``"auto": true``. Do NOT overuse: \
every ``auto: false`` step adds one main-agent turn (cost).
* Use only as many steps as genuinely needed (1-12). No prose, no markdown \
fence: the JSON array only.
"""


def _build_prompt(
    goal: str,
    context: str | None,
    max_steps: int,
    source_task: str | None = None,
    hard_constraints: list[str] | None = None,
) -> str:
    lines = [f"Goal: {goal}"]
    if source_task:
        lines.append(
            "\nOriginal user request (authoritative — cover every requirement in the plan):\n"
            f"{source_task}"
        )
    constraints = [str(item).strip() for item in (hard_constraints or []) if str(item).strip()]
    if constraints:
        lines.append(
            "\nHard constraints (authoritative — override conflicting task text):\n"
            + "\n".join(f"- {item}" for item in constraints)
        )
    if context:
        lines.append(f"\nContext:\n{context}")
    lines.append(f"\nReturn at most {max_steps} steps.")
    return "\n".join(lines)


def _parse_plan(raw: str) -> list[dict]:
    """Parse the planner's JSON array (tolerating a fenced block)."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("planner returned no JSON array")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, list):
        raise ValueError("planner returned a non-list")
    plan: list[dict] = []
    seen: set[str] = set()
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        step_id = str(entry.get("step_id") or "").strip()
        task = str(entry.get("task") or "").strip()
        if not step_id or not task or step_id in seen:
            continue
        deps = [str(dep).strip() for dep in (entry.get("depends_on") or []) if str(dep).strip()]
        # A dependency on a step that does not exist yet would create a flow the
        # DAG can never unlock, so it is dropped rather than trusted.
        unknown = [dep for dep in deps if dep not in seen]
        if unknown:
            deps = [dep for dep in deps if dep in seen]
        seen.add(step_id)
        raw_file_deps = entry.get("file_deps")
        file_deps = (
            [dep.strip() for dep in raw_file_deps if isinstance(dep, str) and dep.strip()]
            if isinstance(raw_file_deps, list)
            else None
        )
        raw_chain = entry.get("expected_evidence_chain")
        chain = (
            [node for node in raw_chain if isinstance(node, dict)]
            if isinstance(raw_chain, list)
            else None
        )
        raw_allowed = entry.get("allowed_paths")
        allowed_paths = (
            [path.strip() for path in raw_allowed if isinstance(path, str) and path.strip()]
            if isinstance(raw_allowed, list)
            else None
        )
        plan.append(
            {
                "step_id": step_id,
                "task": task,
                "depends_on": deps,
                "judge_criteria": entry.get("judge_criteria"),
                "response_schema": entry.get("response_schema"),
                # Skill names whose SKILL.md the dispatch path prepends.
                # ``None``/absent = no binding (the historical behaviour).
                "skills": entry.get("skills"),
                # Project-relative files this step's verification depends on.
                "file_deps": file_deps or None,
                "expected_evidence_chain": chain or None,
                "allowed_paths": allowed_paths or None,
                "auto": entry.get("auto") if isinstance(entry.get("auto"), bool) else None,
            }
        )
    if not plan:
        raise ValueError("planner returned no usable steps")
    return plan


@tool("taskflow_plan")
async def taskflow_plan(
    goal: str,
    flow_id: str = "",
    context: str | None = None,
    max_steps: int = 8,
    ack_dup: bool = False,
    session_id: SessionId = "",
) -> str:
    """Decompose a goal into a dependency-ordered TaskFlow and start its ready set.

    Creates the flow, registers every planned step (blocked, or ready when it
    has no dependencies), then auto-dispatches every initial ready step through
    the batch dispatch path. The no-dependency siblings therefore start in
    parallel without the model naming each one, while steps with unmet
    dependencies stay blocked for a later auto-dispatched wave. A failed spawn
    is fail-open and leaves that step ready.

    The printed plan reflects the post-dispatch statuses. Fix it with
    ``taskflow_update_steps`` (its ready steps auto-dispatch too unless
    ``auto_dispatch=False``); dispatch a remaining ready step with
    ``taskflow_dispatch`` only as a failed-spawn retry or explicit opt-out.

    An active same-session flow with a similar goal is reported as a possible
    duplicate; pass ``ack_dup=True`` to confirm this is a different task.
    """
    goal = (goal or "").strip()
    if not goal:
        return "Error: goal is required"
    flow_id = (flow_id or "").strip()
    if not flow_id:
        # Stable across processes (hash() is randomized per interpreter). The
        # session id is part of the seed because flow_id is a GLOBAL primary key
        # while ownership is per-session: two sessions planning the same goal
        # must get different ids, or the second insert collides.
        seed = f"{session_id}\x1f{goal}".encode()
        flow_id = f"plan-{hashlib.sha256(seed).hexdigest()[:10]}"
    limit = max(1, min(int(max_steps or 8), PLAN_MAX_STEPS))

    existing = await store_sqlite.get_flow(flow_id, session_id)
    if existing is not None:
        return _existing_flow_reply(existing, flow_id, session_id)

    # Refuse BEFORE spending a planner call: the flow could not be created anyway.
    if not ack_dup:
        from ._duplicates import duplicate_flow_message, find_duplicate_flow

        duplicate = await find_duplicate_flow(session_id, goal, goal)
        if duplicate is not None:
            return duplicate_flow_message(duplicate)

    active_flows = store_sqlite.get_active_flows_sync(session_id)
    if len(active_flows) >= TASKFLOW_INFRA["max_flows_per_session"]:
        return (
            f"Error: session already has {len(active_flows)} active flows "
            f"(max {TASKFLOW_INFRA['max_flows_per_session']}). Finish or cancel existing "
            "flows before planning a new one."
        )

    from ._source_task import read_current_user_task, split_source_task

    source_task = read_current_user_task(session_id)
    source_core, hard_constraints = split_source_task(source_task)

    plan = await _generate_plan(goal, context, limit, source_core, hard_constraints)
    if isinstance(plan, str):
        return plan

    created = await _create_planned_flow(flow_id, goal, plan, source_task, session_id)
    if isinstance(created, str):
        return created
    flow, steps = created

    auto_dispatch_note, flow, steps = await _auto_dispatch_ready_steps(
        flow_id, flow, steps, session_id
    )
    return _format_plan_report(goal, flow_id, flow, steps, auto_dispatch_note)


def _existing_flow_reply(existing: dict, flow_id: str, session_id: str) -> str:
    """Reply for an already-created flow (terminal, empty, or idempotent)."""
    if is_terminal(existing["status"]):
        return (
            f"Error: flow_id '{flow_id}' already exists and is terminal "
            f"(status={existing['status']}); pass another flow_id to plan new work"
        )
    if not existing["state"].get("steps"):
        # An EMPTY non-terminal flow (typically created by
        # taskflow(action='create') under the same id) used to answer every
        # plan retry with "already planned (idempotent): steps: 0" — a dead
        # end that could never run. Name the way out.
        return (
            f"Error: flow_id '{flow_id}' already exists but has 0 steps "
            f"(status={existing['status']}); nothing was planned. Register the steps "
            "with taskflow(action='update_steps', flow_id=..., steps=[...]), or cancel "
            "the empty flow and plan again."
        )
    stamp_creator_flow_context(session_id, flow_id)
    return (
        f"TaskFlow already planned (idempotent): flow_id={flow_id}, "
        f"revision={existing['expected_revision']}, status={existing['status']}; "
        "nothing new was created. Inspect with taskflow_inspect(action='summary'); ready "
        "steps auto-dispatch — if one remains ready because auto-dispatch failed/disabled, "
        "retry it with taskflow(action='dispatch')."
    )


async def _generate_plan(
    goal: str,
    context: str | None,
    limit: int,
    source_core: str,
    hard_constraints: list[str],
) -> list[dict] | str:
    """Ask the auxiliary planner for a constraint-valid step list (one retry)."""
    # lazy re-export resolved through models/__init__.__getattr__
    from models import build_taskflow_llm  # pyright: ignore[reportAttributeAccessIssue]

    prompt = _build_prompt(
        goal,
        context,
        limit,
        source_task=source_core,
        hard_constraints=hard_constraints,
    )
    try:
        llm = build_taskflow_llm(temperature=0)
        plan: list[dict] = []
        for attempt in range(2):
            response = await llm.ainvoke(
                [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ]
            )
            raw = response.content if hasattr(response, "content") else str(response)
            try:
                plan = _parse_plan(str(raw))[:limit]
            except ValueError as exc:
                if attempt == 0:
                    logger.info(
                        "taskflow_plan: planner output was not parseable for '{}': {}; retrying once",
                        goal[:60],
                        exc,
                    )
                    prompt = (
                        f"{prompt}\n\nYour previous response was not a valid JSON array "
                        f"({exc}). Return ONLY the corrected JSON array of steps, with no "
                        "prose or markdown fence."
                    )
                    continue
                raise
            reduce_transitive_deps(plan)
            violations = validate_plan_against_constraints(plan, hard_constraints)
            if not violations:
                break
            if attempt == 0:
                logger.info(
                    "taskflow_plan: planner output violated constraints for '{}': {}; retrying once",
                    goal[:60],
                    "; ".join(violations),
                )
                prompt = f"{prompt}\n\n" + format_plan_violations(
                    violations,
                    header="Your previous plan was rejected for these reason(s):",
                )
                continue
            return "Error: planner output violates task constraints: " + "; ".join(violations)
    except Exception as exc:  # noqa: BLE001 - the tool boundary reports it as text
        logger.warning("taskflow_plan: planner failed for '{}': {}", goal[:60], exc)
        return f"Error: plan generation failed ({type(exc).__name__}: {exc})"
    return plan


async def _create_planned_flow(
    flow_id: str,
    goal: str,
    plan: list[dict],
    source_task: str,
    session_id: str,
) -> tuple[dict, list[dict]] | str:
    """Persist a planned flow with its todo GC root; return (flow, steps) or an error."""
    steps = [
        new_step(
            entry["step_id"],
            entry["task"],
            depends_on=entry["depends_on"],
            status=StepStatus.BLOCKED if entry["depends_on"] else StepStatus.READY,
            response_schema=entry.get("response_schema"),
            judge_criteria=entry.get("judge_criteria"),
            skills=entry.get("skills"),
            file_deps=entry.get("file_deps"),
            auto=entry.get("auto"),
        )
        for entry in plan
    ]

    refresh_step_chains(steps)
    state = default_state(goal, None, creator_session_key=requester_session_key(session_id))
    if source_task:
        state["source_task"] = source_task
    state["steps"] = steps
    stamp_flow_checkpoint(state, session_id)
    try:
        flow = await store_sqlite.create_flow(flow_id, state, session_id=session_id)
    except FlowExistsError:
        # Race: another turn inserted the same stable id after our read. Treat
        # it as the same idempotent answer rather than surfacing a raw conflict.
        existing = await store_sqlite.get_flow(flow_id, session_id)
        if existing is None:
            return f"Error: flow_id '{flow_id}' already exists; pass another flow_id"
        return _existing_flow_reply(existing, flow_id, session_id)

    # Same entry defense as taskflow_create: a planned flow must own a GC root
    # from birth. The goal is the natural todo text.
    try:
        await bind_flow_todo(session_id, flow_id, goal)
    except Exception as exc:  # noqa: BLE001 - report the compensated outcome
        await compensate_flow_without_todo(flow)
        return (
            f"Error: TaskFlow '{flow_id}' was planned but its todo could not be "
            f"bound ({type(exc).__name__}: {exc}); the flow was failed so it cannot "
            "outlive its root. Retry the plan."
        )

    stamp_creator_flow_context(session_id, flow_id)
    return flow, steps


async def _auto_dispatch_ready_steps(
    flow_id: str,
    flow: dict,
    steps: list[dict],
    session_id: str,
) -> tuple[str, dict, list[dict]]:
    """Auto-dispatch the initial ready set and return (note, fresh flow, steps)."""
    # Auto-dispatch the initial ready set: the sibling branches with no
    # dependencies start together instead of waiting for the model to name each
    # id. This is the same batch path a manual dispatch uses, so it takes the
    # flow lock, validates every id and persists every spawned child. Fail-open:
    # a failed spawn leaves its step ready and the plan still returns.
    auto_dispatch_note = ""
    ready_ids = [
        str(step["step_id"])
        for step in steps
        if step_status(step) == StepStatus.READY and is_auto_dispatch_step(step)
    ]
    if not ready_ids:
        auto_dispatch_note = (
            "no initial ready steps (every step has dependencies or is held for manual dispatch)"
        )
    else:
        from .taskflow_dispatch import _dispatch_batch

        try:
            auto_dispatch_note = await _dispatch_batch(
                flow_id=flow_id,
                step_ids=ready_ids,
                session_id=session_id,
                auto=True,
            )
        except Exception as exc:  # noqa: BLE001 - the plan is already durable
            auto_dispatch_note = (
                f"Error: auto-dispatch failed ({type(exc).__name__}: {exc}); "
                "the ready steps remain for a manual dispatch"
            )
            logger.warning("taskflow_plan: auto-dispatch failed for {}: {}", flow_id, exc)
        fresh = await store_sqlite.get_flow(flow_id, session_id)
        if fresh is not None:
            flow = fresh
            steps = list((flow.get("state") or {}).get("steps") or [])
    return auto_dispatch_note, flow, steps


def _format_plan_report(
    goal: str,
    flow_id: str,
    flow: dict,
    steps: list[dict],
    auto_dispatch_note: str,
) -> str:
    """Render the post-dispatch plan summary shown back to the model."""
    lines = [
        f"TaskFlow planned: flow_id={flow_id}, revision={flow['expected_revision']}, "
        f"steps={len(steps)}; todo bound: {goal}",
        f"  auto_dispatch: {auto_dispatch_note}",
    ]
    for step in steps:
        deps = ",".join(step.get("depends_on") or []) or "-"
        gates: list[str] = []
        if step.get("judge_criteria"):
            gates.append("judge")
        if step.get("response_schema"):
            gates.append("schema")
        gate_text = f" gates={','.join(gates)}" if gates else ""
        lines.append(
            f"  [{step['step_id']}] ({step['status']}) deps={deps}{gate_text} {step['task']}"
        )
    checkpoint_hint = manual_dispatch_checkpoint_hint(steps)
    if checkpoint_hint:
        lines.append(f"  {checkpoint_hint}")
    lines.append(
        "Review the plan; if auto-dispatch failed or was disabled, retry any remaining "
        "ready step with taskflow(action='dispatch', flow_id=..., step_ids=[...]); "
        "otherwise change the plan with taskflow(action='update_steps')."
    )
    return "\n".join(lines)


__all__ = ["PLAN_MAX_STEPS", "taskflow_plan"]
