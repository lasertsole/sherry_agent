"""The background_tasks reminder: warn before a post-compaction duplicate spawn.

Non-TaskFlow background work (a bare sessions_spawn or a backgrounded shell)
has no board view. Its only durable record is the live subagent/terminal
registries, so after a compaction — which drops old reminders — the model can
no longer see the in-flight work and may launch it again. This source re-derives
that view from the registries every turn.

Hermetic: both registries are patched per test; no process state leaks.
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import HumanMessage

from agent.middlewares.reminder_catalog import (
    ReminderSource,
    build_reminder_snapshot,
    registered_sources,
)
from agent.middlewares.reminder_catalog.sources import (
    _background_tasks_active,
    _background_tasks_builder,
    register_default_sources,
)
from agent.middlewares.summarization.summary_generation import _is_compress_excluded_reminder
from agent.tools.subagent.spawn.privilege import resolve_caller_session_key
from agent.tools.subagent.types.registry import (
    CompletionDeliveryState,
    DeliveryStatus,
    ExecutionState,
    ExecutionStatus,
    RunOutcome,
    RunOutcomeStatus,
    SubagentRunRecord,
)
from agent.tools.terminal.bg_registry import BackgroundTask
from pub.func.message.system_reminder import system_reminder_metadata

pytestmark = [pytest.mark.unit]


def _run(
    run_id: str,
    status: ExecutionStatus = ExecutionStatus.RUNNING,
    *,
    session: str = "s1",
    task_name: str | None = None,
) -> SubagentRunRecord:
    return SubagentRunRecord(
        run_id=run_id,
        child_session_key=f"agent:main:subagent:{run_id}",
        requester_session_key=resolve_caller_session_key(session),
        task=f"task {run_id}",
        task_name=task_name,
        execution=ExecutionState(status=status),
    )


def _restarted(
    run_id: str,
    *,
    session: str = "s1",
    reason: str | None = "process_restarted",
    delivery: DeliveryStatus = DeliveryStatus.PENDING,
    suppress_announce: str | None = None,
    suppress_completion: bool = False,
    flow_id: str | None = None,
    step_id: str | None = None,
) -> SubagentRunRecord:
    """A TERMINAL run shaped exactly like ``terminate_on_restart`` produces."""
    run = _run(run_id, ExecutionStatus.TERMINAL, session=session)
    return run.model_copy(
        update={
            "ended_reason": reason,
            "execution": ExecutionState(
                status=ExecutionStatus.TERMINAL,
                outcome=RunOutcome(
                    status=RunOutcomeStatus.TIMEOUT,
                    error="interrupted by a process restart",
                ),
            ),
            "delivery": CompletionDeliveryState(status=delivery),
            "suppress_announce_reason": suppress_announce,
            "suppress_completion_delivery": suppress_completion,
            "flow_id": flow_id,
            "step_id": step_id,
        }
    )


def _task(
    task_id: str,
    *,
    session: str = "s1",
    status: str = "running",
    command: str = "sleep 100",
) -> BackgroundTask:
    return BackgroundTask(
        task_id=task_id,
        session_id=session,
        pid=4242,
        command=command,
        output_path=None,
        started_at=0.0,
        status=status,
    )


@pytest.fixture
def registries(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[SubagentRunRecord], list[BackgroundTask]]:
    """Patch both registry read APIs to per-test lists; no process state touched."""
    import agent.tools.subagent.registry.queries as queries
    import agent.tools.terminal.bg_registry as bg_mod

    runs: list[SubagentRunRecord] = []
    tasks: list[BackgroundTask] = []

    def list_runs(key: str) -> list[SubagentRunRecord]:
        return [run for run in runs if run.requester_session_key == key]

    def count_active(key: str) -> int:
        return sum(
            1
            for run in list_runs(key)
            if run.execution.status in (ExecutionStatus.RUNNING, ExecutionStatus.PENDING)
        )

    def list_session(sid: str) -> list[BackgroundTask]:
        return [task for task in tasks if task.session_id == sid]

    def running_count(sid: str) -> int:
        return sum(1 for task in list_session(sid) if task.status == "running")

    monkeypatch.setattr(queries, "list_runs_for_requester", list_runs)
    monkeypatch.setattr(queries, "count_active_runs_for_session", count_active)
    monkeypatch.setattr(bg_mod.background_registry, "list_session", list_session)
    monkeypatch.setattr(bg_mod.background_registry, "running_count", running_count)
    return runs, tasks


def _source() -> ReminderSource:
    register_default_sources()
    return registered_sources()["background_tasks"]


# ── P1-2 cases ──────────────────────────────────────────────────────────────


def test_inactive_when_no_running(registries: tuple[list[Any], list[Any]]) -> None:
    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


def test_terminal_tasks_in_other_status_do_not_count(
    registries: tuple[list[Any], list[BackgroundTask]],
) -> None:
    _runs, tasks = registries
    tasks.append(_task("t-done", status="completed"))
    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


def test_lists_running_subagent(registries: tuple[list[SubagentRunRecord], list[Any]]) -> None:
    runs, _tasks = registries
    runs.append(_run("run-1", task_name="audit repo"))

    text = _background_tasks_builder("s1", {})
    assert text is not None
    assert 'Background agent "audit repo" (run-1) still running.' in text
    assert "Do NOT spawn a duplicate" in text
    assert _background_tasks_active("s1", {}) is True


def test_pending_subagent_listed(registries: tuple[list[SubagentRunRecord], list[Any]]) -> None:
    runs, _tasks = registries
    runs.append(_run("run-pending", ExecutionStatus.PENDING, task_name="queued"))

    text = _background_tasks_builder("s1", {})
    assert text is not None
    assert "run-pending" in text
    assert _background_tasks_active("s1", {}) is True


def test_terminal_workflow_statuses_are_not_advertised(
    registries: tuple[list[SubagentRunRecord], list[Any]],
) -> None:
    runs, _tasks = registries
    runs.append(_run("run-terminated", ExecutionStatus.TERMINAL))

    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


def test_lists_running_terminal(registries: tuple[list[Any], list[BackgroundTask]]) -> None:
    _runs, tasks = registries
    tasks.append(_task("bg-7", command="pytest -q"))

    text = _background_tasks_builder("s1", {})
    assert text is not None
    assert "Background shell bg-7 still running (pytest -q)." in text
    assert 'terminal_bg(action="kill", task_id="bg-7")' in text
    assert _background_tasks_active("s1", {}) is True


def test_compress_exclude_true() -> None:
    assert _source().compress_exclude is True


def test_filtered_from_summarizer_input() -> None:
    msg = HumanMessage(
        content="<system-reminder source=background_tasks>stale copy</system-reminder>",
        metadata=system_reminder_metadata("background_tasks"),
    )
    assert _is_compress_excluded_reminder(msg) is True


def test_injected_after_compaction(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two-phase snapshot rebuilds the reminder from live state."""
    runs, _tasks = registries
    runs.append(_run("run-live", task_name="still going"))

    import agent.middlewares.reminder_catalog.core as core_mod
    import agent.middlewares.reminder_catalog.dynamic as dynamic_mod

    source = _source()
    monkeypatch.setattr(core_mod, "_SOURCES", {"background_tasks": source})
    monkeypatch.setattr(core_mod, "_THROTTLE_STATE", {})
    monkeypatch.setattr(dynamic_mod, "_THROTTLE_STATE", {})

    messages, hashes = build_reminder_snapshot("s1", {"messages": []})
    assert "background_tasks" in hashes
    assert any("Do NOT spawn a duplicate" in str(msg.content) for msg in messages)


