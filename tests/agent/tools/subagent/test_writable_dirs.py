"""Subagent writable_dirs scope (2026-12-09 plan).

A child's write scope is frozen on its run record at spawn, checked before every
file/shell write and narrowed (never widened) when it spawns descendants. These
tests pin the admission gate, the tool-level interception, the prompt directive,
and the failed-run handoff / continuation contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.tools import ToolException

from agent.tools.pub_base.path_utils import (
    check_writable_dir,
    is_writable_subpath,
    normalize_writable_dir,
    session_writable_dirs,
)
from agent.tools.subagent.spawn.validation import external_writable_dirs
from agent.tools.subagent.registry import register_run
from agent.tools.subagent.registry import memory as run_memory
from agent.tools.subagent.spawn.handoff import (
    build_continuation_task,
    build_fallback_handoff,
)
from agent.tools.subagent.spawn.request import SpawnRequest
from agent.tools.subagent.spawn.system_prompt import writable_dirs_directive
from agent.tools.subagent.spawn.validation import validate_writable_dirs
from agent.tools.subagent.types.registry import SubagentRunRecord

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

ROOT = Path("/project")


@pytest.fixture(autouse=True)
def _isolated_runs():
    """Keep the run registry clean between tests."""
    before = dict(run_memory._runs) if hasattr(run_memory, "_runs") else None
    yield
    if before is not None:
        run_memory._runs.clear()
        run_memory._runs.update(before)


def _register(child: str, writable_dirs: list[str]) -> SubagentRunRecord:
    return register_run(
        child_session_key=child,
        requester_session_key="main",
        task="scope probe",
        writable_dirs=writable_dirs,
    )


# ── Request / record data model ──────────────────────────────────────


def test_spawn_request_defaults_to_empty_writable_dirs():
    request = SpawnRequest(task="t", requester_session_key="s")
    assert request.writable_dirs == []
    assert SpawnRequest.from_legacy(
        task="t", requester_session_key="s", writable_dirs=["src/"]
    ).writable_dirs == ["src/"]


def test_run_record_freezes_writable_dirs():
    run = _register("agent:main:subagent:wd-record", ["src/", "tests/"])
    persisted = run_memory.find_by_child_session_key(run.child_session_key)
    assert persisted is not None
    assert persisted.writable_dirs == ["src/", "tests/"]


# ── Admission gate ───────────────────────────────────────────────────


def test_writable_dirs_subset():
    ok, reason = validate_writable_dirs(["src/core"], ["src/"], False, ROOT)
    assert ok is True, reason


def test_writable_dirs_not_subset():
    ok, reason = validate_writable_dirs(["config/"], ["src/", "tests/"], False, ROOT)
    assert ok is False
    assert "outside the parent agent's writable scope" in reason
    assert "tell the parent" in reason.lower() or "Request the parent" in reason


def test_writable_dirs_redundant_subdir():
    ok, reason = validate_writable_dirs(["src/", "src/core/"], [], True, ROOT)
    assert ok is False
    assert "redundant subdirectory" in reason


def test_empty_writable_dirs_inherits_project_root():
    ok, reason = validate_writable_dirs([], ["src/"], False, ROOT)
    assert ok is True and reason == ""


def test_main_agent_may_request_external_dirs():
    ok, reason = validate_writable_dirs(["/etc/myapp/"], [], True, ROOT)
    assert ok is True
    assert external_writable_dirs(["/etc/myapp/", "src/"], ROOT) == ["/etc/myapp/"]


def test_no_hitl_on_deeper_level_when_subset():
    # A descendant's subset check passes without needing any operator prompt;
    # only the main→child layer ever calls the HITL gate.
    ok, reason = validate_writable_dirs(["src/lib"], ["src/"], False, ROOT)
    assert ok is True, reason


# ── Path helpers ─────────────────────────────────────────────────────


def test_normalize_and_subpath_helpers():
    assert normalize_writable_dir("src/", ROOT) == ROOT / "src"
    assert is_writable_subpath(ROOT / "src" / "core" / "a.py", ROOT / "src")
    assert not is_writable_subpath(ROOT / "config" / "a.py", ROOT / "src")


# ── Tool-level interception ──────────────────────────────────────────


def test_write_file_inside_writable(monkeypatch):
    child = "agent:main:subagent:wd-inside"
    _register(child, ["src/"])
    monkeypatch.setattr("agent.tools.pub_base.path_utils.current_project_dir", lambda sid: ROOT)
    # No exception = allowed.
    check_writable_dir(ROOT / "src" / "app.py", child, "write file")


def test_write_file_outside_writable_actionable_message(monkeypatch):
    child = "agent:main:subagent:wd-outside"
    _register(child, ["src/", "tests/"])
    monkeypatch.setattr("agent.tools.pub_base.path_utils.current_project_dir", lambda sid: ROOT)
    with pytest.raises(ToolException) as exc:
        check_writable_dir(ROOT / "config" / "settings.py", child, "write file")
    msg = str(exc.value)
    assert "outside your writable directories" in msg
    assert "src/, tests/" in msg
    assert "tell the parent agent" in msg


def test_empty_scope_allows_any_path():
    # Main agent / legacy child has no recorded scope → no application-level
    # restriction (existing path HITL still applies upstream).
    check_writable_dir(Path("/etc/passwd"), "main-session", "write file")


def test_session_writable_dirs_lookup_fail_open():
    assert session_writable_dirs("") == []
    assert session_writable_dirs("not-a-run") == []


def test_terminal_write_outside_writable(monkeypatch):
    from agent.tools.terminal.core import SafeShellTool

    child = "agent:main:subagent:wd-terminal"
    _register(child, ["src/"])
    monkeypatch.setattr("agent.tools.pub_base.path_utils.current_project_dir", lambda sid: ROOT)
    monkeypatch.setattr("runtime.session.project_dir.current_project_dir", lambda sid: ROOT)
    with pytest.raises(ToolException) as exc:
        SafeShellTool._check_writable_dir_violation("echo x > /etc/evil", child)
    assert "outside your writable" in str(exc.value)
    assert "tell the parent agent" in str(exc.value)


def test_terminal_write_inside_writable_allowed(monkeypatch):
    from agent.tools.terminal.core import SafeShellTool

    child = "agent:main:subagent:wd-terminal-ok"
    _register(child, ["src/"])
    monkeypatch.setattr("agent.tools.pub_base.path_utils.current_project_dir", lambda sid: ROOT)
    monkeypatch.setattr("runtime.session.project_dir.current_project_dir", lambda sid: ROOT)
    # Inside scope and temp excludes are both allowed.
    SafeShellTool._check_writable_dir_violation("echo x > src/out.txt", child)
    SafeShellTool._check_writable_dir_violation("echo x > /tmp/scratch.txt", child)


# ── Prompt injection ──────────────────────────────────────────


def test_prompt_injection():
    directive = writable_dirs_directive(["src/", "tests/"])
    assert "## Writable Directories" in directive
    assert "src/" in directive and "tests/" in directive
    assert "REJECTED" in directive
    assert "tell the parent agent" in directive
    assert writable_dirs_directive([]) == ""


# ── Handoff / continuation ───────────────────────────────────────────


def test_handoff_always_produced_on_failed():
    handoff = build_fallback_handoff(
        task="implement feature", writable_dirs=["src/"], reason="error: boom"
    )
    assert handoff["task_understanding"] == "implement feature"
    assert handoff["failed_branches"]
    assert "writable_dirs" in handoff["failed_branches"][0]["failure_reason"]


def test_handoff_fallback_on_interrupt():
    handoff = build_fallback_handoff(
        task="do X", writable_dirs=[], reason="killed", interrupted=True
    )
    assert "interrupted" in handoff["task_understanding"]
    assert handoff["success_steps"] == []


def test_continuation_task_injects_prev_handoff():
    prev = {
        "success_steps": [{"step": "read parser.py, found entry at L42"}],
        "failed_branches": [
            {"branch": "write /etc/conf", "failure_reason": "outside writable_dirs [src/]"}
        ],
    }
    out = build_continuation_task(prev, "implement taint tracking")
    assert "implement taint tracking" in out
    assert "read parser.py" in out
    assert "do NOT re-do" in out
    assert "write /etc/conf" in out
    assert "do NOT retry" in out


def test_error_message_actionable():
    child = "agent:main:subagent:wd-actionable"
    _register(child, ["src/"])
    with pytest.raises(ToolException) as exc:
        check_writable_dir(Path("/etc/myapp/conf.ini"), child, "write file")
    msg = str(exc.value)
    assert "/etc/myapp/conf.ini" in msg
    assert "src/" in msg
    assert "tell the parent agent" in msg


# ── HITL gate (first layer only) ─────────────────────────────────────


@pytest.mark.asyncio
async def test_hitl_on_first_level_external_headless_fails_closed(monkeypatch):
    import agent.middlewares.humanInTheLoop.approval_scope as scope_mod
    from agent.tools.subagent.spawn.core import _confirm_external_writable_dirs

    monkeypatch.setattr(scope_mod, "no_operator_in_scope", lambda: True)
    result = await _confirm_external_writable_dirs(["/etc/myapp"], "main")
    assert result is not None
    assert result.status == "forbidden"
    assert "no operator" in result.error


@pytest.mark.asyncio
async def test_hitl_on_first_level_external_approved(monkeypatch):
    import agent.middlewares.humanInTheLoop.approval_scope as scope_mod
    import agent.middlewares.humanInTheLoop.types as hitl_types
    from agent.tools.subagent.spawn.core import _confirm_external_writable_dirs

    monkeypatch.setattr(scope_mod, "no_operator_in_scope", lambda: False)
    monkeypatch.setattr(
        hitl_types, "interrupt", lambda request: {"decisions": [{"type": "approve"}]}
    )
    result = await _confirm_external_writable_dirs(["/etc/myapp"], "main")
    assert result is None  # approved → no refusal


@pytest.mark.asyncio
async def test_hitl_denied_refuses(monkeypatch):
    import agent.middlewares.humanInTheLoop.approval_scope as scope_mod
    import agent.middlewares.humanInTheLoop.types as hitl_types
    from agent.tools.subagent.spawn.core import _confirm_external_writable_dirs

    monkeypatch.setattr(scope_mod, "no_operator_in_scope", lambda: False)
    monkeypatch.setattr(
        hitl_types, "interrupt", lambda request: {"decisions": [{"type": "reject"}]}
    )
    result = await _confirm_external_writable_dirs(["/etc/myapp"], "main")
    assert result is not None
    assert "denied" in result.error


def test_add_writable_dirs_allowlist(monkeypatch):
    from agent.tools.pub_base.path_utils import add_writable_dirs_allowlist
    from runtime import state_register_mem

    session = "wd-allowlist-test"
    state_register_mem.clear_session(session)
    add_writable_dirs_allowlist(["/etc/myapp", "relative/"], session)
    entries = state_register_mem.get_state(session, "external_path_allowlist", [])
    assert "/etc/myapp/" in entries
    assert "relative/" not in entries  # absolute only
