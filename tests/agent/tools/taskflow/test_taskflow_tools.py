"""Behavior tests for the taskflow tool family and wiring.

Covers the five acceptance checks:
1. build_main_tools() exposes the two merged taskflow surfaces
2. create -> run_task -> resume -> finish full chain, readable back across a
   simulated restart (fresh connections / new event loop)
3. concurrent double-write on one flow: exactly one expectedRevision conflict
   and the error carries the latest revision
4. resume injects a child result idempotently (same result never injected twice)
5. the tool family loads with no P0-1 guard layer wired

The taskflow SKILL.md the old check 4 asserted was retired on 2026-12-02; the
tool schemas carry its operational contract now, so there is no skill file to
discover.

The run_task dispatcher is the shared module-level seam
(taskflow.tools._dispatch.dispatch_child) and is monkeypatched in every test
here: the real spawn pipeline is never invoked.
"""

from tests.agent.tools._helpers import json_schema
from tests.agent.tools._helpers import meta
from agent.tools.taskflow.tools._shared import tool_coroutine
import asyncio
import sys
from pathlib import Path

import pytest

from agent.tools.taskflow import build_legacy_taskflow_tools, build_taskflow_tools
from agent.tools.taskflow.config import INITIAL_REVISION
from agent.tools.taskflow.registry import store_sqlite

_SESSION = "sess-1"

# The real module, NOT the tool object: the family package re-exports the tool
# under the same name, so package-attribute traversal (from-imports, pytest
# string targets) resolves to the StructuredTool. sys.modules keys are exact
# strings and immune to that shadowing.
taskflow_run_task_module = sys.modules["agent.tools.taskflow.tools.taskflow_run_task"]
taskflow_dispatch_module = sys.modules["agent.tools.taskflow.tools._dispatch"]

EXPECTED_TOOL_NAMES = [
    "taskflow",
    "taskflow_inspect",
]

READ_ONLY_TASKFLOW_TOOLS = {"taskflow_inspect"}


def _tool_map() -> dict:
    """The original module tools; behavior tests use their direct entry points."""
    tools = build_legacy_taskflow_tools()
    assert len(tools) == 17
    return {t.name: t for t in tools}


def _fake_dispatch(child_key: str, calls: list | None = None):
    async def _dispatch(
        task: str,
        requester_session_key: str,
        label: str | None = None,
        **_kwargs: object,
    ) -> str:
        if calls is not None:
            calls.append((task, requester_session_key, label))
        return child_key

    return _dispatch


# ---------------------------------------------------------------------------
# Acceptance 1: main toolset wiring
# ---------------------------------------------------------------------------


pytestmark = [pytest.mark.unit]


def test_builder_returns_full_family():
    tools = build_taskflow_tools()
    assert [t.name for t in tools] == EXPECTED_TOOL_NAMES
    assert all(t.handle_tool_error for t in tools)


def test_builder_returns_tools_in_pinned_order():
    tools = build_taskflow_tools()
    assert [t.name for t in tools] == [
        "taskflow",
        "taskflow_inspect",
    ]
    assert all(meta(t).get("scope") == "main_only" for t in tools)


def test_read_only_taskflow_tools_declare_idempotent_true():
    """Given the taskflow family, When built, Then pure reporting tools hash."""
    tools = {t.name: t for t in build_taskflow_tools()}
    for name in READ_ONLY_TASKFLOW_TOOLS:
        assert meta(tools[name])["idempotent"] is True, name


def test_side_effecting_taskflow_tools_declare_idempotent_false():
    """Given the taskflow family, When built, Then every mutating tool refuses
    result hashing (idempotent=False)."""
    tools = {t.name: t for t in build_taskflow_tools()}
    for name, tool in tools.items():
        if name in READ_ONLY_TASKFLOW_TOOLS:
            continue
        assert meta(tool)["idempotent"] is False, name


