"""Fixtures and helpers for tests/agent/tools/taskflow/.

Two concerns are shared here:

1. ``isolated_db``: point the taskflow store module at a per-test tmp SQLite
   file and reset its once-per-process init state (mirrors the pattern in
   tests/agent/tools/subagent/test_store_sqlite.py).

2. Stub-tolerant loaders for REAL modules: when tests/agent/tools/subagent is
   collected in the same pytest process, its conftest installs sys.modules
   stubs at import time (including ``skills.loader`` and a no-op
   ``agent.tools.build_main_tools``). Tests that must observe REAL behavior
   (skill file discovery, the real _MAIN_TOOLS_BUILDERS wiring) therefore load
   the real source files under private module names, mirroring the
   ``_real_init_attr`` pattern established in tests/agent/tools/subagent/conftest.py.
"""

import asyncio
import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Any
from collections.abc import Callable

import pytest

_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())


def _capture_real_dispatch_child() -> None:
    """Stash the module's pristine ``dispatch_child`` for the opt-out fixture."""
    import importlib

    try:
        module = importlib.import_module("agent.tools.taskflow.tools._dispatch")
    except Exception:  # pragma: no cover - broken import environment: the opt-out fixture surfaces the error on its own
        return
    module.__dict__.setdefault("__real_dispatch_child__", module.dispatch_child)


_capture_real_dispatch_child()

_agent_tools_cache: Any = None


