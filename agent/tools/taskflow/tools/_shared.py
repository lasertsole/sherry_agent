"""Shared plumbing for the taskflow tool family (internal module).

Error-text contract: tools NEVER raise business errors to the LLM; they
return human-readable strings prefixed with ``Error:``. Conflict texts embed
the latest revision so the caller can re-read (taskflow_summary) and retry
with the freshest expected_revision.
"""

# allow: SIZE_OK — the family's single shared-plumbing module: DAG status/deps
# primitives, optimistic-lock conflict retry, dispatched-step merge, and the
# full-replace step-list validation contract are consumed by multiple tool
# modules; splitting by helper would fragment one shared contract for no
# cohesion gain.

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from config.features import TASKFLOW_INFRA
from ..clip import clip_text_head_tail
from ..config import TERMINAL_STATUSES, StepStatus
from ..registry import store_sqlite
from ..progress_push import push_taskflow_progress
from ..registry.store_sqlite import FlowConflictError, FlowNotFoundError, UNSET, _Unset

# Bounded optimistic-lock retries for a mutation whose side effect (a spawned
# child session) already happened: losing the write must never drop the child.
PERSIST_MAX_ATTEMPTS = TASKFLOW_INFRA["persist_max_attempts"]


def tool_coroutine(tool: object) -> Callable[..., Awaitable[Any]]:
    """The raw async function behind a ``@tool``-decorated callable.

    LangChain stores it as ``.coroutine`` on the ``StructuredTool`` the
    decorator returns; the ``BaseTool`` annotation our action maps carry does
    not declare it.
    """
    return getattr(tool, "coroutine")


def requester_session_key(session_id: str) -> str:
    """Build the canonical requester session key from a raw LangGraph session id."""
    return f"agent:main:session:{session_id}"


def stamp_creator_flow_context(session_id: str, flow_id: str) -> None:
    """Stamp the creator session with its active flow id.

    Evidence rows are keyed by the raw tool session id, so without this stamp a
    creator's own verification rows stay flow-less and invisible to the
    flow-scoped finish gate. A session can own only one active flow; best-effort
    because the stamp is a lookup hint, never flow state.
    """
    if not session_id or not flow_id:
        return
    try:
        from runtime import StateKey, state_register_mem

        state_register_mem.set_state(str(session_id), StateKey.FLOW_ID, str(flow_id))
    except Exception as exc:  # noqa: BLE001 - evidence stamping is best-effort
        logger.warning("TaskFlow: creator flow stamp failed (fail-open): {}", exc)


def result_hash(
    child_session_key: str,
    result: str,
    step_outcome: str = "",
    *,
    flow_id: str = "",
    step_id: str = "",
) -> str:
    """Fingerprint a resume payload for idempotency.

    The declared outcome is part of the identity ONLY when one is given: the
    delivery pipeline auto-resumes a finished child as ``blocked`` (a goal-loop
    budget exhaustion outranks the gates), and the agent must be able to
    RE-DECLARE the same stored text as a success so the judge actually sees it.
    Without the outcome in the key that second resume was "already resumed" and
    the full result could never be re-judged. TaskFlow chain steps share one
    child session, so ``flow_id`` / ``step_id`` (when supplied) join the key to
    keep identical results on different steps distinct.
    """
    prefix = ""
    if flow_id or step_id:
        prefix = f"{flow_id}\x1f{step_id}\x1f"
    payload = f"{prefix}{child_session_key}\x1f{result}"
    if step_outcome:
        payload = f"{payload}\x1f{step_outcome}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


async def bind_flow_todo(
    session_id: str,
    flow_id: str,
    content: str,
    *,
    category: str = "quick",
) -> None:
    """Create the flow-level GC root for a newly created flow.

    The todo links ``flow_id`` WITHOUT ``step_id``: it represents the whole
    flow, so it stays active until the flow is terminal. Linking the first step
    would let an early step's completion release the root while later steps are
    still running. The insert is a single append, not a full replacement.
    """
    from agent.tools.todolist.service import TodoService  # lazy: cross-tool import

    await TodoService.add_todo(
        session_id,
        content=content,
        flow_id=flow_id,
        category=category,
    )


async def compensate_flow_without_todo(flow: dict, reason: str = "todo_bind_failed") -> None:
    """Best-effort failure for a flow whose GC root could not be created.

    Fail-open: if the compensating write also fails, the unreferenced-flow sweep
    sees a flow with no active reference and collects it after the grace window.
    """
    try:
        await store_sqlite.fail_flow_for_gc(flow, reason=reason)
    except Exception as exc:  # noqa: BLE001 - the sweep is the backstop
        logger.warning(
            "TaskFlow '{}' created without a todo and could not be failed: {}",
            flow.get("flow_id"),
            exc,
        )


async def compensate_orphaned_flows(
    session_id: str, flow_ids: list[str], reason: str
) -> list[dict]:
    """Fail active flows whose GC-root todo was dropped by a full replacement.

    Terminal/missing flows are skipped; a failed flow's live detached children
    are killed (fail-open), and one failure never blocks the rest (the
    unreferenced-flow sweep remains the backstop). Returns the flows actually
    failed, for the caller's warning.
    """
    cancelled: list[dict] = []
    for flow_id in dict.fromkeys(str(fid) for fid in flow_ids if str(fid or "").strip()):
        try:
            flow = await store_sqlite.get_flow(flow_id, session_id)
            if flow is None or is_terminal(str(flow.get("status") or "")):
                continue
            if await store_sqlite.fail_flow_for_gc(flow, reason=reason):
                cancelled.append(flow)
                await _kill_orphaned_children(flow, reason)
        except Exception as exc:  # noqa: BLE001 - the sweep is the backstop
            logger.warning(
                "TaskFlow '{}' orphaned by todo replacement but compensation failed: {}",
                flow_id,
                exc,
            )
    if cancelled:
        try:
            await push_taskflow_progress(session_id)
        except Exception:  # noqa: BLE001 - the push is best-effort
            logger.debug("orphaned-flow progress push failed", exc_info=True)
    return cancelled


async def _kill_orphaned_children(flow: dict, reason: str) -> None:
    """Kill the live children of a flow whose GC root was dropped.

    A flow collected by the garbage collector is not merely cancelled: its
    dispatched children must stop, or they keep producing work for a dead flow
    (and may duplicate the work a new flow starts). Fail-open — a missing
    registry or a refused kill leaves the flow terminal and the sweep's
    ordinary handling in place.
    """
    try:
        from agent.tools.subagent.control.kill import kill_subagent_run_with_cascade
        from agent.tools.subagent.registry.queries import get_run_by_child_session_key
        from agent.tools.subagent.types.registry import ExecutionStatus

        steps = (flow.get("state") or {}).get("steps") or []
        keys = {
            str(step.get("child_session_key") or "").strip()
            for step in steps
            if isinstance(step, dict)
        }
        for key in sorted(keys):
            if not key:
                continue
            run = get_run_by_child_session_key(key)
            if run is None or run.execution.status == ExecutionStatus.TERMINAL:
                continue
            await kill_subagent_run_with_cascade(
                run.run_id,
                reason=f"flow root dropped: {reason}",
                cascade=True,
                requester_session_key=run.controller_session_key,
            )
    except Exception as exc:  # noqa: BLE001 - the flow is already terminal
        logger.warning("orphaned-flow child cleanup failed: {}", exc)