def test_taskflow_idempotency_metadata_survives_repeated_builds():
    """Given repeated builds, When merging metadata, Then no key is dropped."""
    tools: dict = {}
    for _ in range(2):
        tools = {t.name: t for t in build_taskflow_tools()}
    action_idempotency = {
        "taskflow": {"create", "plan", "update_steps", "resume", "complete_step"},
    }
    action_skip_heartbeat = {"taskflow": {"wait_all"}}
    for name, tool in tools.items():
        read_only = name in READ_ONLY_TASKFLOW_TOOLS
        expected = {
            "scope": "main_only",
            "idempotent": read_only,
            "side_effect_scope": "none" if read_only else "session",
            "concurrent_safe": read_only,
            "compactable": read_only,
            "prune_summary": "taskflow inspect" if read_only else "taskflow",
            "delegation_pressure": "count" if read_only else "",
        }
        actions = action_idempotency.get(name)
        if actions:
            expected["idempotent_actions"] = tuple(sorted(actions))
        skip_actions = action_skip_heartbeat.get(name)
        if skip_actions:
            expected["skip_heartbeat_actions"] = tuple(sorted(skip_actions))
        # ``ensure_tool_metadata`` fills the optional schema defaults when the
        # tool is registered through ``build_main_tools``. The fill is
        # legitimate and order-dependent (any earlier test that builds the real
        # tool list leaves it on the module-level singleton), so compare the
        # declared contract exactly and merely allow those defaults on top.
        extras = set(meta(tool)) - set(expected)
        assert extras <= {"destructive", "high_risk"}, (name, extras)
        assert {key: meta(tool)[key] for key in expected} == expected, name


def test_every_registered_tool_documents_its_actions():
    """The tool schemas are the operative contract (the SKILL.md was retired).

    Every registered taskflow tool carries a non-empty description, and a tool
    that dispatches on ``action`` names EVERY enum value in its schema
    description — the model reads the schema, not the source, so an action the
    schema does not name is an action the model cannot discover.
    """
    for tool in build_taskflow_tools():
        description = (tool.description or "").strip()
        assert description, f"{tool.name} has no description"
        schema = json_schema(tool.args_schema) if tool.args_schema else {}
        action_field = schema.get("properties", {}).get("action") or {}
        for value in action_field.get("enum") or []:
            documented = value in action_field.get("description", "") or value in description
            assert documented, f"{tool.name}: action {value!r} is undocumented"


def test_build_main_tools_contains_taskflow_family(build_main_tools_real):
    names = [t.name for t in build_main_tools_real()]
    for prefix in EXPECTED_TOOL_NAMES:
        assert any(n.startswith(prefix) for n in names), f"missing {prefix} in {names}"


# ---------------------------------------------------------------------------
# Acceptance 2: full chain across a simulated restart
# ---------------------------------------------------------------------------


def test_full_chain_create_run_resume_finish_across_restart(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    dispatched: list = []

    async def fake_dispatch(
        task: str,
        requester_session_key: str,
        label: str | None = None,
        **_kwargs: object,
    ) -> str:
        dispatched.append((task, requester_session_key, label))
        return "agent:main:subagent:child-1"

    monkeypatch.setattr(taskflow_dispatch_module, "dispatch_child", fake_dispatch)

    tools = _tool_map()

    async def phase1() -> None:
        out = await tool_coroutine(tools["taskflow_create"])(
            session_id=_SESSION, flow_id="flow-1", description="demo chain"
        )
        assert "flow-1" in out
        assert "revision=1" in out

        out = await tool_coroutine(tools["taskflow_run_task"])(
            flow_id="flow-1", task="collect data", session_id=_SESSION
        )
        assert "child-1" in out
        assert "step" in out

        out = await tool_coroutine(tools["taskflow_resume"])(
            session_id=_SESSION,
            flow_id="flow-1",
            child_session_key="agent:main:subagent:child-1",
            result="all data collected",
        )
        assert "TaskFlow resumed" in out

        out = await tool_coroutine(tools["taskflow_finish"])(
            session_id=_SESSION, flow_id="flow-1", summary="chain done"
        )
        assert "status=done" in out

    asyncio.run(phase1())  # event loop 1 (first "process")

    # Simulated restart: fresh once-per-process init state; same db file.
    monkeypatch.setattr(store_sqlite, "_initialized", False)
    monkeypatch.setattr(store_sqlite, "_init_loop", None)
    monkeypatch.setattr(store_sqlite, "_init_lock", asyncio.Lock())
    monkeypatch.setattr(store_sqlite, "_sync_tables_ready", False)

    async def phase2() -> None:
        flow = await store_sqlite.get_flow("flow-1", _SESSION)
        assert flow is not None
        assert flow["status"] == "done"
        assert flow["child_session_key"] == "agent:main:subagent:child-1"
        assert flow["expected_revision"] == 4  # create + run_task + resume + finish
        assert flow["state"]["results"][0]["result"] == "all data collected"
        assert flow["state"]["steps"][0]["child_session_key"] == "agent:main:subagent:child-1"

        summary = await tool_coroutine(tools["taskflow_summary"])(
            session_id=_SESSION, flow_id="flow-1"
        )
        assert "flow-1" in summary
        assert "done" in summary
        assert "child-1" in summary

    asyncio.run(phase2())  # event loop 2 (second "process")

    assert dispatched == [("collect data", "agent:main:session:sess-1", None)]


# ---------------------------------------------------------------------------
# Acceptance 3: optimistic-lock conflict carries the latest revision
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_conflict_exactly_one_wins_with_latest_revision(isolated_db: Path):
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="conflict probe"
    )

    results = await asyncio.gather(
        tool_coroutine(tools["taskflow_set_waiting"])(
            session_id=_SESSION,
            flow_id="flow-1",
            wait_reason="writer A",
            expected_revision=INITIAL_REVISION,
        ),
        tool_coroutine(tools["taskflow_set_waiting"])(
            session_id=_SESSION,
            flow_id="flow-1",
            wait_reason="writer B",
            expected_revision=INITIAL_REVISION,
        ),
        return_exceptions=True,
    )

    # Business errors are returned as text, not raised: no exception may escape.
    assert not any(isinstance(r, BaseException) for r in results), results
    texts = [str(r) for r in results]

    winners = [t for t in texts if "status=waiting" in t]
    conflicts = [t for t in texts if "conflict" in t.lower()]
    assert len(winners) == 1, texts
    assert len(conflicts) == 1, texts
    assert "latest revision=2" in conflicts[0]
    assert "expected_revision=1" in conflicts[0]

    flow = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow is not None
    assert flow["status"] == "waiting"
    assert flow["expected_revision"] == 2