def _load_module_from_file(
    private_name: str,
    file_path: Path,
    *,
    is_package: bool = False,
) -> Any:
    """Load a real module file under a private sys.modules name."""
    spec = importlib.util.spec_from_file_location(
        private_name,
        file_path,
        submodule_search_locations=[str(file_path.parent)] if is_package else None,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot create import spec for {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[private_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _real_agent_tools() -> Any:
    global _agent_tools_cache
    if _agent_tools_cache is None:
        _agent_tools_cache = _load_module_from_file(
            "_taskflow_real_agent_tools",
            _ROOT / "agent" / "tools" / "__init__.py",
            is_package=True,
        )
    return _agent_tools_cache


def _fix_stub_run_async() -> None:
    """Make ``from pub.func import run_async`` work inside the stub regime.

    The tests/agent/tools/subagent conftest stubs ``pub.func`` with a PEP 562
    ``__getattr__`` that resolves a missing name by importing the same-named
    submodule and returning its re-export. For ``run_async`` that import has
    a side effect: the import machinery binds the ``pub.func.run_async``
    SUBMODULE as the package attribute, shadowing the re-export before
    ``IMPORT_FROM`` reads it. Real modules loaded afterwards (mcp_plugin's
    ``from pub.func import run_async``) therefore get the module object and
    ``run_async(client.get_tools())`` explodes as ``TypeError: 'module'
    object is not callable``. Bind the real function (run_async.py imports
    only asyncio/threading, no heavy deps) onto the stub so normal attribute
    lookup wins. No-op when pub.func is real or already fixed.
    """
    stub = sys.modules.get("pub.func")
    if stub is None:
        return
    if callable(getattr(stub, "run_async", None)):
        return
    real = _load_module_from_file(
        "_taskflow_real_pubfunc_run_async",
        _ROOT / "pub" / "func" / "run_async.py",
    )
    setattr(stub, "run_async", real.run_async)


@pytest.fixture(autouse=True)
def _keep_finish_time_replay_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """A taskflow test must opt in before finish re-runs real shell commands.

    Most tests seed synthetic evidence such as ``pytest foo.py``; replaying it
    in the repository would both be wrong and execute the repo's suite. The
    regression-gate tests re-enable the switch in their own fixture.
    """
    from config.features import EVIDENCE_REGRESSION_GATE

    monkeypatch.setitem(EVIDENCE_REGRESSION_GATE, "enabled", False)


@pytest.fixture()
def isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the taskflow store module at a tmp_path db and reset init state."""
    from agent.tools.taskflow.registry import store_sqlite

    db_path = tmp_path / "taskflow_registry.db"
    monkeypatch.setattr(store_sqlite, "_DB_DIR", tmp_path)
    monkeypatch.setattr(store_sqlite, "_DB_PATH", db_path)
    monkeypatch.setattr(store_sqlite, "_initialized", False)
    monkeypatch.setattr(store_sqlite, "_init_loop", None)
    # Fresh lock per test, mirroring the subagent reference: a contended
    # acquire BINDS an asyncio.Lock to the acquiring test's event loop, and
    # pytest-asyncio creates a new loop per test.
    monkeypatch.setattr(store_sqlite, "_init_lock", asyncio.Lock())
    monkeypatch.setattr(store_sqlite, "_sync_tables_ready", False)

    # A taskflow_create now binds a todo (the flow's GC root), so the todolist
    # store must be isolated in the same fixture or every taskflow test would
    # write into the repository's real todos.db.
    from agent.tools.todolist.registry import store_sqlite as todo_store

    monkeypatch.setattr(todo_store, "_DB_DIR", tmp_path)
    monkeypatch.setattr(todo_store, "_DB_PATH", tmp_path / "todos.db")
    monkeypatch.setattr(todo_store, "_initialized", False)
    monkeypatch.setattr(todo_store, "_init_loop", None)
    monkeypatch.setattr(todo_store, "_init_lock", asyncio.Lock())
    monkeypatch.setattr(todo_store, "_sync_tables_ready", False)

    # Flow deletion/GC now purges the matching completion persistence records;
    # keep that table out of the repository's real registry DB as well.
    from agent.tools.subagent.registry import pending_injections as pending_store

    monkeypatch.setattr(pending_store, "_DB_DIR", tmp_path)
    monkeypatch.setattr(pending_store, "_DB_PATH", tmp_path / "pending_injections.db")
    return db_path


@pytest.fixture(autouse=True)
def _isolated_child_dispatch(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Never spawn a real child from a resume's auto-dispatch.

    ``taskflow_resume`` dispatches the wave it just unlocked (auto_dispatch),
    which in a unit test would reach ``spawn_subagent_direct`` and leave a real
    registry row + background task behind. The seam is
    ``_dispatch.dispatch_child``; this fixture records the calls and hands back
    a synthetic child key, so tests observe the DECISION hermetically. A test
    that must exercise the real spawn chain opts out with ``real_child_dispatch``.
    """
    from agent.tools.taskflow.tools import _dispatch

    spawned: list[dict[str, Any]] = []

    async def _fake_dispatch_child(
        task,
        requester_session_key,
        label=None,
        functional_role=None,
        output_schema=None,
        step_model=None,
        step_timeout_seconds=None,
        flow_id=None,
        step_id=None,
        approval_context=None,
        **_expert_kwargs,
    ) -> str:
        spawned.append(
            {
                "task": task,
                "requester": requester_session_key,
                "label": label,
                "flow_id": flow_id,
                "step_id": step_id,
                "approval_context": approval_context,
            }
        )
        return f"agent:auto:subagent:{len(spawned)}"

    monkeypatch.setattr(_dispatch, "dispatch_child", _fake_dispatch_child)
    return spawned


@pytest.fixture()
def seed_child_verdict():
    """Seed a TERMINAL child run carrying a persisted CompletionJudge verdict.

    TaskFlow resume no longer runs a judge of its own: criteria-bearing steps
    read ``completion.judge_verdict`` / ``judge_feedback`` from the child run.
    This fixture installs such a run under the child session key and removes it
    afterwards, so tests can decide the verdict without an LLM or the goal loop.
    """
    from agent.tools.subagent.registry import memory as run_memory
    from agent.tools.subagent.types.registry import (
        CompletionState,
        ExecutionState,
        ExecutionStatus,
        SubagentRunRecord,
    )

    created: list[str] = []

    def _seed(
        child_key: str,
        verdict: str | None = None,
        feedback: str = "",
        *,
        result_text: str | None = None,
        handoff: dict | None = None,
    ) -> SubagentRunRecord:
        run = SubagentRunRecord(
            run_id=f"seed-verdict-{child_key}",
            child_session_key=child_key,
            requester_session_key="agent:main:session:seed-verdict",
            task="seeded task",
            execution=ExecutionState(status=ExecutionStatus.TERMINAL),
            completion=CompletionState(
                required=True,
                result_text=result_text,
                handoff=handoff,
                judge_verdict=verdict,
                judge_feedback=feedback or None,
            ),
        )
        run_memory.set_run(run)
        created.append(run.run_id)
        return run

    yield _seed
    for run_id in created:
        run_memory.delete(run_id)


@pytest.fixture()
def real_child_dispatch(monkeypatch: pytest.MonkeyPatch):
    """Opt out of ``_isolated_child_dispatch`` for spawn-chain smoke tests.

    Re-installs the module's own ``dispatch_child`` (captured before the autouse
    fixture replaced it) so the real ``spawn_subagent_direct`` chain runs — the
    smoke tests stub the lane and the child-agent build themselves.
    """
    from agent.tools.taskflow.tools import _dispatch

    real = _dispatch.__dict__.get("__real_dispatch_child__")
    if real is None:
        raise RuntimeError("the real dispatch_child was not captured")
    monkeypatch.setattr(_dispatch, "dispatch_child", real)
    return real


@pytest.fixture(autouse=True)
def _hermetic_decision_llms(monkeypatch: pytest.MonkeyPatch) -> None:
    """No hermetic taskflow test may reach the network through a decision model.

    Both the gate forks and the nudge forks import their model builder at call
    time: Phase 2 uses ``models.build_taskflow_llm`` while older helpers use
    ``models.build_auxiliary_llm``. A test that wants a verdict patches the
    matching seam itself and its patch wins. Everything else fails open exactly
    like an unreachable judge — without this, a described flow in a unit test
    could call the live provider.
    """

    def _unreachable(name: str) -> Callable[..., object]:
        def _factory(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError(f"{name} is stubbed in hermetic taskflow tests")

        return _factory

    monkeypatch.setattr("models.build_auxiliary_llm", _unreachable("auxiliary model"))
    monkeypatch.setattr("models.build_taskflow_llm", _unreachable("taskflow model"))


@pytest.fixture()
def build_main_tools_real() -> Callable[[], list]:
    """Call build_main_tools, robust against the unit-test stub regime.

    In a solo run of tests/agent/tools/taskflow the real agent.tools package is
    importable and the call goes through normally. When tests/agent/tools/subagent
    is collected first in the same process, its conftest replaces
    ``agent.tools.build_main_tools`` with ``lambda: []``; in that case fall
    back to the real package __init__ loaded under a private name.
    """

    def _build() -> list:
        from agent.tools import build_main_tools

        tools = build_main_tools()
        if tools:
            return list(tools)
        _fix_stub_run_async()
        return list(_real_agent_tools().build_main_tools())

    return _build