async def notify_flow_todos_completed(session_id: str, flow_id: str) -> int:
    """Mark the finished flow's GC-root todo completed; fail-open."""
    try:
        from agent.tools.todolist.service import TodoService

        return await TodoService.complete_todos_for_flows(session_id, [flow_id])
    except Exception as exc:  # noqa: BLE001 - the sweeper/manual edit is the backstop
        logger.warning("TaskFlow '{}' finished but todo auto-complete failed: {}", flow_id, exc)
        return 0


async def notify_flow_todos_cancelled(session_id: str, flow_id: str) -> int:
    """Mark the failed/cancelled flow's GC-root todo cancelled; fail-open."""
    try:
        from agent.tools.todolist.service import TodoService

        return await TodoService.cancel_todos_for_flows(session_id, [flow_id])
    except Exception as exc:  # noqa: BLE001 - the sweeper/manual edit is the backstop
        logger.warning(
            "TaskFlow '{}' failed/cancelled but todo auto-cancel failed: {}", flow_id, exc
        )
        return 0


def default_state(
    description: str,
    initial_state: dict | None,
    *,
    creator_session_key: str = "",
) -> dict:
    """Build the initial state_json payload with guaranteed invariants.

    ``steps`` and ``results`` are always lists (run_task / resume append to
    them); ``description`` and any caller keys are preserved.
    ``creator_session_key`` associates the flow with the parent session
    for cross-session auto-resume injection.
    """
    state = dict(initial_state or {})
    state["description"] = description or str(state.get("description") or "")
    state["steps"] = list(state.get("steps") or [])
    state["results"] = list(state.get("results") or [])
    if creator_session_key:
        state["creator_session_key"] = creator_session_key
    return state


def stamp_flow_checkpoint(state: dict, session_id: str) -> None:
    """Record a fail-open flow-start shadow marker in the flow state.

    A missing marker simply leaves file rollback disabled for this flow: flow
    creation never fails because a snapshot could not be taken.
    """
    if not session_id or state.get("start_checkpoint"):
        return
    try:
        from agent.tools.pub_base.shadow_git import flow_checkpoint

        marker = flow_checkpoint(session_id)
    except Exception as exc:  # noqa: BLE001 - snapshots are best-effort
        logger.warning("TaskFlow: start checkpoint failed (fail-open): {}", exc)
        return
    if marker:
        state["start_checkpoint"] = marker


def not_found_error(flow_id: str) -> str:
    return f"Error: TaskFlow '{flow_id}' not found"


def terminal_error(flow_id: str, status: str) -> str:
    return (
        f"Error: TaskFlow '{flow_id}' is terminal (status={status}); no further mutations allowed"
    )


def conflict_error(exc: FlowConflictError) -> str:
    return f"Error: {exc}"


def is_terminal(status: str) -> bool:
    return status in TERMINAL_STATUSES


# Expectation / metadata fields a step may carry on top of the DAG core. Every
# one is optional and only written when the caller provided it, so a flow with
# no expectations stays byte-identical to a pre-closure one (backward compat).
_OPTIONAL_STEP_FIELDS: tuple[str, ...] = (
    # Expectation side (the "expected" half of the closure):
    "expected_params",  # structured inputs this step is supposed to work on
    "response_schema",  # JSON Schema the structured result must satisfy
    "judge_criteria",  # semantic acceptance criteria for the LLM judge
    "judge_model",  # model override for that judge
    "validation_criteria",  # legacy text criteria (still judged when present)
    "expected_evidence_chain",  # causal evidence contract checked by CompletionJudge
    "allowed_paths",  # modification boundary checked by CompletionJudge
    # Execution metadata:
    "functional_role",  # sub-agent specialization
    "step_model",  # child model override
    "step_timeout_seconds",  # per-step child run timeout
    "priority",  # dispatch ordering hint
    "input_bindings",  # upstream structured fields bound as inputs
    "retry_policy",  # existing: failure retry policy
    "skills",  # skill names whose SKILL.md is prepended at dispatch (see _skill_prepend)
    "file_deps",  # project-relative files this step's verification depends on
    "auto",  # False = hold for main-agent review; dispatch manually after deps complete
    # High-risk keyword approval carried into this step's (re)dispatch. Written
    # only by an explicit approval resume; cleared with the next plan write.
    "approval_context",
    # Expert-panel fields: the step names a registered EXPERT whose persona /
    # skill whitelist / spawn overrides ride the dispatch (loaded from the
    # expert registry at dispatch time by taskflow_dispatch).
    "expert",  # registered expert name (expert_registry.load)
    "persona_prompt",  # resolved expert persona injected into the child prompt
    "skills_whitelist",  # resolved expert skills merged into the step skills
    "expert_id",  # resolved expert name → private skill tree + tool stamp
    "iteration_budget",  # per-expert iteration cap override
    "max_output_tokens",  # per-expert output cap override
    "context_window",  # per-expert context window override
    "goal_max_turns",  # per-step child goal-turn override (1 = single-step expert)
    # Optional scored self-evaluation (WorkMode stage 3). Opt-in; absent means
    # the default three-value PASS/RETRY/BLOCK judge.
    "self_evaluate",  # bool: enable 1-10 scoring instead of a binary verdict
    "self_eval_min_score",  # int: score >= this passes (default 7)
    "self_eval_max_retries",  # int: score-retry cap before forced pass (default 5)
    # Linear-chain session reuse metadata (computed from the DAG).
    "chain_id",
    "chain_position",
)


def new_step(
    step_id: str,
    task: str,
    depends_on: list[str] | None = None,
    status: StepStatus | str = StepStatus.READY,
    **optional: Any,
) -> dict:
    """Build a step dict for the flow's ``steps`` list.

    All DAG fields live inside ``state_json`` (no DB migration): a stable
    ``step_id``, the task text, the dependency ids, the current status, and the
    retry counter (0 = no re-dispatch yet; see ``_retry``).

    ``optional`` accepts any of :data:`_OPTIONAL_STEP_FIELDS` (expectations,
    judge criteria, sub-agent metadata, input bindings). A field is written only
    when its value is not ``None`` — an empty/absent expectation must stay
    absent so the resume path can tell "no gate configured" from "gate failed".
    Unknown keys raise, so a typo can never silently drop an expectation.
    """
    step: dict[str, Any] = {
        "step_id": step_id,
        "task": task,
        "depends_on": list(depends_on or []),
        "status": str(status),
        "retry_count": 0,
    }
    for key, value in optional.items():
        if key not in _OPTIONAL_STEP_FIELDS:
            raise ValueError(f"new_step: unknown step field {key!r}")
        if value is not None:
            step[key] = value
    return step


def step_status(step: dict) -> str:
    """Return a step's status, deriving it for pre-DAG legacy steps.

    A legacy step has no ``status`` field; it was dispatched iff it already
    carries a ``child_session_key``, otherwise it is still ready.
    """
    status = step.get("status")
    if status:
        return str(status)
    if step.get("child_session_key"):
        return str(StepStatus.DISPATCHED)
    return str(StepStatus.READY)


def is_auto_dispatch_step(step: dict) -> bool:
    """Whether automatic waves may start this step (``auto`` defaults True)."""
    return bool(step.get("auto", True))