# ---------------------------------------------------------------------------
# Acceptance 4: resume is idempotent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resume_idempotent_no_double_injection(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        taskflow_dispatch_module, "dispatch_child", _fake_dispatch("agent:main:subagent:child-1")
    )
    tools = _tool_map()

    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="resume probe"
    )
    await tool_coroutine(tools["taskflow_run_task"])(
        flow_id="flow-1", task="step one", session_id=_SESSION
    )

    first = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key="agent:main:subagent:child-1",
        result="R1",
    )
    assert "TaskFlow resumed" in first
    flow_after_first = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow_after_first is not None
    assert flow_after_first["expected_revision"] == 3  # create + run_task + resume
    assert len(flow_after_first["state"]["results"]) == 1

    # Same (child_session_key, result) again: no second injection, no revision bump.
    second = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key="agent:main:subagent:child-1",
        result="R1",
    )
    assert "already resumed" in second
    flow_after_second = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow_after_second is not None
    assert flow_after_second["expected_revision"] == 3
    assert len(flow_after_second["state"]["results"]) == 1

    # A DIFFERENT result is a new injection.
    third = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key="agent:main:subagent:child-1",
        result="R2",
    )
    assert "TaskFlow resumed" in third
    flow_after_third = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow_after_third is not None
    assert len(flow_after_third["state"]["results"]) == 2


# ---------------------------------------------------------------------------
# Acceptance 5: the family loads with no P0-1 guard layer wired
# ---------------------------------------------------------------------------


def test_family_loads_without_p0_1_wiring():
    """The family is importable and buildable standalone: no guard layer, no
    server runtime, no spawn-pipeline import at module scope (the dispatch
    entry is a lazy module-level injectable reference)."""
    tools = build_taskflow_tools()
    assert len(tools) == 2
    assert all(t.name.startswith("taskflow") for t in tools)
    # The injection seam exists and can be replaced (used by every dispatch test).
    assert hasattr(taskflow_dispatch_module, "dispatch_child")


# ---------------------------------------------------------------------------
# Tool-level state machine details
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_returns_an_existing_non_terminal_flow_idempotently(isolated_db: Path):
    tools = _tool_map()
    first = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="first"
    )
    out = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="second"
    )
    assert first.startswith("TaskFlow created"), first
    assert out.startswith("TaskFlow already exists (idempotent)"), out
    assert "flow_id=flow-1" in out
    assert "nothing new was created" in out


