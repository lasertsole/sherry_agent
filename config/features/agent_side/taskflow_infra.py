"""TaskFlow store timeouts, persist retries, wait_all polling, and the flow resource ceilings."""

from typing import TypedDict


class TaskFlowInfraConfig(TypedDict):
    """TaskFlow store timeouts, persist retries, wait_all polling, and the flow resource ceilings."""

    busy_timeout_ms: int
    init_wait_timeout_s: float
    persist_max_attempts: int
    wait_all_min_poll_interval_seconds: float
    wait_all_default_timeout_seconds: float
    wait_all_default_poll_interval_seconds: float
    waiting_timeout_hours: int
    #: A RUNNING/WAITING flow whose ``updated_at`` is older than this is failed
    #: by the liveness sweep (inactivity timeout).
    stale_action_hours: int
    #: Grace before a flow unreferenced by any active todo is collected by the
    #: unreferenced-flow sweep. The flow and its auto-created todo live in
    #: separate SQLite files, so this window covers the create/bind race.
    unreferenced_flow_grace_seconds: float
    #: Grace before a DISPATCHED step whose child run is already TERMINAL is
    #: failed by the sweeper (fast path for a crash leaving a dead child).
    dispatched_orphan_grace_s: float
    #: Finish-gate budgets. They are INDEPENDENT: a nudge does not consume the
    #: failure budget, and a protocol violation has its own streak.
    finish_nudge_max: int
    finish_failure_limit: int
    finish_protocol_violation_limit: int
    #: Per-session total flow rows (active + terminal + superseded). The prune
    #: deletes the oldest terminal/superseded rows when the cap is exceeded.
    #: 0 disables; ``prune_debounce_seconds`` throttles the prune.
    max_total_flows_per_session: int
    prune_debounce_seconds: float
    #: Ceiling on a flow's step count, enforced by ``taskflow_create`` (refuse,
    #: never truncate). ``taskflow_plan``'s planner has its own, smaller
    #: ``PLAN_MAX_STEPS`` clamp before it ever reaches the store.
    max_steps_per_flow: int
    #: Ceiling on a session's ACTIVE flows (running/waiting), enforced by
    #: ``taskflow_create`` and ``taskflow_plan``. Finished / cancelled / failed
    #: flows do not count — they no longer hold a lane of planning.
    max_flows_per_session: int
    #: Kill the children a failed flow leaves running. A failed flow can never
    #: collect their results, so a detached child only burns a SUBAGENT lane
    #: slot and keeps writing to the tree; kill it (fail-open per child). Set
    #: False to leave them running for inspection.
    auto_kill_on_detach: bool
    #: How many step children ONE dispatch call may spawn at the same time. The
    #: SUBAGENT lane is the global backpressure (over-limit children queue as
    #: PENDING); this cap keeps a single dispatch wave from flooding it. 1
    #: restores the historical one-at-a-time behaviour.
    max_parallel_dispatch: int
    #: ``taskflow_plan`` dispatches every initial ready step as soon as the flow
    #: is created. False restores the old "review the plan, then dispatch by
    #: hand" behaviour; a failed spawn is fail-open and leaves the step ready.
    auto_dispatch_initial_ready: bool
    #: ``taskflow_resume`` dispatches ALL ready steps after a result lands, not
    #: only the downstream steps that resume just unlocked. This is what picks
    #: up sibling branches that were ready but never dispatched (the loop can
    #: otherwise focus on one branch and forget the others).
    auto_dispatch_all_ready_on_resume: bool
    #: ``taskflow_status`` reminder cooldown while at least one step is ready
    #: and undispatched. Without ready work the source keeps its normal 5-turn
    #: cooldown; a ready set is a decision point, so it is reminded sooner.
    taskflow_reminder_cooldown_when_ready: int
    #: Task-level watchdog: a RUNNING/WAITING flow whose ``updated_at`` is older
    #: than this is flagged as a stale heartbeat (fast path, distinct from the
    #: slow ``stale_action_hours`` liveness sweep that FAILS a flow). The
    #: watchdog only NOTICES — it never fails a flow. 0 disables the check.
    heartbeat_timeout_s: float
    #: Deadlock thresholds (all fail-open notices, never forced failures):
    #: a step re-dispatched this many times with no terminal status is a
    #: suspected tool-failure loop; with ``judge_feedback`` present it is a
    #: judged-retry loop; a flow with no step-status change for this long is a
    #: no-progress stall. 0 disables the respective check.
    deadlock_tool_fail_count: int
    deadlock_judge_fail_count: int
    deadlock_no_progress_s: float
    #: Child subagents get a numbered PASS/FAIL acceptance checklist extracted
    #: from normative sentences in their task when this is on. Fail-open: a bad
    #: extraction just leaves the task text unchanged.
    reviewer_checklist_enabled: bool
    #: Bounds on the ``aggregate_deps`` synthesis prompt. A stored step result can
    #: reach ``SUBAGENT_INFRA["helpers_frozen_result_cap_bytes"]`` (24 kB), so a
    #: synthesis step with several dependencies used to inject an UNBOUNDED
    #: upstream block. The per-dependency cap and the whole-block budget are
    #: enforced with head+tail clipping and a visible marker; ``0`` disables the
    #: respective bound.
    aggregate_result_per_dep_max_chars: int
    aggregate_result_total_max_chars: int
    #: Linear chain session reuse (always on): consecutive serial steps share
    #: one child session (same checkpoint thread, new run per step); only newly
    #: planned flows carry chain metadata.
    chain_max_steps: int
    chain_max_tokens: int