def manual_dispatch_ready_steps(steps: list[dict]) -> list[str]:
    """Ids of READY steps held for manual dispatch (``auto: false``)."""
    return [
        str(step.get("step_id"))
        for step in steps
        if isinstance(step, dict)
        and step_status(step) == StepStatus.READY
        and not is_auto_dispatch_step(step)
    ]


def manual_dispatch_checkpoint_hint(steps: list[dict]) -> str:
    """Actionable hint for READY ``auto: false`` steps; empty when none."""
    ids = manual_dispatch_ready_steps(steps)
    if not ids:
        return ""
    return (
        f"Manual dispatch checkpoint: step(s) {ids} are READY but require manual dispatch. "
        "Review upstream results, then call taskflow(action='dispatch', step_ids=[...])."
    )


def deps_satisfied(step: dict, steps: list[dict]) -> bool:
    """True iff every ``depends_on`` id exists in ``steps`` and is ``done``.

    Missing/empty ``depends_on`` is trivially satisfied. An unknown dep id is
    never satisfied. A self-dependency is never satisfied, which also makes a
    self-referential step safe to leave blocked without an unlock loop.
    """
    depends_on = step.get("depends_on")
    if not depends_on:
        return True
    step_id = step.get("step_id")
    by_id = {s.get("step_id"): s for s in steps}
    for dep_id in depends_on:
        if dep_id == step_id:
            return False
        dep = by_id.get(dep_id)
        if dep is None:
            return False
        if step_status(dep) != StepStatus.DONE:
            return False
    return True


def _record_join_handoff(
    step: dict,
    depends_on: list,
    *,
    flow_id: str,
    session_id: str,
    auto_join: bool,
    handoff_applied: bool,
    upstream_chars: int = 0,
    upstream_tokens: int = 0,
    deps_with_results: int = 0,
    deps_missing_results: int = 0,
    task_chars: int = 0,
    task_tokens: int = 0,
) -> None:
    """Emit one Phase-1 join-handoff observation (fail-open)."""
    if not session_id:
        return
    try:
        from agent.trajectory_events import record_trajectory_event

        record_trajectory_event(
            str(session_id),
            "join_handoff",
            {
                "flow_id": str(flow_id or ""),
                "step_id": str(step.get("step_id") or ""),
                "deps_count": len(depends_on),
                "auto_join": bool(auto_join),
                "handoff_applied": bool(handoff_applied),
                "upstream_chars": int(upstream_chars),
                "upstream_tokens": int(upstream_tokens),
                "deps_with_results": int(deps_with_results),
                "deps_missing_results": int(deps_missing_results),
                "task_chars": int(task_chars),
                "task_tokens": int(task_tokens),
            },
        )
    except Exception:  # noqa: BLE001 - observability only
        logger.debug("join handoff diagnostics event failed", exc_info=True)


def build_task_with_dep_results(
    step: dict,
    steps: list[dict],
    results: list[dict],
    *,
    flow_id: str = "",
    session_id: str = "",
) -> str:
    """Base task text for a dispatch: bound skills, then the task, then deps.

    The base text is the step's own task with its BOUND SKILLS prepended
    (``skills: [...]`` → each SKILL.md ahead of the task, see ``_skill_prepend``)
    — done HERE rather than at the call sites so every dispatch path (dispatch /
    run_task / resume / auto-dispatch / retry) picks it up and none can forget.

    When ``aggregate_deps`` is set AND the step has dependencies, each
    dependency's result is appended under ``## Upstream Results``: looked up by
    the dependency step's ``child_session_key`` against the flow's recorded
    result entries (shape: ``{child_session_key, result, result_hash}``), with a
    ``no result recorded`` placeholder for a dependency whose step is unknown or
    has no recorded result. Join steps (2+ dependencies) get the same bounded
    handoff automatically when ``join_handoff_enabled`` is on and they do not
    explicitly opt out with ``"aggregate_deps": false``. Without aggregation (or
    without dependencies) only the skills + task text comes back, byte-identical
    to the legacy dispatch for a step that binds no skills.
    """
    from agent.tools.taskflow.tools._skill_prepend import prepend_skills

    task = prepend_skills(
        str(step.get("task") or ""), step.get("skills"), expert_id=step.get("expert_id")
    )
    depends_on = step.get("depends_on")
    if not depends_on:
        return task
    explicit = step.get("aggregate_deps")
    is_join = isinstance(depends_on, list) and len(depends_on) >= 2
    auto_join = (
        explicit is None and is_join and bool(TASKFLOW_INFRA.get("join_handoff_enabled", False))
    )
    if not (explicit or auto_join):
        if is_join:
            from pub.func.estimate_tokens import estimate_text_tokens

            _record_join_handoff(
                step,
                list(depends_on),
                flow_id=flow_id,
                session_id=session_id,
                auto_join=auto_join,
                handoff_applied=False,
                task_chars=len(task),
                task_tokens=estimate_text_tokens(task),
            )
        return task
    by_id = {s.get("step_id"): s for s in steps if isinstance(s, dict)}
    results_by_key = {
        str(record.get("child_session_key") or ""): record
        for record in results
        if isinstance(record, dict)
    }
    sections: list[tuple[str, str]] = []
    deps_with_results = 0
    for dep_id in depends_on:
        dep = by_id.get(dep_id)
        child_key = str((dep or {}).get("child_session_key") or "")
        record = results_by_key.get(child_key) if child_key else None
        if record is not None:
            deps_with_results += 1
        result_text = (
            str(record.get("result") or "") if record is not None else "no result recorded"
        )
        sections.append((str(dep_id), result_text))
    upstream_block = "## Upstream Results\n" + "\n\n".join(_aggregate_sections(sections))
    if is_join:
        from pub.func.estimate_tokens import estimate_text_tokens

        _record_join_handoff(
            step,
            list(depends_on),
            flow_id=flow_id,
            session_id=session_id,
            auto_join=auto_join,
            handoff_applied=True,
            upstream_chars=len(upstream_block),
            upstream_tokens=estimate_text_tokens(upstream_block),
            deps_with_results=deps_with_results,
            deps_missing_results=len(depends_on) - deps_with_results,
            task_chars=len(task),
            task_tokens=estimate_text_tokens(task),
        )
    return f"{task}\n\n{upstream_block}"


#: A dependency whose allocation cannot show at least this many characters is
#: replaced by the one-line omission note: a head/tail clip of a few dozen chars
#: would be noise dressed up as content.
_AGGREGATE_MIN_BODY_CHARS = 200