@pytest.mark.asyncio
async def test_create_duplicate_terminal_flow_still_errors(isolated_db: Path):
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-done", description="first"
    )
    await store_sqlite.update_flow("flow-done", 1, session_id=_SESSION, status="done")

    out = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-done", description="second"
    )

    assert out.startswith("Error: TaskFlow 'flow-done' already exists and is terminal"), out
    assert "resumed_from" in out


@pytest.mark.asyncio
async def test_create_stores_creator_session_key(isolated_db: Path):
    tools = _tool_map()
    out = await tool_coroutine(tools["taskflow_create"])(
        flow_id="flow-1", description="session probe", session_id=_SESSION
    )
    assert "revision=1" in out
    flow = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow is not None
    assert flow["state"]["creator_session_key"] == "agent:main:session:sess-1"


@pytest.mark.asyncio
async def test_create_without_session_id_is_rejected(isolated_db: Path):
    """A flow with no owning session would be unreachable by any session."""
    tools = _tool_map()
    out = await tool_coroutine(tools["taskflow_create"])(
        flow_id="flow-1", description="legacy probe"
    )
    assert "Error" in out and "session_id" in out
    assert await store_sqlite.get_flow("flow-1", _SESSION) is None
    assert await store_sqlite.get_flow("flow-1", "") is None


@pytest.mark.asyncio
async def test_set_waiting_then_resume_cycle(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        taskflow_dispatch_module, "dispatch_child", _fake_dispatch("agent:main:subagent:child-2")
    )
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(session_id=_SESSION, flow_id="flow-1")

    out = await tool_coroutine(tools["taskflow_set_waiting"])(
        session_id=_SESSION, flow_id="flow-1", wait_reason="awaiting child result"
    )
    assert "status=waiting" in out
    flow = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow is not None
    assert flow["status"] == "waiting"
    assert flow["wait"] is not None
    assert flow["wait"]["reason"] == "awaiting child result"
    assert flow["expected_revision"] == 2

    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION,
        flow_id="flow-1",
        child_session_key="agent:main:subagent:child-2",
        result="done",
    )
    assert "status=running" in out
    flow = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow is not None
    assert flow["status"] == "running"
    assert flow["wait"] is None  # wait payload cleared on resume
    assert flow["expected_revision"] == 3


@pytest.mark.asyncio
async def test_run_task_registers_step_and_dispatch_args(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    dispatched: list = []

    async def fake_dispatch(
        task: str,
        requester_session_key: str,
        label: str | None = None,
        **_kwargs: object,
    ) -> str:
        dispatched.append((task, requester_session_key, label))
        return "agent:main:subagent:child-7"

    monkeypatch.setattr(taskflow_dispatch_module, "dispatch_child", fake_dispatch)
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="dispatch probe"
    )

    out = await tool_coroutine(tools["taskflow_run_task"])(
        flow_id="flow-1", task="write report", label="report", session_id=_SESSION
    )
    assert "child-7" in out
    assert dispatched == [("write report", "agent:main:session:sess-1", "report")]

    flow = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow is not None
    assert flow["child_session_key"] == "agent:main:subagent:child-7"
    assert flow["state"]["steps"][0]["task"] == "write report"
    assert flow["state"]["steps"][0]["child_session_key"] == "agent:main:subagent:child-7"
    assert flow["expected_revision"] == 2


@pytest.mark.asyncio
async def test_run_task_persists_the_auto_flag(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    async def fake_dispatch(
        task: str,
        requester_session_key: str,
        label: str | None = None,
        **_kwargs: object,
    ) -> str:
        return "agent:main:subagent:child-auto"

    monkeypatch.setattr(taskflow_dispatch_module, "dispatch_child", fake_dispatch)
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-auto-flag", description="auto flag probe"
    )

    out = await tool_coroutine(tools["taskflow_run_task"])(
        flow_id="flow-auto-flag",
        task="review later",
        auto=False,
        session_id=_SESSION,
    )

    assert "child-auto" in out, out
    flow = await store_sqlite.get_flow("flow-auto-flag", _SESSION)
    assert flow is not None
    assert flow["state"]["steps"][0]["auto"] is False