@pytest.mark.asyncio
async def test_live_turn_injection_uses_production_async_path(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The before_model path (aresolve_injections) actually emits the reminder."""
    runs, _tasks = registries
    runs.append(_run("run-async", task_name="live work"))

    import agent.middlewares.reminder_catalog.core as core_mod
    from agent.middlewares.reminder_catalog.core import aresolve_injections

    source = _source()
    monkeypatch.setattr(core_mod, "_SOURCES", {"background_tasks": source})
    monkeypatch.setattr(core_mod, "_THROTTLE_STATE", {})

    injections = await aresolve_injections("s1", {}, current_turn=1)
    assert "background_tasks" in injections
    assert "Do NOT spawn a duplicate" in injections["background_tasks"]


def test_per_session_isolation(
    registries: tuple[list[SubagentRunRecord], list[BackgroundTask]],
) -> None:
    runs, tasks = registries
    runs.append(_run("run-a", session="sA", task_name="A work"))
    tasks.append(_task("bg-b", session="sB", command="B work"))

    text_a = _background_tasks_builder("sA", {}) or ""
    text_b = _background_tasks_builder("sB", {}) or ""
    assert "run-a" in text_a and "bg-b" not in text_a
    assert "bg-b" in text_b and "run-a" not in text_b
    assert _background_tasks_active("sA", {}) is True
    assert _background_tasks_active("sB", {}) is True


def test_truncates_and_sanitizes_long_command(
    registries: tuple[list[Any], list[BackgroundTask]],
) -> None:
    _runs, tasks = registries
    tasks.append(_task("bg-long", command="echo " + "x" * 200 + "\nsecond line"))

    text = _background_tasks_builder("s1", {}) or ""
    body = text.split("still running (", 1)[1].split(").", 1)[0]
    assert len(body) == 120
    assert "\n" not in text and "\r" not in text


def test_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.tools.subagent.registry.queries as queries

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(queries, "list_runs_for_requester", boom)
    monkeypatch.setattr(queries, "count_active_runs_for_session", boom)

    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is True


# ── restart-recovery hint: anti-duplication cases ───────────────────────────
# The hint is advisory only. These cases pin that it never repeats a signal the
# rest of the system already delivers (live "still running", completion
# carriers, terminal shells) and never claims a result that will not arrive.


def test_restart_hint_shown_for_pending_delivery(
    registries: tuple[list[SubagentRunRecord], list[Any]],
) -> None:
    runs, _tasks = registries
    runs.append(_restarted("run-crashed"))

    text = _background_tasks_builder("s1", {})
    assert text is not None
    assert "1 background agent(s) were terminated by a process restart" in text
    assert "check for that result to avoid duplicate work" in text
    assert "steering queue" not in text  # kept short so live warnings keep budget
    # A restart-terminated run is not live work: no "still running" duplicate.
    assert "still running" not in text
    assert _background_tasks_active("s1", {}) is True


@pytest.mark.parametrize(
    "status",
    [
        DeliveryStatus.DELIVERED,
        DeliveryStatus.IN_PROGRESS,
        DeliveryStatus.FAILED,
        DeliveryStatus.SUSPENDED,
        DeliveryStatus.DISCARDED,
        DeliveryStatus.NOT_REQUIRED,
    ],
)
def test_no_restart_hint_once_a_carrier_or_retry_exists(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    status: DeliveryStatus,
) -> None:
    """DELIVERED means the carrier already told the parent; other states have their own retries."""
    runs, _tasks = registries
    runs.append(_restarted("run-crashed", delivery=status))

    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


def test_no_restart_hint_for_pending_orphan(
    registries: tuple[list[SubagentRunRecord], list[Any]],
) -> None:
    """pending_orphaned never started; the sweeper deliberately never announces it."""
    runs, _tasks = registries
    runs.append(_restarted("run-queued", reason="pending_orphaned"))

    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


@pytest.mark.parametrize("reason", [None, "killed", "completed", "superseded"])
def test_no_restart_hint_for_other_terminal_reasons(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    reason: str | None,
) -> None:
    runs, _tasks = registries
    runs.append(_restarted("run-other", reason=reason))

    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"suppress_announce": "owner-left"},
        {"suppress_completion": True},
    ],
)
def test_no_restart_hint_when_no_announce_is_coming(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    kwargs: dict[str, Any],
) -> None:
    runs, _tasks = registries
    runs.append(_restarted("run-silent", **kwargs))

    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


def test_live_and_restarted_runs_are_disjoint(
    registries: tuple[list[SubagentRunRecord], list[Any]],
) -> None:
    """One run cannot be both 'still running' and 'terminated by restart'."""
    runs, _tasks = registries
    runs.append(_run("run-live", task_name="live"))
    runs.append(_restarted("run-crashed"))

    text = _background_tasks_builder("s1", {}) or ""
    live_lines = [line for line in text.splitlines() if "still running" in line]
    hint_lines = [line for line in text.splitlines() if "process restart" in line]
    assert len(live_lines) == 1 and "run-live" in live_lines[0]
    assert len(hint_lines) == 1 and "run-crashed" not in hint_lines[0]


def test_restart_hint_aggregates_instead_of_repeating_per_run(
    registries: tuple[list[SubagentRunRecord], list[Any]],
) -> None:
    runs, _tasks = registries
    runs.extend([_restarted(f"run-{n}") for n in range(5)])

    text = _background_tasks_builder("s1", {}) or ""
    assert "5 background agent(s) were terminated" in text
    assert text.count("process restart") == 1


def test_restart_hint_does_not_mix_with_terminal_shell_guidance(
    registries: tuple[list[SubagentRunRecord], list[BackgroundTask]],
) -> None:
    runs, tasks = registries
    runs.append(_restarted("run-crashed"))
    tasks.append(_task("bg-7"))

    text = _background_tasks_builder("s1", {}) or ""
    assert "process restart" in text
    assert 'terminal_bg(action="kill", task_id="bg-7")' in text
    # Shell guidance is live work: it outranks the advisory restart hint.
    assert "Background shell" in text.splitlines()[0]
    assert "process restart" in text.splitlines()[-1]


def test_restart_hint_is_session_isolated(
    registries: tuple[list[SubagentRunRecord], list[BackgroundTask]],
) -> None:
    runs, _tasks = registries
    runs.append(_restarted("run-a", session="sA"))

    assert "process restart" in (_background_tasks_builder("sA", {}) or "")
    assert _background_tasks_builder("sB", {}) is None
    assert _background_tasks_active("sA", {}) is True
    assert _background_tasks_active("sB", {}) is False


@pytest.mark.asyncio
async def test_restart_hint_reaches_production_async_path(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs, _tasks = registries
    runs.append(_restarted("run-crashed"))

    import agent.middlewares.reminder_catalog.core as core_mod
    from agent.middlewares.reminder_catalog.core import aresolve_injections

    source = _source()
    monkeypatch.setattr(core_mod, "_SOURCES", {"background_tasks": source})
    monkeypatch.setattr(core_mod, "_THROTTLE_STATE", {})

    injections = await aresolve_injections("s1", {}, current_turn=1)
    assert "background_tasks" in injections
    assert "process restart" in injections["background_tasks"]


# ── conflict regressions ────────────────────────────────────────────────────
# These pin the two conflicts found during review: TaskFlow ownership and the
# per-source character budget competing with the live warnings.


@pytest.mark.parametrize(
    "kwargs",
    [{"flow_id": "flow-9"}, {"step_id": "step-9"}, {"flow_id": "flow-9", "step_id": "step-9"}],
)
def test_taskflow_bound_restart_is_not_hinted_here(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    kwargs: dict[str, Any],
) -> None:
    """taskflow_status owns those steps; its announce path auto-resumes them."""
    runs, _tasks = registries
    runs.append(_restarted("run-taskflow", **kwargs))

    assert _background_tasks_builder("s1", {}) is None
    assert _background_tasks_active("s1", {}) is False


def test_live_warnings_keep_budget_under_restart_hint(
    registries: tuple[list[SubagentRunRecord], list[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The advisory hint is clipped first, never the load-bearing live lines."""
    runs, _tasks = registries
    runs.append(_restarted("run-crashed"))
    for i in range(8):
        runs.append(_run(f"run-live-{i}", task_name=f"live {i}"))

    import agent.middlewares.reminder_catalog.core as core_mod
    from agent.middlewares.reminder_catalog.core import resolve_injections

    source = _source()
    monkeypatch.setattr(core_mod, "_SOURCES", {"background_tasks": source})
    monkeypatch.setattr(core_mod, "_THROTTLE_STATE", {})

    text = resolve_injections("s1", {}, current_turn=1)["background_tasks"]
    # Every live line fit BEFORE the hint was added; they must still all fit.
    for i in range(8):
        assert f"(run-live-{i}) still running." in text
    # The hint is the tail, so any truncation lands on it, not on live warnings.
    assert "process restart" in text
    assert text.index("still running") < text.index("process restart")