TASKFLOW_INFRA: TaskFlowInfraConfig = {
    "busy_timeout_ms": 5000,
    "init_wait_timeout_s": 10.0,
    "persist_max_attempts": 3,
    "wait_all_min_poll_interval_seconds": 0.05,
    # DEPRECATED: wait_all defaults to 0 (DAG critical-path calculation);
    # kept only as a legacy/fallback value for callers that read the key.
    "wait_all_default_timeout_seconds": 300.0,
    "wait_all_default_poll_interval_seconds": 0.5,
    "waiting_timeout_hours": 24,
    "stale_action_hours": 12,
    "unreferenced_flow_grace_seconds": 300.0,
    "dispatched_orphan_grace_s": 300.0,
    "auto_kill_on_detach": True,
    "finish_nudge_max": 2,
    "finish_failure_limit": 2,
    "finish_protocol_violation_limit": 3,
    "max_total_flows_per_session": 200,
    "prune_debounce_seconds": 60.0,
    # Generous next to the planner's 3-8 step guidance: this refuses a
    # hand-authored avalanche, it does not shape normal flows.
    "max_steps_per_flow": 20,
    # A long job may legitimately open a handful of concurrent flows; 20 is well
    # past that, and a session that reaches it is accumulating plans instead of
    # closing them.
    "max_flows_per_session": 20,
    # A wave spawns as one asyncio.gather, bounded here. Four matches the
    # parallel-decomposition guidance (fan-out plans of 3-4 sibling branches
    # spawn in ONE round; the lane cap is 8): a wave of N steps costs
    # ceil(N / this) spawn rounds instead of N, and a slow spawn no longer
    # serializes the wave.
    "max_parallel_dispatch": 4,
    # The plan's ready set starts immediately: a sibling branch that is ready
    # but never explicitly named used to be forgotten until finish's
    # ``dag_completeness`` gate.
    "auto_dispatch_initial_ready": True,
    # A resume is the other natural wave boundary: scan the whole flow, not only
    # the dependencies it just unlocked.
    "auto_dispatch_all_ready_on_resume": True,
    # Ready-but-undispatched work is a decision point, so remind about it on the
    # next turn instead of waiting out the board's normal 5-turn cooldown.
    "taskflow_reminder_cooldown_when_ready": 1,
    # Fast task-level watchdog (10 min heartbeat) — NOTICE only; the slow
    # 12h liveness sweep still owns actually failing a flow.
    "heartbeat_timeout_s": 600.0,
    # Deadlock detection thresholds — NOTICE only, never forced failure.
    "deadlock_tool_fail_count": 3,
    "deadlock_judge_fail_count": 5,
    "deadlock_no_progress_s": 1800.0,
    "reviewer_checklist_enabled": True,
    # 4k per dependency / 16k for the block: a synthesis prompt still sees several
    # full-length reports, while the block stays a fraction of any supported
    # model's window (the step judge's own result view is 8k).
    "aggregate_result_per_dep_max_chars": 4000,
    "aggregate_result_total_max_chars": 16000,
    "chain_max_steps": 4,
    "chain_max_tokens": 5_000_000,
}