@pytest.mark.asyncio
async def test_run_task_rejects_terminal_flow(isolated_db: Path):
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(session_id=_SESSION, flow_id="flow-1")
    await tool_coroutine(tools["taskflow_cancel"])(
        session_id=_SESSION, flow_id="flow-1", reason="obsolete"
    )

    out = await tool_coroutine(tools["taskflow_run_task"])(
        session_id=_SESSION, flow_id="flow-1", task="zombie step"
    )
    assert "terminal" in out
    flow = await store_sqlite.get_flow("flow-1", _SESSION)
    assert flow is not None
    assert flow["expected_revision"] == 2  # unchanged by the rejected call


@pytest.mark.asyncio
async def test_finish_fail_cancel_transitions(isolated_db: Path):
    tools = _tool_map()
    for fid in ("flow-done", "flow-fail", "flow-cancel"):
        await tool_coroutine(tools["taskflow_create"])(session_id=_SESSION, flow_id=fid)

    out = await tool_coroutine(tools["taskflow_finish"])(
        session_id=_SESSION, flow_id="flow-done", summary="ok"
    )
    assert "status=done" in out
    out = await tool_coroutine(tools["taskflow_fail"])(
        session_id=_SESSION, flow_id="flow-fail", reason="bad input"
    )
    assert "status=failed" in out
    out = await tool_coroutine(tools["taskflow_cancel"])(
        session_id=_SESSION, flow_id="flow-cancel", reason="user aborted"
    )
    assert "status=cancelled" in out

    done = await store_sqlite.get_flow("flow-done", _SESSION)
    assert done is not None
    failed = await store_sqlite.get_flow("flow-fail", _SESSION)
    assert failed is not None
    cancelled = await store_sqlite.get_flow("flow-cancel", _SESSION)
    assert cancelled is not None
    assert done is not None and done["state"]["summary"] == "ok"
    assert failed is not None and failed["state"]["failure_reason"] == "bad input"
    assert cancelled is not None and cancelled["state"]["cancel_reason"] == "user aborted"

    # Terminal flows are immutable.
    for fid in ("flow-done", "flow-fail", "flow-cancel"):
        out = await tool_coroutine(tools["taskflow_set_waiting"])(
            session_id=_SESSION, flow_id=fid, wait_reason="x"
        )
        assert "terminal" in out


@pytest.mark.asyncio
async def test_unknown_flow_errors(isolated_db: Path):
    tools = _tool_map()
    out = await tool_coroutine(tools["taskflow_summary"])(session_id=_SESSION, flow_id="ghost")
    assert "not found" in out
    out = await tool_coroutine(tools["taskflow_resume"])(
        session_id=_SESSION, flow_id="ghost", result="x"
    )
    assert "not found" in out


# ---------------------------------------------------------------------------
# Session isolation at the tool boundary + subagent tool policy
# ---------------------------------------------------------------------------

_OTHER_SESSION = "sess-other"


def test_subagent_policy_drops_taskflow_but_keeps_todo(build_main_tools_real):
    """Taskflow is main-only; todo now survives the subagent policy pass."""
    from agent.tools.subagent.spawn.inherited_tool_policy import apply_tool_policy

    tools = build_main_tools_real()
    main_names = {t.name for t in tools}
    assert {
        "taskflow",
        "taskflow",
        "taskflow_inspect",
        "todo",
        "todo",
    } <= main_names
    assert "knowledge" not in main_names

    kept = {t.name for t in apply_tool_policy(tools, None, None)}

    assert not any(name.startswith("taskflow_") for name in kept), sorted(kept)
    assert "todo" in kept


@pytest.mark.asyncio
async def test_tools_cannot_touch_another_sessions_flow(isolated_db: Path):
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_OTHER_SESSION, flow_id="flow-other", description="other"
    )

    summary = await tool_coroutine(tools["taskflow_summary"])(
        session_id=_SESSION, flow_id="flow-other"
    )
    finish = await tool_coroutine(tools["taskflow_finish"])(
        session_id=_SESSION, flow_id="flow-other"
    )
    assert "not found" in summary and "not found" in finish

    untouched = await store_sqlite.get_flow("flow-other", _OTHER_SESSION)
    assert untouched is not None
    assert untouched["status"] == "running"

    own = await tool_coroutine(tools["taskflow_summary"])(
        session_id=_OTHER_SESSION, flow_id="flow-other"
    )
    assert "flow-other" in own


