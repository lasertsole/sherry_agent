"""Read-only query functions over the in-memory store, used by spawn/announce/control modules."""

from collections import deque

from ..types.registry import SubagentRunRecord, ExecutionStatus, DeliveryStatus
from . import memory


def list_runs_for_requester(requester_session_key: str) -> list[SubagentRunRecord]:
    """Return all runs whose requester matches the given session key."""
    return [run for run in memory.values() if run.requester_session_key == requester_session_key]


def list_runs_for_expert(expert_id: str) -> list[SubagentRunRecord]:
    """Return all runs attributed to the given expert (name is the expert id)."""
    return [run for run in memory.values() if run.expert_id == expert_id]


def list_runs_for_team(team_id: str) -> list[SubagentRunRecord]:
    """Return all runs requested from sessions bound to the given team."""
    return [run for run in memory.values() if run.team_id == team_id]


def find_run_by_label(label: str) -> SubagentRunRecord | None:
    """Find the run carrying the given label (superagent ticket id)."""
    for run in memory.values():
        if run.label == label:
            return run
    return None


def list_descendant_runs(requester_session_key: str) -> list[SubagentRunRecord]:
    """BFS-collect all descendant runs rooted at the given requester session key.

    Builds the requester → runs index once and walks that, so the cost is one
    registry pass plus the BFS — the previous implementation re-scanned every
    run record (``memory.values()``) once per expanded node (O(N*D)). The
    frontier is a deque: ``list.pop(0)`` shifts the whole queue on every visit,
    which is quadratic for a wide fan-out (one requester holding thousands of
    children).
    """
    index = build_read_index()
    result: list[SubagentRunRecord] = []
    queue = deque([requester_session_key])
    visited: set[str] = set()
    while queue:
        current = queue.popleft()
        if current in visited:
            continue
        visited.add(current)
        for child in index.get(current, ()):
            result.append(child)
            queue.append(child.child_session_key)
    return result


def count_active_runs_for_session(session_key: str) -> int:
    """Count RUNNING or PENDING runs for the given requester session."""
    return sum(
        1
        for run in memory.values()
        if run.requester_session_key == session_key
        and run.execution.status in (ExecutionStatus.RUNNING, ExecutionStatus.PENDING)
    )


def count_active_descendant_runs(session_key: str) -> int:
    """Count RUNNING or PENDING runs among all descendants of the given session."""
    descendants = list_descendant_runs(session_key)
    return sum(
        1
        for run in descendants
        if run.execution.status in (ExecutionStatus.RUNNING, ExecutionStatus.PENDING)
    )


def count_pending_descendant_runs(session_key: str) -> int:
    """Count PENDING or IN_PROGRESS delivery-status runs among all descendants."""
    descendants = list_descendant_runs(session_key)
    return sum(
        1
        for run in descendants
        if run.delivery.status in (DeliveryStatus.PENDING, DeliveryStatus.IN_PROGRESS)
    )


def get_run_by_child_session_key(child_session_key: str) -> SubagentRunRecord | None:
    """Look up the latest run by its child_session_key (deprecated for chains)."""
    return memory.find_by_child_session_key(child_session_key)


def find_runs_by_child_session_key(child_session_key: str) -> list[SubagentRunRecord]:
    """All runs for one child_session_key ordered oldest -> newest."""
    return memory.find_runs_by_child_session_key(child_session_key)


def get_run_for_step(
    *,
    flow_id: str | None = None,
    step_id: str | None = None,
    child_session_key: str | None = None,
) -> SubagentRunRecord | None:
    """Resolve the run executing a TaskFlow step (precise for chain sessions)."""
    flow = (flow_id or "").strip()
    step = (step_id or "").strip()
    child = (child_session_key or "").strip()
    matches = [
        run
        for run in memory.values()
        if (flow and str(run.flow_id or "") == flow) and (step and str(run.step_id or "") == step)
    ]
    if not matches and child:
        matches = [run for run in memory.values() if run.child_session_key == child]
    if not matches:
        return None
    return max(matches, key=lambda run: (run.generation, run.execution.started_at or 0.0))


def build_read_index() -> dict[str, list[SubagentRunRecord]]:
    """Build a requester_session_key → list[run] lookup index."""
    index: dict[str, list[SubagentRunRecord]] = {}
    for run in memory.values():
        key = run.requester_session_key
        index.setdefault(key, []).append(run)
    return index


def find_run_by_task_name(requester_session_key: str, task_name: str) -> SubagentRunRecord | None:
    """Find a run matching both requester session key and task name."""
    for run in memory.values():
        if run.requester_session_key == requester_session_key and run.task_name == task_name:
            return run
    return None


def list_runs_for_controller(controller_session_key: str) -> list[SubagentRunRecord]:
    """Return runs where the session is either the requester or the child (i.e. controller-visible)."""
    return [
        run
        for run in memory.values()
        if run.requester_session_key == controller_session_key
        or run.child_session_key == controller_session_key
    ]


def count_all_active_runs() -> int:
    """Count all RUNNING or PENDING runs across all sessions (global concurrency view)."""
    return sum(
        1
        for run in memory.values()
        if run.execution.status in (ExecutionStatus.RUNNING, ExecutionStatus.PENDING)
    )


def has_live_run_for_session(session_key: str) -> bool:
    """Whether a live (PENDING/RUNNING/INTERRUPTED) run names this session.

    A session can be a run's requester (a parent) or its child; both directions
    count as liveness evidence. Used by the TaskFlow session-level liveness
    check so a subagent-owned flow is never collected while its child runs.
    """
    from .helpers import is_live_unended_run
    from .session_keys import normalize_session_key

    bare = normalize_session_key(session_key)
    if not bare:
        return False
    for run in memory.values():
        if not is_live_unended_run(run):
            continue
        if normalize_session_key(run.requester_session_key) == bare:
            return True
        if normalize_session_key(run.child_session_key) == bare:
            return True
    return False
