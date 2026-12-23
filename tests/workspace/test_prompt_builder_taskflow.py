"""Unit tests for the pending-TaskFlow injection in workspace/prompt_builder.py.

On session start the prompt builder reads the session's non-terminal flows from
the taskflow registry (the store filters by session id in SQL) and injects a
concise summary (max 3 flows) so the agent can proactively continue unfinished
work. The block must fail-open and is skipped when the caller filters to
explicit files, matching the memory-block rule.
"""

import pytest


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _reminder(session_id: str, source_id: str) -> str:
    """The text the reminder catalogue injects for one source (see the plan).

    The TaskFlow board moved OUT of the system prompt into a
    ``<system-reminder>`` message; the assertions below are unchanged apart
    from where the text is read from.
    """
    from agent.middlewares.reminder_catalog import clear_session, resolve_injections

    clear_session(session_id)
    return resolve_injections(session_id, {}, current_turn=1).get(source_id, "")


class FakeStateDB:
    """In-memory stand-in for state_register_db (get/set_state only)."""

    def __init__(self):
        self._states: dict[str, dict[str, object]] = {}

    def get_state(self, session_id, key, default=None):
        return self._states.get(session_id, {}).get(key, default)

    def set_state(self, session_id, key, value):
        self._states.setdefault(session_id, {})[key] = value
        return True


class FakeMemoryStore:
    """Stand-in for agent.tools.memory.memory_store."""

    def format_for_system_prompt(self, target: str, session_id: str | None = None):
        return "MEMORY-LIVE" if target == "memory" else None


class FakeFlowStore:
    """Stand-in for the session-scoped registry read.

    Mirrors the real store's SQL contract: only rows whose ``session_id`` equals
    the requested one are returned.
    """

    def __init__(self):
        self.flows: list[dict] = []
        self.error: Exception | None = None
        self.calls = 0
        self.requested_sessions: list[str] = []

    def get_active_flows_sync(self, session_id: str) -> list[dict]:
        self.calls += 1
        self.requested_sessions.append(session_id)
        if self.error is not None:
            raise self.error
        return [flow for flow in self.flows if flow.get("session_id", "") == session_id]


pytestmark = [pytest.mark.unit]