@pytest.mark.asyncio
async def test_list_shows_only_own_sessions_flows(isolated_db: Path):
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-mine", description="mine"
    )
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_OTHER_SESSION, flow_id="flow-theirs", description="theirs"
    )

    out = await tool_coroutine(tools["taskflow_list"])(session_id=_SESSION)

    assert "flow-mine" in out
    assert "flow-theirs" not in out


@pytest.mark.asyncio
async def test_create_duplicate_cross_session_hides_revision(isolated_db: Path):
    """A foreign flow_id collision reports existence without leaking its revision."""
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_OTHER_SESSION, flow_id="flow-1", description="first"
    )

    out = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="second"
    )

    assert "already exists" in out
    assert "revision=" not in out


# ---------------------------------------------------------------------------
# Resource ceilings: steps per flow + active flows per session
# ---------------------------------------------------------------------------


def _steps(n: int) -> list[dict]:
    return [
        {"step_id": f"step-{i}", "task": f"task {i}", "status": "ready", "depends_on": []}
        for i in range(1, n + 1)
    ]


@pytest.mark.asyncio
async def test_create_refuses_past_the_step_ceiling(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    from config.features import TASKFLOW_INFRA

    monkeypatch.setitem(TASKFLOW_INFRA, "max_steps_per_flow", 3)
    tools = _tool_map()

    out = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION,
        flow_id="flow-big",
        description="avalanche",
        initial_state={"steps": _steps(4)},
    )

    assert out.startswith("Error:")
    assert "4 steps" in out and "max is 3" in out
    assert "taskflow(action='plan')" in out
    assert await store_sqlite.get_flow("flow-big", _SESSION) is None, "nothing was created"


@pytest.mark.asyncio
async def test_create_accepts_exactly_the_step_ceiling(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    from config.features import TASKFLOW_INFRA

    monkeypatch.setitem(TASKFLOW_INFRA, "max_steps_per_flow", 3)
    tools = _tool_map()

    out = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION,
        flow_id="flow-edge",
        description="at the edge",
        initial_state={"steps": _steps(3)},
    )

    assert out.startswith("TaskFlow created")


@pytest.mark.asyncio
async def test_create_refuses_past_the_active_flow_ceiling(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    from config.features import TASKFLOW_INFRA

    monkeypatch.setitem(TASKFLOW_INFRA, "max_flows_per_session", 2)
    tools = _tool_map()
    for i in (1, 2):
        out = await tool_coroutine(tools["taskflow_create"])(
            session_id=_SESSION, flow_id=f"flow-{i}", description=f"flow {i}"
        )
        assert out.startswith("TaskFlow created")

    out = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-3", description="one too many"
    )

    assert out.startswith("Error:")
    assert "2 active flows" in out and "max 2" in out
    assert await store_sqlite.get_flow("flow-3", _SESSION) is None


@pytest.mark.asyncio
async def test_a_finished_flow_releases_its_slot(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """Only OPEN flows count: finishing one makes room for the next."""
    from config.features import TASKFLOW_INFRA

    monkeypatch.setitem(TASKFLOW_INFRA, "max_flows_per_session", 1)
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="first"
    )
    assert "max 1" in (
        await tool_coroutine(tools["taskflow_create"])(
            session_id=_SESSION, flow_id="flow-2", description="blocked"
        )
    )

    await tool_coroutine(tools["taskflow_finish"])(
        session_id=_SESSION, flow_id="flow-1", summary="done"
    )

    out = await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-2", description="after the close"
    )
    assert out.startswith("TaskFlow created")


@pytest.mark.asyncio
async def test_plan_refuses_at_the_ceiling_before_the_planner_call(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """The ceiling is refused cheaply — a planner call at the cap would be wasted."""
    from config.features import TASKFLOW_INFRA
    import models

    monkeypatch.setitem(TASKFLOW_INFRA, "max_flows_per_session", 1)
    tools = _tool_map()
    await tool_coroutine(tools["taskflow_create"])(
        session_id=_SESSION, flow_id="flow-1", description="first"
    )

    def _no_planner(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("the planner must not be consulted at the flow ceiling")

    monkeypatch.setattr(models, "build_auxiliary_llm", _no_planner)

    out = await tool_coroutine(tools["taskflow_plan"])(
        session_id=_SESSION, flow_id="plan-x", goal="something else entirely"
    )

    assert out.startswith("Error:")
    assert "1 active flows" in out
    assert await store_sqlite.get_flow("plan-x", _SESSION) is None