def _aggregate_sections(sections: list[tuple[str, str]]) -> list[str]:
    """Render one section per dependency under the aggregate prompt budget.

    A stored step result can reach ``helpers_frozen_result_cap_bytes`` (24 kB),
    so ``aggregate_deps`` used to inject an unbounded upstream block (5 deps ≈
    120 k chars) into the synthesis prompt. Deterministic water-filling bounds
    it: every dependency first gets ``min(per_dep_cap, total_cap // N)``; results
    shorter than that keep their bytes, and the leftover is handed to the
    still-clipped ones in ``depends_on`` order, never past the per-dep cap.

    A section whose text fits its allocation is emitted byte-identically to the
    legacy format. Over-budget text is head+tail clipped (the conclusion at the
    END is what a synthesis step needs) with a marker that says how much was
    dropped and where the full result still lives — the injected receiver is a
    SUBAGENT, which cannot read the flow's results itself, so the marker never
    pretends it can.
    """
    per_dep = int(TASKFLOW_INFRA["aggregate_result_per_dep_max_chars"])
    total = int(TASKFLOW_INFRA["aggregate_result_total_max_chars"])
    if not sections:
        return []
    if per_dep <= 0 or total <= 0:
        return [f"### {dep_id}\n{text}" for dep_id, text in sections]

    n = len(sections)
    sizes = [len(text) for _, text in sections]
    if all(size <= per_dep for size in sizes) and sum(sizes) <= total:
        # Nothing to clip: the legacy block, byte for byte. (This must be a
        # FIT test, not a capacity test — 100 short results fit even though the
        # equal share `total // n` would be tiny.)
        return [f"### {dep_id}\n{text}" for dep_id, text in sections]
    caps = [min(size, per_dep) for size in sizes]
    if total // n < _AGGREGATE_MIN_BODY_CHARS:
        # Pathological fan-in: even a one-line note per dependency does not fit.
        omitted = sum(sizes)
        return [
            f"### upstream results ({n} steps)\n"
            f"[... {omitted} chars from {n} upstream results omitted; "
            "the full results stay in the flow's results ...]"
        ]

    alloc = [0] * n
    budget = total
    share = budget // n
    for index in range(n):
        take = min(caps[index], share)
        alloc[index] = take
        budget -= take
    active = [i for i in range(n) if alloc[i] < caps[i]]
    while budget > 0 and active:
        step = max(1, budget // len(active))
        progressed = False
        for index in active:
            take = min(caps[index] - alloc[index], step, budget)
            if take > 0:
                alloc[index] += take
                budget -= take
                progressed = True
        active = [i for i in range(n) if alloc[i] < caps[i]]
        if not progressed:
            break

    rendered: list[str] = []
    for (dep_id, text), limit in zip(sections, alloc, strict=True):
        if limit >= len(text):
            rendered.append(f"### {dep_id}\n{text}")
            continue
        note = (
            f"[... {len(text) - limit} chars omitted; the full result stays in "
            "the flow's results ...]"
        )
        if limit < _AGGREGATE_MIN_BODY_CHARS:
            rendered.append(f"### {dep_id}\n{note}")
            continue
        rendered.append(
            f"### {dep_id}\n" + clip_text_head_tail(text, limit, marker=f"\n\n{note}\n\n")
        )
    return rendered


def compute_wait_all_timeout(steps: list[dict], *, max_depth: int | None = None) -> float:
    """Compute wait_all's timeout from the DAG critical path.

    The critical path is the weighted longest path from any source to any sink:
    ``max(earliest_finish[dep]) + step_timeout + overhead`` per node, so serial
    steps add up while parallel branches take the longest branch. A step with
    no explicit ``step_timeout_seconds`` uses the subtree budget for the
    requested depth: ``run_timeout_seconds * 3 ** (max_depth - 1)``. With no
    ``max_depth`` override this is the configured ``max_spawn_depth`` (the
    default/maximum timeout, 5400s with defaults); ``max_depth=1`` computes the
    smaller depth-only critical path (1800s per unspecified step) used as the
    lower bound for explicit overrides. Empty/malformed input falls back to the
    corresponding per-step budget.
    """
    from agent.tools.subagent.config import get_config
    from agent.tools.subagent.spawn.plan import _DEPTH_BUDGET_MULTIPLIER

    cfg = get_config()
    depth = max(int(cfg.max_spawn_depth) if max_depth is None else int(max_depth), 1)
    depth_1_timeout = float(cfg.run_timeout_seconds) * (
        _DEPTH_BUDGET_MULTIPLIER ** max(depth - 1, 0)
    )
    overhead = 30.0  # dispatch + delivery + completion-judge overhead per node

    if not isinstance(steps, list) or not steps:
        return depth_1_timeout

    step_map: dict[str, dict] = {}
    order: list[str] = []
    for step in steps:
        if not isinstance(step, dict) or not step.get("step_id"):
            continue
        sid = str(step["step_id"]).strip()
        if sid and sid not in step_map:
            step_map[sid] = step
            order.append(sid)
    if not step_map:
        return depth_1_timeout

    graph: dict[str, list[str]] = {}
    for sid in order:
        deps: list[str] = []
        for raw_dep in step_map[sid].get("depends_on") or []:
            dep = str(raw_dep or "").strip()
            if dep in step_map and dep != sid and dep not in deps:
                deps.append(dep)
        graph[sid] = deps

    indegree = {sid: len(deps) for sid, deps in graph.items()}
    dependents: dict[str, list[str]] = {sid: [] for sid in order}
    for sid, deps in graph.items():
        for dep in deps:
            dependents[dep].append(sid)
    queue = [sid for sid in order if indegree[sid] == 0]
    topo: list[str] = []
    while queue:
        node = queue.pop(0)
        topo.append(node)
        for child in dependents[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)

    earliest: dict[str, float] = {}

    def node_timeout(sid: str) -> float:
        raw = step_map[sid].get("step_timeout_seconds")
        if raw is not None:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                return value
        return depth_1_timeout

    for sid in topo:
        deps = graph[sid]
        base = max((earliest.get(dep, 0.0) for dep in deps), default=0.0)
        earliest[sid] = base + node_timeout(sid) + overhead
    # Defensive: malformed cyclic input (validate_steps_list rejects it earlier).
    for sid in order:
        if sid not in earliest:
            base = max((earliest.get(dep, 0.0) for dep in graph[sid]), default=0.0)
            earliest[sid] = base + node_timeout(sid) + overhead
    return max(earliest.values(), default=depth_1_timeout)


def resolve_wait_all_timeout(steps: list[dict], timeout_seconds: float = 0.0) -> float:
    """Resolve wait_all's effective timeout.

    ``timeout_seconds <= 0`` uses the default critical path computed with the
    configured maximum spawn depth. That default is also the upper bound: a
    positive explicit timeout may shorten the wait, but is clamped between the
    depth-1-only critical path floor and the default critical path ceiling.
    """
    try:
        requested = float(timeout_seconds or 0.0)
    except (TypeError, ValueError):
        requested = 0.0
    default = compute_wait_all_timeout(steps)
    if requested <= 0:
        return default
    floor = compute_wait_all_timeout(steps, max_depth=1)
    return min(max(requested, floor), default)


def compute_chains(
    steps: list[dict], *, max_steps: int | None = None
) -> dict[str, tuple[str, str]]:
    """Compute maximal linear chains on a step DAG.

    Returns ``{step_id: (chain_id, chain_position)}`` where position is
    ``head`` / ``intermediate`` / ``tail`` (a one-step chain is ``tail``).
    Breakpoints are nodes with in-degree > 1 or out-degree > 1; a chain longer
    than ``chain_max_steps`` splits and the next node starts a new chain.
    """
    if not isinstance(steps, list) or not steps:
        return {}
    by_id: dict[str, dict] = {}
    order: list[str] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        sid = str(step.get("step_id") or "").strip()
        if not sid or sid in by_id:
            continue
        by_id[sid] = step
        order.append(sid)
    if not by_id:
        return {}
    limit = int(TASKFLOW_INFRA["chain_max_steps"] if max_steps is None else max_steps)
    limit = max(1, limit)
    deps: dict[str, list[str]] = {}
    children: dict[str, list[str]] = {sid: [] for sid in order}
    for sid in order:
        raw = by_id[sid].get("depends_on") or []
        valid: list[str] = []
        for dep in raw:
            dep_id = str(dep or "").strip()
            if dep_id in by_id and dep_id != sid and dep_id not in valid:
                valid.append(dep_id)
        deps[sid] = valid
        for dep_id in valid:
            children[dep_id].append(sid)
    # Kahn topological order with the step-list index as a stable tie-break.
    index_of = {sid: i for i, sid in enumerate(order)}
    indeg = {sid: len(deps[sid]) for sid in order}
    ready = sorted([sid for sid in order if indeg[sid] == 0], key=lambda sid: index_of[sid])
    topo: list[str] = []
    while ready:
        sid = ready.pop(0)
        topo.append(sid)
        for child in children[sid]:
            indeg[child] -= 1
            if indeg[child] == 0:
                ready.append(child)
                ready.sort(key=lambda sid: index_of[sid])
    for sid in order:  # defensive: a cycle (should be rejected earlier) still maps
        if sid not in topo:
            topo.append(sid)

    chain_of: dict[str, str] = {}
    members: dict[str, list[str]] = {}
    for sid in topo:
        parent_list = deps[sid]
        parent_chain: str | None = None
        if len(parent_list) == 1:
            parent = parent_list[0]
            if len(children[parent]) == 1:
                candidate = chain_of.get(parent)
                if candidate is not None and len(members.get(candidate, [])) < limit:
                    parent_chain = candidate
        if parent_chain is None:
            chain_id = f"chain:{sid}"
            parent_chain = chain_id
            members[chain_id] = []
        chain_of[sid] = parent_chain
        members[parent_chain].append(sid)

    result: dict[str, tuple[str, str]] = {}
    for chain_id, ids in members.items():
        if len(ids) == 1:
            result[ids[0]] = (chain_id, "tail")
            continue
        for pos, sid in enumerate(ids):
            position = "head" if pos == 0 else ("tail" if pos == len(ids) - 1 else "intermediate")
            result[sid] = (chain_id, position)
    return result


def refresh_step_chains(steps: list[dict], *, preserve_active: bool = True) -> None:
    """Write ``chain_id`` / ``chain_position`` onto steps (always on).

    Existing DISPATCHED/DONE steps keep their assignment (a live/completed
    child must never be re-homed); every other step takes the fresh DAG result.
    Only newly planned/updated flows receive chain metadata.
    """
    computed = compute_chains(steps)
    for step in steps:
        if not isinstance(step, dict):
            continue
        sid = str(step.get("step_id") or "")
        if (
            preserve_active
            and step.get("chain_id")
            and step_status(step)
            in (
                StepStatus.DISPATCHED.value,
                StepStatus.DONE.value,
            )
        ):
            continue
        mapped = computed.get(sid)
        if mapped is None:
            continue
        step["chain_id"], step["chain_position"] = mapped


def mark_step_done(
    steps: list[dict], child_session_key: str, *, step_id: str | None = None
) -> str | None:
    """Mark the step matching ``child_session_key`` (or ``step_id``) done.

    Returns ``None`` when no step matches. Idempotent: a repeated call for the
    same key returns the same id and leaves the step done. ``step_id`` is the
    precise selector for chain sessions whose steps share a child key.
    """
    if not child_session_key and not step_id:
        return None
    if step_id:
        for step in steps:
            if str(step.get("step_id") or "") == str(step_id):
                step["status"] = str(StepStatus.DONE)
                return step.get("step_id")
    if not child_session_key:
        return None
    for step in steps:
        if step.get("child_session_key") == child_session_key:
            step["status"] = str(StepStatus.DONE)
            return step.get("step_id")
    return None


def detached_child_keys(steps: list[dict]) -> list[str]:
    """Child keys still attached to unresolved steps, in step order.

    Used when a flow is forced terminal: those children may still be running,
    so the flow RECORDS them as detached instead of killing them.
    """
    keys: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step_status(step) in (
            StepStatus.DONE.value,
            StepStatus.FAILED.value,
            StepStatus.SKIPPED.value,
            StepStatus.CANCELLED.value,
        ):
            continue
        key = str(step.get("child_session_key") or "").strip()
        if key and key not in keys:
            keys.append(key)
    return keys


def unlock_dependents(steps: list[dict]) -> list[str]:
    """Move blocked steps with satisfied deps to ready; return their ids.

    A blocked step with no ``depends_on`` is not waiting on the DAG (for
    example it was blocked by the step judge), so it is never auto-unlocked.
    A single pass, so a self-dependency or a dependency cycle can never loop.

    Dependency results are failure-aware:

    * a dependency that ended ``failed`` (or is still ``blocked``/in-flight)
      never unlocks its dependents — they stay ``blocked`` for a human decision;
    * a dependency that was ``skipped`` or ``cancelled`` cascades ``skipped``
      into its dependents, because waiting on a branch that will never produce a
      result would otherwise park the flow forever.

    A skipped dependent is not followed transitively here: the next call (after
    the caller persists and re-runs the pass) cascades one level further, so a
    long dead branch settles in a bounded number of passes rather than one
    unbounded loop.
    """
    newly_ready: list[str] = []
    for step in steps:
        if step_status(step) != StepStatus.BLOCKED:
            continue
        if not step.get("depends_on"):
            continue
        dep_statuses = _dep_statuses(step, steps)
        if dep_statuses is None:
            continue
        if any(status in _CASCADING_DEP_STATUSES for status in dep_statuses):
            step["status"] = str(StepStatus.SKIPPED)
            step["skip_reason"] = "dependency skipped or cancelled"
            continue
        if all(status == str(StepStatus.DONE) for status in dep_statuses):
            step["status"] = str(StepStatus.READY)
            step_id = step.get("step_id")
            if step_id is not None:
                newly_ready.append(step_id)
    return newly_ready


def apply_chain_updates(
    fresh_state: dict,
    chain_updates: dict[str, str] | None,
    retired_keys: list[str] | None = None,
) -> None:
    """Merge dispatched chain session keys into a freshly-read flow state."""
    updates = {str(k): str(v) for k, v in (chain_updates or {}).items() if k and v}
    retired = [str(k) for k in (retired_keys or []) if str(k or "").strip()]
    if not updates and not retired:
        return
    mapping = fresh_state.get("chain_session_keys")
    mapping = dict(mapping) if isinstance(mapping, dict) else {}
    mapping.update(updates)
    fresh_state["chain_session_keys"] = mapping
    if retired:
        existing = fresh_state.get("chain_retired_session_keys")
        existing = [str(k) for k in existing] if isinstance(existing, list) else []
        for key in retired:
            if key not in existing:
                existing.append(key)
        fresh_state["chain_retired_session_keys"] = existing


#: Step statuses that end a step's life. Mirrors ``step_state._TERMINAL`` but
#: lives here to avoid a tools→step_state→tools import cycle.
_STEP_TERMINAL = frozenset(
    {
        StepStatus.DONE.value,
        StepStatus.FAILED.value,
        StepStatus.SKIPPED.value,
        StepStatus.CANCELLED.value,
    }
)

#: ``state["pause_reason"]`` values set by the structural-deadlock guard. The
#: stall reminder renders these; no new TaskFlowStatus value is involved.
PAUSE_STRUCTURAL_DEADLOCK = "structural_deadlock"


def clear_pause(state: dict) -> None:
    """Clear a structural-deadlock pause after an explicit agent decision.

    Only state-changing tools (replan / dispatch / update_steps) call this: a
    read or a resume must never silently unpause a flow the agent still owes a
    decision on.
    """
    state.pop("pause_reason", None)
    state.pop("paused_at", None)


def is_structurally_deadlocked(steps: list[dict]) -> bool:
    """True when a flow has non-terminal steps but none can advance.

    Deadlock means every non-terminal step is ``blocked`` or ``failed``: there
    is no ``ready`` step left to dispatch and no ``dispatched`` step in flight.
    ``unlock_dependents`` deliberately leaves a failed dependency's children
    blocked for a human decision, so a branch of failures settles into exactly
    this shape. The watchdog's time signals and the 12h liveness sweep both
    miss it while ``updated_at`` is fresh; detecting it structurally lets us
    pause the flow and surface the decision to the agent immediately.
    """
    non_terminal = [s for s in steps if step_status(s) not in _STEP_TERMINAL]
    if not non_terminal:
        return False  # all terminal: that is a finish, not a deadlock
    has_ready = any(step_status(s) == StepStatus.READY.value for s in non_terminal)
    has_dispatched = any(step_status(s) == StepStatus.DISPATCHED.value for s in non_terminal)
    return not has_ready and not has_dispatched


def _dep_statuses(step: dict, steps: list[dict]) -> list[str] | None:
    """Statuses of ``step``'s dependencies, or ``None`` when one is unusable.

    ``None`` means "cannot judge": an unknown dep id or a self-dependency, which
    must leave the step blocked rather than count as satisfied or skipped.
    """
    step_id = step.get("step_id")
    by_id = {s.get("step_id"): s for s in steps}
    statuses: list[str] = []
    for dep_id in step.get("depends_on") or []:
        if dep_id == step_id:
            return None
        dep = by_id.get(dep_id)
        if dep is None:
            return None
        statuses.append(step_status(dep))
    return statuses


#: A dependency in one of these states kills the branch: its dependents are
#: skipped instead of being unlocked or left blocked forever.
_CASCADING_DEP_STATUSES = frozenset(
    {
        StepStatus.SKIPPED.value,
        StepStatus.CANCELLED.value,
    }
)


def extract_nested(data: Any, path: str) -> Any:
    """Read a dotted path out of a nested dict/list value.

    ``"files.0.name"`` walks ``data["files"][0]["name"]``. A missing key, an
    out-of-range or non-numeric list index, or a path that runs into a scalar
    yields ``None`` (never raises): a binding that cannot be resolved must
    degrade to "no value", not break the dispatch.

    :param data: Parsed structured result (usually a step's
        ``structured_result``).
    :param path: Dotted path into ``data`` ('' returns ``data`` itself).
    :returns: The value at ``path``, or ``None``.
    """
    if not path:
        return data
    current = data
    for part in str(path).split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            current = current[index] if 0 <= index < len(current) else None
        else:
            return None
    return current


def build_task_with_bindings(
    task_text: str, step: dict, steps: list[dict], results: list[dict]
) -> str:
    """Append the step's ``input_bindings`` values to its dispatched task text.

    ``input_bindings`` maps a parameter name to a dotted path into an upstream
    step's structured result: ``{"target_files": "step-A.structured_result.files"}``
    reads ``files`` out of step-A's recorded ``structured_result``. The resolved
    values are appended as an ``## Input parameters`` JSON block, so the child
    receives the upstream data as data (not as prose it has to re-parse).

    Degradation is deliberate and silent: an unresolvable binding (no such step,
    no structured result, missing path) contributes a ``null`` value instead of
    failing the dispatch — a step must still run when an upstream field it hoped
    for is absent, and the null is visible in the child's task text.

    :param task_text: The task text built so far (dep-result aggregation applied).
    :param step: The step carrying ``input_bindings``.
    :param steps: The flow's steps (binding sources are looked up here).
    :param results: The flow's recorded result entries.
    :returns: ``task_text`` unchanged when no bindings, else text + param block.
    """
    bindings = step.get("input_bindings")
    if not isinstance(bindings, dict) or not bindings:
        return task_text
    by_id = {s.get("step_id"): s for s in steps}
    by_child = {str(r.get("child_session_key") or ""): r for r in results if isinstance(r, dict)}
    resolved: dict[str, Any] = {}
    for param_name, binding in bindings.items():
        value: Any = None
        if isinstance(binding, str) and binding:
            parts = binding.split(".", 2)
            if len(parts) == 3 and parts[1] == "structured_result":
                source_step = by_id.get(parts[0])
                if source_step is not None:
                    record = by_child.get(str(source_step.get("child_session_key") or ""))
                    if record is not None:
                        value = extract_nested(record.get("structured_result"), parts[2])
        resolved[str(param_name)] = value
    block = json.dumps(resolved, ensure_ascii=False, default=str, indent=2)
    return f"{task_text}\n\n## Input parameters\n{block}"


def record_unpersisted_children_error(flow_id: str, child_keys: list[str], attempts: int) -> str:
    """Error text naming spawned children that could not be persisted.

    A spawned child is already running: the caller must recover it by key and
    must NOT re-dispatch it. This text is the only trace of an unrecorded child,
    so it always names every key.
    """
    keys = ", ".join(key for key in child_keys if key)
    return (
        f"Error: TaskFlow '{flow_id}': spawned child session(s) could not be recorded "
        f"after {attempts} optimistic-lock attempt(s): child_session_key(s)=[{keys}]. "
        "The child session(s) are already running - do NOT dispatch them again; "
        "recover using the key(s) above."
    )


def apply_dispatched_steps(fresh_steps: list[dict], records: list[dict]) -> list[dict]:
    """Re-apply recorded dispatched-step payloads onto a freshly-read step list.

    Matching is by ``step_id``. A record whose step is absent from the fresh
    state is appended, so a spawned child is never lost to a concurrent writer
    that rewrote the step list. A successful dispatch also clears the step's
    failed-spawn marker.
    """
    merged = list(fresh_steps)
    by_id = {s.get("step_id"): s for s in merged if s.get("step_id") is not None}
    for record in records:
        step_id = record.get("step_id")
        target = by_id.get(step_id) if step_id is not None else None
        if target is None:
            restored = dict(record)
            restored.pop(SPAWN_ERROR_KEY, None)
            restored.pop(SPAWN_FAILED_AT_KEY, None)
            merged.append(restored)
            continue
        target["status"] = record["status"]
        target["child_session_key"] = record["child_session_key"]
        target["dispatched_at"] = record["dispatched_at"]
        target.pop("judge_feedback", None)
        target.pop(SPAWN_ERROR_KEY, None)
        target.pop(SPAWN_FAILED_AT_KEY, None)
    return merged


#: Step fields recording why the last dispatch attempt could not spawn a child.
#: Only a step whose spawn never produced a child carries them; a successful
#: dispatch clears both. The board reads ``last_spawn_error`` to tell
#: "waiting for the automatic wave" (no marker) from "needs a manual retry".
SPAWN_ERROR_KEY = "last_spawn_error"
SPAWN_FAILED_AT_KEY = "last_spawn_failed_at"


def spawn_failure_record(step_id: str, error: str, at: float) -> dict:
    """Build one failed-spawn marker for persistence on the step."""
    message = " ".join(str(error).split())
    return {
        "step_id": step_id,
        SPAWN_ERROR_KEY: message[:400] or "spawn failed",
        SPAWN_FAILED_AT_KEY: at,
    }


def apply_spawn_failures(fresh_steps: list[dict], failures: list[dict]) -> list[dict]:
    """Stamp failed-spawn markers onto their steps (matched by ``step_id``).

    A marker whose step a concurrent writer removed is dropped: there is no
    longer anything to retry.
    """
    by_id = {s.get("step_id"): s for s in fresh_steps if s.get("step_id") is not None}
    for failure in failures:
        target = by_id.get(failure.get("step_id"))
        if target is None:
            continue
        target[SPAWN_ERROR_KEY] = failure[SPAWN_ERROR_KEY]
        target[SPAWN_FAILED_AT_KEY] = failure[SPAWN_FAILED_AT_KEY]
    return fresh_steps


async def update_flow_with_conflict_retry(
    flow_id: str,
    expected_revision: int,
    origin_flow: dict,
    build_state: Callable[[dict, int], dict],
    *,
    child_keys: list[str],
    session_id: str,
    flow_child_session_key: str | None | _Unset = UNSET,
    max_attempts: int = PERSIST_MAX_ATTEMPTS,
    update_kwargs: dict[str, Any] | None = None,
) -> tuple[dict | None, str | None]:
    """Persist a mutation, re-reading and rebuilding state on optimistic-lock conflict.

    A child session that has ALREADY spawned must never be silently dropped: the
    caller invokes this only after a successful spawn, and when the write loses
    the race ``build_state(fresh_flow, attempt)`` is invoked again against the
    freshly-read flow and retried up to ``max_attempts``. A vanished or terminal
    flow is terminal for the retry (the child keys are still named).
    ``session_id`` scopes both the write and the re-read, so a flow owned by
    another session counts as vanished.

    ``update_kwargs`` forwards extra ``store_sqlite.update_flow`` keyword
    arguments (wait/status/token aggregation) unchanged on every attempt.

    Returns ``(updated_flow, error_text)`` with exactly one non-None: on success
    the updated flow; on exhaustion an error naming every ``child_keys`` entry.
    """
    revision = int(expected_revision)
    extra_kwargs = dict(update_kwargs or {})
    current_flow = origin_flow
    for attempt in range(1, max_attempts + 1):
        state = build_state(current_flow, attempt)
        try:
            updated = await store_sqlite.update_flow(
                flow_id,
                revision,
                session_id=session_id,
                state=state,
                child_session_key=flow_child_session_key,
                **extra_kwargs,
            )
            # Reporting hook: a persisted mutation is what the progress panel
            # shows, so the push travels with the write (best-effort, never raises).
            await push_taskflow_progress(session_id)
            return updated, None
        except FlowConflictError:
            if attempt == max_attempts:
                break
            fresh = await store_sqlite.get_flow(flow_id, session_id)
            if fresh is None or is_terminal(fresh["status"]):
                return None, record_unpersisted_children_error(flow_id, child_keys, attempt)
            current_flow = fresh
            revision = int(fresh["expected_revision"])
        except FlowNotFoundError:
            return None, record_unpersisted_children_error(flow_id, child_keys, attempt)
    return None, record_unpersisted_children_error(flow_id, child_keys, max_attempts)


def steps_summary(steps: list[dict]) -> dict[str, int]:
    """Count steps per status, always including all four statuses (zero-filled)."""
    counts = {status.value: 0 for status in StepStatus}
    for step in steps:
        status = step_status(step)
        counts[status] = counts.get(status, 0) + 1
    return counts


#: Fan-in guard: aggregate_deps splices every prerequisite result into the
#: step's task text, so an unbounded depends_on list can blow up the context.
MAX_STEP_INDEGREE = 10
#: Serial-chain guard: depth is the number of steps in the longest prerequisite
#: path. A wide DAG with 100 steps is fine; a 21-step serial chain is not.
MAX_DEPENDENCY_CHAIN_DEPTH = 20

#: Stable tags so the tool layer can turn a structural rejection into a
#: ToolException whose message tells the agent *which* DAG guard fired.
INDEGREE_TOO_WIDE = "INDEGREE_TOO_WIDE"
DEPTH_TOO_DEEP = "DEPTH_TOO_DEEP"


def validate_steps_list(steps: list) -> str | None:
    """Validate the structural contract of a full steps-list replacement.

    Returns an ``Error:``-prefixed string when the list is malformed, else
    ``None``. The contract (shared by ``taskflow_update_steps`` and its tests):
    ``step_id`` is non-empty and unique across the list; ``task`` is non-empty;
    ``status`` is one of the four ``StepStatus`` values; ``depends_on`` is a
    list of non-empty ids that all exist **in this same list** and never name
    the step itself. Each step has at most :data:`MAX_STEP_INDEGREE`
    prerequisites, and the longest dependency chain has at most
    :data:`MAX_DEPENDENCY_CHAIN_DEPTH` steps. Cross-step safety rules
    (dispatched/done immutability, child-key retention) are enforced by
    ``taskflow_update_steps``, which owns the previous step list and therefore
    cannot live here.
    """
    if not isinstance(steps, list):
        return "Error: steps must be a list of step objects"
    seen: set[str] = set()
    valid_statuses = {member.value for member in StepStatus}
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            return f"Error: steps[{index}] must be an object"
        step_id = step.get("step_id")
        if not isinstance(step_id, str) or not step_id.strip():
            return f"Error: steps[{index}].step_id is required"
        step_id = step_id.strip()
        if step_id in seen:
            return f"Error: duplicate step_id '{step_id}'"
        seen.add(step_id)
        task = step.get("task")
        if not isinstance(task, str) or not task.strip():
            return f"Error: step '{step_id}' task is required"
        status = step.get("status")
        if status not in valid_statuses:
            valid_text = ", ".join(member.value for member in StepStatus)
            return (
                f"Error: step '{step_id}' has invalid status {status!r} "
                f"(expected one of: {valid_text})"
            )
        depends_on = step.get("depends_on")
        if not isinstance(depends_on, list):
            return f"Error: step '{step_id}' depends_on must be a list"
        for dep in depends_on:
            if not isinstance(dep, str) or not dep.strip():
                return f"Error: step '{step_id}' has an invalid depends_on entry"
            if dep.strip() == step_id:
                return f"Error: step '{step_id}' cannot depend on itself"
        if "file_deps" in step:
            file_deps = step["file_deps"]
            if not isinstance(file_deps, list):
                return f"Error: step '{step_id}' file_deps must be a list"
            for dep in file_deps:
                if not isinstance(dep, str) or not dep.strip():
                    return f"Error: step '{step_id}' has an invalid file_deps entry"
        if "allowed_paths" in step:
            allowed_paths = step["allowed_paths"]
            if not isinstance(allowed_paths, list):
                return f"Error: step '{step_id}' allowed_paths must be a list"
            for path in allowed_paths:
                if not isinstance(path, str) or not path.strip():
                    return f"Error: step '{step_id}' has an invalid allowed_paths entry"
        if "expected_evidence_chain" in step:
            chain = step["expected_evidence_chain"]
            if not isinstance(chain, list):
                return f"Error: step '{step_id}' expected_evidence_chain must be a list"
            chain_ids: set[str] = set()
            allowed_types = {"data_source", "file_modification", "verification"}
            for node_index, node in enumerate(chain):
                if not isinstance(node, dict):
                    return (
                        f"Error: step '{step_id}' expected_evidence_chain[{node_index}] "
                        "must be an object"
                    )
                node_id = str(node.get("id") or "").strip()
                node_type = str(node.get("type") or "").strip()
                target = str(node.get("target") or "").strip()
                if not node_id:
                    return (
                        f"Error: step '{step_id}' expected_evidence_chain[{node_index}].id "
                        "is required"
                    )
                if node_id in chain_ids:
                    return f"Error: step '{step_id}' has duplicate evidence-chain id '{node_id}'"
                chain_ids.add(node_id)
                if node_type not in allowed_types:
                    return (
                        f"Error: step '{step_id}' evidence-chain node '{node_id}' has invalid "
                        f"type {node_type!r}"
                    )
                if not target:
                    return (
                        f"Error: step '{step_id}' evidence-chain node '{node_id}' target "
                        "is required"
                    )
            for node in chain:
                depends_on = node.get("depends_on")
                if depends_on is None:
                    continue
                dep_id = str(depends_on).strip()
                if dep_id not in chain_ids:
                    return (
                        f"Error: step '{step_id}' evidence-chain node '{node.get('id')}' "
                        f"depends_on unknown id '{dep_id}'"
                    )
    for step in steps:
        step_id = str(step["step_id"]).strip()
        for dep in step.get("depends_on") or []:
            dep_id = str(dep).strip()
            if dep_id not in seen:
                return f"Error: step '{step_id}' depends_on references unknown step_id '{dep_id}'"
    cycle = _find_dependency_cycle(steps)
    if cycle is not None:
        return f"Error: dependency cycle: {' -> '.join(cycle)}"

    for step in steps:
        step_id = str(step["step_id"]).strip()
        deps = step.get("depends_on") or []
        if len(deps) > MAX_STEP_INDEGREE:
            return (
                f"Error: {INDEGREE_TOO_WIDE} (in-degree too wide): step '{step_id}' has "
                f"{len(deps)} dependencies (max {MAX_STEP_INDEGREE}). Merge or "
                "reorder steps to reduce fan-in."
            )

    chain_depth = _max_chain_depth(steps)
    if chain_depth > MAX_DEPENDENCY_CHAIN_DEPTH:
        return (
            f"Error: {DEPTH_TOO_DEEP} (depth too deep): dependency chain depth "
            f"{chain_depth} exceeds max {MAX_DEPENDENCY_CHAIN_DEPTH}. Parallelize "
            "steps (widen the DAG instead of deepening it)."
        )
    return None


def _find_dependency_cycle(steps: list) -> list[str] | None:
    """Return one dependency cycle as a step-id path, or ``None`` when acyclic.

    Depth-first over the already-validated graph (ids exist, no self-edges).
    Every step is a node here, whatever its status: a cycle among DONE steps is
    still a malformed plan, and a terminal step's deps are never re-walked by
    the scheduler, so a late-detected cycle would silently pin the flow.
    """
    graph: dict[str, list[str]] = {
        str(step["step_id"]).strip(): [str(dep).strip() for dep in step.get("depends_on") or []]
        for step in steps
    }
    WHITE, GREY, BLACK = 0, 1, 2  # noqa: N806 - tiny local colour marks
    colour = dict.fromkeys(graph, WHITE)
    path: list[str] = []

    def _visit(node: str) -> list[str] | None:
        colour[node] = GREY
        path.append(node)
        for dep in graph.get(node, ()):  # node -> its prerequisites
            if colour.get(dep, WHITE) == GREY:
                return path[path.index(dep) :] + [dep]
            if colour.get(dep, WHITE) == WHITE:
                found = _visit(dep)
                if found is not None:
                    return found
        path.pop()
        colour[node] = BLACK
        return None

    for node in graph:
        if colour[node] == WHITE:
            found = _visit(node)
            if found is not None:
                return found
    return None


def _max_chain_depth(steps: list) -> int:
    """Return the longest dependency chain length in steps (not edges).

    A chain ``s1 -> s2 -> s3`` (each depending on the previous) has depth 3;
    an isolated step has depth 1. The graph is acyclic by the time this runs,
    but ``visiting`` still guards against a cycle so a future caller cannot
    turn a malformed graph into infinite recursion.
    """
    graph: dict[str, list[str]] = {
        str(step["step_id"]).strip(): [str(dep).strip() for dep in step.get("depends_on") or []]
        for step in steps
    }
    memo: dict[str, int] = {}
    visiting: set[str] = set()

    def _depth(node: str) -> int:
        if node in memo:
            return memo[node]
        if node in visiting:
            # Defensive only: validate_steps_list rejects cycles before this.
            return 0
        visiting.add(node)
        result = 1 + max((_depth(dep) for dep in graph.get(node, ())), default=0)
        visiting.discard(node)
        memo[node] = result
        return result

    return max((_depth(node) for node in graph), default=0)


async def cleanup_flow_chain_sessions(state: dict) -> int:
    """Prune/delete every chain session recorded in a terminal flow state.

    Best-effort (fail-open); returns the number of sessions cleaned. With the
    chain flag off (no mapping) this is a no-op.
    """
    keys: list[str] = []
    mapping = state.get("chain_session_keys")
    if isinstance(mapping, dict):
        keys.extend(str(v or "").strip() for v in mapping.values())
    retired = state.get("chain_retired_session_keys")
    if isinstance(retired, list):
        keys.extend(str(v or "").strip() for v in retired)
    unique = list(dict.fromkeys(k for k in keys if k))
    if not unique:
        return 0
    from agent.checkpointer.async_sqlite_checkpointer import prune_session_checkpoints
    from agent.tools.subagent.session.cleanup import delete_subagent_session_for_cleanup

    cleaned = 0
    for key in unique:
        try:
            # Never delete a checkpoint a live run may still write to.
            from agent.tools.subagent.registry.helpers import is_live_unended_run
            from agent.tools.subagent.registry.memory import (
                find_runs_by_child_session_key,
            )

            if any(is_live_unended_run(run) for run in find_runs_by_child_session_key(key)):
                continue
            await prune_session_checkpoints(key)
            await delete_subagent_session_for_cleanup(key)
            try:
                from agent.tools.taskflow.tools._fork_snapshot import clear_fork_snapshot

                clear_fork_snapshot(key)
            except Exception:  # noqa: BLE001 - cache cleanup is best-effort
                logger.debug("fork snapshot cleanup skipped for {}", key)
            try:
                from agent.tools.plan_notes.path import remove_plan_notes_dir

                remove_plan_notes_dir(key)
            except Exception:  # noqa: BLE001 - notes cleanup is best-effort
                logger.debug("plan notes cleanup skipped for {}", key, exc_info=True)
            cleaned += 1
        except Exception:
            logger.debug("chain session cleanup skipped for {}", key, exc_info=True)
    return cleaned