@pytest.fixture
def prompt_env(tmp_path, monkeypatch):
    """Isolate persona files, memory, todos, boulder and the flow store."""
    file_names = ["AGENTS.md", "SOUL.md"]
    (tmp_path / "AGENTS.md").write_text("AGENTS-PERSONA", encoding="utf-8")
    (tmp_path / "SOUL.md").write_text("SOUL-PERSONA", encoding="utf-8")

    monkeypatch.setattr("workspace.prompt_builder.WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr("workspace.prompt_builder.ALL_SYSTEM_FILE_NAMES", file_names)
    monkeypatch.setattr("workspace.prompt_builder.get_skills_text", lambda *a, **k: "SKILLS-BLOCK")
    monkeypatch.setattr("runtime.state_register_db", FakeStateDB())
    monkeypatch.setattr("agent.tools.memory.memory_store", FakeMemoryStore())

    # No boulder file and no todos -> those blocks stay empty.
    monkeypatch.setattr("workspace.prompt_builder._BOULDER_PATH", tmp_path / "boulder.json")
    monkeypatch.setattr(
        "agent.tools.todolist.registry.store_sqlite.get_todos_sync", lambda session_id: []
    )

    flow_store = FakeFlowStore()
    monkeypatch.setattr(
        "agent.tools.taskflow.registry.store_sqlite.get_active_flows_sync",
        flow_store.get_active_flows_sync,
    )

    return {"flow_store": flow_store}


def _step(step_id, task, status="done"):
    return {"step_id": step_id, "task": task, "depends_on": [], "status": status}


def _flow(
    flow_id,
    *,
    status="running",
    session_id: str | None = "sess-main",
    description="do work",
    steps=None,
):
    """Build a registry flow row owned by ``session_id`` (None -> legacy row)."""
    state: dict = {"description": description, "steps": steps or []}
    return {
        "flow_id": flow_id,
        "status": status,
        "state": state,
        "session_id": session_id or "",
    }


def _steps_progress(*statuses):
    return [
        _step(f"s{index}", f"task {index}", status=status)
        for index, status in enumerate(statuses, start=1)
    ]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestTaskflowBlockInjection:
    def test_taskflow_block_injected_when_active(self, prompt_env):

        prompt_env["flow_store"].flows = [_flow("deploy-v2")]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "## Pending TaskFlows" in prompt
        assert "deploy-v2" in prompt
        assert (
            "Use taskflow_inspect(action='summary') to inspect a flow. Continue only if the user has not asked to stop."
            in prompt
        )

    def test_taskflow_block_absent_when_no_flows(self, prompt_env):
        from workspace.prompt_builder import build_system_prompt

        prompt_env["flow_store"].flows = []

        assert _reminder("sess-main", "taskflow_status") == ""
        prompt = build_system_prompt(session_id="sess-main")
        assert "AGENTS-PERSONA" in prompt

    def test_taskflow_block_absent_when_session_mismatch(self, prompt_env):

        prompt_env["flow_store"].flows = [_flow("other-flow", session_id="someone-else")]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "Pending TaskFlows" not in prompt
        # First injection is always due, so the cooldown probe is skipped.
        # Both TaskFlow sources (board + stall) probe the session-scoped store;
        # neither may read another session's flows.
        assert prompt_env["flow_store"].calls == 2
        assert prompt_env["flow_store"].requested_sessions == ["sess-main", "sess-main"]

    def test_taskflow_block_absent_when_no_session(self, prompt_env):
        from workspace.prompt_builder import build_system_prompt

        prompt_env["flow_store"].flows = [_flow("deploy-v2")]

        prompt = build_system_prompt(session_id=None)

        assert "Pending TaskFlows" not in prompt
        assert prompt_env["flow_store"].calls == 0

    def test_taskflow_block_shows_step_progress(self, prompt_env):
        prompt_env["flow_store"].flows = [
            _flow(
                "deploy-v2",
                steps=_steps_progress("done", "done", "ready", "blocked", "dispatched"),
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "2/5 steps done" in prompt
        # Ready work is status-only on the board; dispatch is event-driven.
        assert "ready: 1" in prompt
        assert "pending auto-dispatch" not in prompt
        assert "ready_to_dispatch" not in prompt
        assert "parallelize" not in prompt
        assert "blocked: 1" in prompt
        assert "blocked s4 (task 4) — no reason recorded" in prompt

    def test_taskflow_block_shows_ready_count_without_dispatch_hint(self, prompt_env):
        prompt_env["flow_store"].flows = [
            _flow(
                "fanout",
                steps=[
                    _step("s1", "implement the parser", status="done"),
                    _step("s2", "write the tests", status="ready"),
                    _step("s3", "update the docs", status="ready"),
                    _step("s4", "wire the CLI", status="ready"),
                    _step("s5", "downstream", status="blocked"),
                ],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "ready: 3" in prompt
        assert "pending auto-dispatch" not in prompt
        assert "parallelize via taskflow_dispatch!" not in prompt
        assert "taskflow(action='dispatch'" not in prompt

    def test_taskflow_block_never_prompts_ready_dispatch_for_auto_or_manual_steps(self, prompt_env):
        manual = _step("s2", "review upstream", status="ready")
        manual["auto"] = False
        prompt_env["flow_store"].flows = [
            _flow(
                "fanout",
                steps=[manual, _step("s3", "ordinary ready work", status="ready")],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "ready: 2" in prompt
        assert "manual dispatch checkpoint" not in prompt
        assert "pending auto-dispatch" not in prompt
        assert "ready_to_dispatch" not in prompt
        assert "taskflow(action='dispatch'" not in prompt

    def test_taskflow_block_asks_finish_when_all_steps_terminal(self, prompt_env):
        prompt_env["flow_store"].flows = [
            _flow(
                "done-steps",
                steps=[
                    _step("s1", "implement", status="done"),
                    _step("s2", "verify", status="done"),
                ],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "all steps terminal — close the flow with taskflow(action='finish'" in prompt
        assert "flow_id='done-steps'" in prompt

    def test_taskflow_block_marks_failed_spawns_for_manual_retry(self, prompt_env):
        step = _step("s1", "implement the parser", status="ready")
        step["last_spawn_error"] = "RuntimeError: lane refused the spawn"
        prompt_env["flow_store"].flows = [_flow("retry", steps=[step])]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "dispatch failed: s1(implement the parser)" in prompt
        assert "taskflow(action='dispatch', step_ids=['s1'])" in prompt
        assert "parallelize" not in prompt

    def test_taskflow_block_separates_failed_spawn_from_plain_ready(self, prompt_env):
        failed = _step("s1", "retry me", status="ready")
        failed["last_spawn_error"] = "RuntimeError: lane refused"
        prompt_env["flow_store"].flows = [
            _flow(
                "mixed",
                steps=[failed, _step("s2", "wave will start me", status="ready")],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "dispatch failed: s1(retry me)" in prompt
        assert "ready: 2" in prompt
        assert "pending auto-dispatch" not in prompt

    def test_taskflow_block_does_not_prompt_manual_checkpoint(self, prompt_env):
        manual = _step("s1", "review upstream", status="ready")
        manual["auto"] = False
        prompt_env["flow_store"].flows = [
            _flow(
                "checkpoint",
                steps=[manual, _step("s2", "ordinary ready work", status="ready")],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "ready: 2" in prompt
        assert "manual dispatch checkpoint" not in prompt
        assert "taskflow(action='dispatch'" not in prompt

    def test_taskflow_block_renders_block_reason_and_upstream(self, prompt_env):
        blocked = _step("s2", "verify the change", status="blocked")
        blocked["depends_on"] = ["s1"]
        blocked["block_reason"] = "StepJudge blocked: no evidence"
        cascade = _step("s3", "publish", status="blocked")
        cascade["depends_on"] = ["s2"]
        prompt_env["flow_store"].flows = [
            _flow(
                "blocked",
                steps=[
                    _step("s1", "collect", status="dispatched"),
                    blocked,
                    cascade,
                ],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "blocked: 2" in prompt
        assert (
            "blocked s2 (verify the change) — StepJudge blocked: no evidence "
            "(waiting on upstream: s1)" in prompt
        )
        assert "blocked s3 (publish) — waiting on upstream: s2" in prompt

    def test_taskflow_block_falls_back_to_next_when_nothing_is_ready(self, prompt_env):
        prompt_env["flow_store"].flows = [
            _flow(
                "linear",
                steps=[
                    _step("s1", "collect", status="done"),
                    _step("s2", "waiting on a child", status="dispatched"),
                    _step("s3", "after", status="blocked"),
                ],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "ready_to_dispatch" not in prompt
        assert 'next: s2 "waiting on a child" (dispatched)' in prompt

    def test_taskflow_block_max_three_flows(self, prompt_env):

        prompt_env["flow_store"].flows = [
            _flow(f"flow-{index}", description=f"work {index}") for index in range(1, 6)
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "flow-1" in prompt
        assert "flow-2" in prompt
        assert "flow-3" in prompt
        assert "flow-4" not in prompt
        assert "flow-5" not in prompt


class TestTaskflowFailOpen:
    def test_taskflow_block_fail_open(self, prompt_env):
        from workspace.prompt_builder import build_system_prompt

        prompt_env["flow_store"].error = RuntimeError("registry db unavailable")

        assert _reminder("sess-main", "taskflow_status") == ""
        prompt = build_system_prompt(session_id="sess-main")
        assert "AGENTS-PERSONA" in prompt
        assert "SKILLS-BLOCK" in prompt


class TestTaskflowGuards:
    def test_taskflow_block_absent_when_filtered_files(self, prompt_env):
        from workspace.prompt_builder import build_system_prompt

        prompt_env["flow_store"].flows = [_flow("deploy-v2")]

        prompt = build_system_prompt(selected_file_names=["AGENTS.md"], session_id="sess-main")

        assert "Pending TaskFlows" not in prompt
        assert prompt_env["flow_store"].calls == 0
        assert "AGENTS-PERSONA" in prompt

    def test_legacy_flow_without_session_not_injected(self, prompt_env):

        prompt_env["flow_store"].flows = [_flow("legacy-flow", session_id=None)]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "Pending TaskFlows" not in prompt
        assert "legacy-flow" not in prompt


class TestTaskflowPausedAndFailedDisplay:
    def test_paused_flow_is_not_shown_as_running(self, prompt_env):
        flow = _flow("paused-flow", steps=[_step("s1", "work", status="blocked")])
        flow["state"]["pause_reason"] = "structural_deadlock"
        prompt_env["flow_store"].flows = [flow]

        prompt = _reminder("sess-main", "taskflow_status")

        assert "[paused: structural_deadlock]" in prompt
        assert "[running]" not in prompt
        assert "taskflow(action='replan')" in prompt
        assert "taskflow(action='cancel')" in prompt

    def test_failed_step_is_named_as_failed_not_next(self, prompt_env):
        prompt_env["flow_store"].flows = [
            _flow(
                "failed-flow",
                steps=[
                    _step("s1", "collect", status="done"),
                    _step("s2", "implement", status="failed"),
                ],
            )
        ]

        prompt = _reminder("sess-main", "taskflow_status")

        assert 'failed: s2 "implement" (failed)' in prompt
        assert 'next: s2 "implement"' not in prompt
        assert "resume with corrected result or replan/update_steps" in prompt
