"""conftest for tests/agent/tools/subagent/: auto-load the agent.tools.subagent module alias."""

import importlib
import importlib.util
import sys
import types as stdlib_types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())

_SUBMODULE_LOADED = False

_real_init_cache: dict[str, object] = {}

# ``agent.middlewares`` re-exports resolved lazily from their concrete modules.
# Production code imports these names from the *package* at call time
# (``agent/fork.py::build_fork_agent``, ``spawn/core.py::_build_child_agent``)
# and hands them to ``create_agent``. A previous no-op ``lambda: None`` binding
# here made the package lie: ``create_agent`` received ``None`` middleware
# entries and crashed with ``AttributeError: type object 'NoneType' has no
# attribute 'wrap_tool_call'`` — inside the compression-todo fork's fail-open
# path, so every TestForkIsolation case failed in full-suite runs while
# passing in isolation. Resolve the REAL classes instead (same rationale as
# the real ``runtime.clear_all_register_sessions`` binding below); the
# concrete modules are light, so the package ``__init__`` stays unloaded.
_MIDDLEWARE_EXPORTS: dict[str, str] = {
    "IterationBudget": "agent.middlewares.iteration_budget.core",
    "ToolGuardrails": "agent.middlewares.tool_guardrails.core",
    "ToolCallNormalize": "agent.middlewares.tool_call_normalize.core",
    "Summarization": "agent.middlewares.summarization.core",
    "HeartbeatStaleness": "agent.middlewares.heartbeat_staleness.core",
    "MaxTokensBoostMiddleware": "agent.middlewares.max_tokens_boost.core",
}


def _real_init_attr(pkg: str, name: str):
    """Resolve ``name`` against the REAL package ``__init__`` of stubbed ``pkg``.

    Loads the real ``__init__.py`` once under a private name (so relative
    imports inside it keep working) and returns the requested attribute. This
    makes ``from <stub> import <name>`` behave like the real package for names
    that are plain re-exports (functions/classes) rather than same-named
    submodules — e.g. ``from context_engine import get_db`` or
    ``from pub.func import string_to_unique_int`` (which lives in
    ``string_to_int.py`` since the legacy hash modules were merged).
    """
    mod = _real_init_cache.get(pkg)
    if mod is None:
        pkg_dir = _ROOT.joinpath(*pkg.split("."))
        init_file = pkg_dir / "__init__.py"
        if not init_file.is_file():
            # e.g. ``plugins/`` is a plain namespace directory (no __init__.py).
            # Raise AttributeError — NOT FileNotFoundError — so ``hasattr(stub,
            # name)`` cleanly returns False and ``from pkg import name``
            # converts to a normal ImportError instead of an escaping
            # FileNotFoundError.
            raise AttributeError(f"stub module {pkg!r} has no attribute {name!r}")
        spec = importlib.util.spec_from_file_location(
            f"_real_init_{pkg.replace('.', '_')}",
            init_file,
            submodule_search_locations=[str(pkg_dir)],
        )
        if spec is None or spec.loader is None:
            raise AttributeError(f"stub module {pkg!r} has no attribute {name!r}")
        mod = importlib.util.module_from_spec(spec)
        # Register BEFORE exec: relative imports inside the real __init__
        # (e.g. channels/__init__.py -> `from .base import BaseChannel`)
        # look up the parent package in sys.modules.
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        _real_init_cache[pkg] = mod
    if not hasattr(mod, name):
        raise AttributeError(f"stub module {pkg!r} has no attribute {name!r}")
    return getattr(mod, name)


def _make_stub(mod_name: str) -> stdlib_types.ModuleType:
    """Create a lightweight stub that still resolves real names.

    Heavy package ``__init__`` files (``agent``, ``pub.func`` -> cv2 via
    ``media/*``, ``context_engine`` store, ...) are stubbed to keep the
    subagent import chain isolated. But ``tests/agent/tools/subagent`` sorts
    alphabetically before the sibling ``tests/agent/tools/test_*.py`` modules, so this conftest would
    poison ``sys.modules`` for the whole run. To keep the other tests
    working, stubs whose real package directory exists get:

    - a ``__path__``, so ``import <stub>.<submodule>`` loads the real code;
    - a module-level ``__getattr__`` (PEP 562) that resolves missing names
      the way the real package would: first via a same-named submodule
      (``from pub.func import run_async`` -> ``pub/func/run_async.py``),
      otherwise via the real package init (``from channels import
      BaseChannel`` -> ``channels/__init__.py`` re-export).
    """
    stub = stdlib_types.ModuleType(mod_name)
    real_dir = _ROOT.joinpath(*mod_name.split("."))
    if not real_dir.is_dir():
        return stub
    stub.__path__ = [str(real_dir)]

    def _getattr(name: str, _pkg: str = mod_name):
        if name.startswith("__") and name.endswith("__"):
            # Dunders must resolve to a plain AttributeError. ``inspect.getmodule``
            # (used by torch during import) does ``hasattr(module, '__file__')``
            # over EVERY entry in sys.modules — routing that through the
            # importlib fallbacks below raised FileNotFoundError (which hasattr
            # does not catch) and crashed the torch import mid-init.
            raise AttributeError(f"module {_pkg!r} has no attribute {name!r}")
        if _pkg == "agent.middlewares":
            mw_module = _MIDDLEWARE_EXPORTS.get(name)
            if mw_module is not None:
                return getattr(importlib.import_module(mw_module), name)
        try:
            sub = importlib.import_module(f"{_pkg}.{name}")
        except ModuleNotFoundError as exc:
            if exc.name != f"{_pkg}.{name}":
                raise  # a deeper import failed — surface the real error
            return _real_init_attr(_pkg, name)
        reexport = getattr(sub, name, None)
        return reexport if reexport is not None else sub

    stub.__getattr__ = _getattr
    return stub


def _setup_subagent_alias():
    global _SUBMODULE_LOADED
    if _SUBMODULE_LOADED:
        return

    for mod_name in [
        "agent",
        "agent.tools",
        "agent.core",
        "agent.checkpointer",
        "agent.middlewares",
        "pub.func",
        "models",
        "sessions",
        "runtime",
        "plugins",
        "context_engine",
        "channels",
        "skills",
    ]:
        if mod_name not in sys.modules:
            sys.modules[mod_name] = _make_stub(mod_name)

    # ``agent.core``'s graph-lease API: the real module is stubbed here, but
    # the server's turn lifecycle (``server/service/stream/messages.py``) calls
    # ``hold_agent``/``release_agent`` around every turn. Bind faithful no-op
    # stand-ins so a stubbed-process turn behaves exactly as before the lease
    # existed (the lease semantics are pinned in
    # ``tests/agent/core/test_agent_graph_lease.py``).
    core_stub = sys.modules["agent.core"]
    if not hasattr(core_stub, "hold_agent"):
        setattr(core_stub, "hold_agent", lambda graph: None)
        setattr(core_stub, "release_agent", lambda graph: None)

    # Light packages are NOT stubbed and load for real on demand: `config`
    # (path/num constants; chains need ENV_PATH, SRC_DIR, AUTO_SKILLS_DIR,
    # PLUGINS_PATH, ROOT_DIR, TEMP_DIR), `pub.types` (bus dataclasses /
    # message models), `server` (empty __init__), `bus` (async queues).

    # Bind the runtime package names that real runtime submodules re-import
    # from the package (middlewares do
    # `from runtime import state_register_mem`). SessionRegister MUST be bound
    # before importing state_register. `clear_all_register_sessions` binds
    # the REAL implementation: a 0-arg no-op lambda here used to overwrite
    # the attribute on the already-real runtime module in full-suite runs
    # and crash the ``system`` marker group (TypeError: takes 0 positional
    # arguments but 1 was given). Binding the real function is
    # signature-compatible and keeps the package alias a pass-through, not
    # a behavior swap.
    import runtime.session.core  # noqa: F401  (side-effect: must be in sys.modules for aliasing below)

    runtime_pkg = sys.modules["runtime"]
    setattr(runtime_pkg, "SessionRegister", sys.modules["runtime.session.core"].SessionRegister)
    setattr(runtime_pkg, "Register", sys.modules["runtime.session.core"].SessionRegister)
    import runtime.session.state_register  # noqa: F401  (side-effect: same, bound via sys.modules)

    setattr(
        runtime_pkg,
        "state_register_mem",
        sys.modules["runtime.session.state_register"].state_register_mem,
    )
    setattr(
        runtime_pkg,
        "state_register_db",
        sys.modules["runtime.session.state_register"].state_register_db,
    )
    setattr(
        runtime_pkg,
        "clear_all_register_sessions",
        sys.modules["runtime.session.core"].clear_all_register_sessions,
    )

    setattr(sys.modules["agent"], "tools", sys.modules["agent.tools"])
    # Include the required-tool scaffolding baseline: _build_child_agent now
    # validates its assembled tool face before create_agent(), and these
    # hermetic tests stub the builders to stay off heavy dependencies.
    setattr(
        sys.modules["agent.tools"],
        "build_main_tools",
        lambda: [
            stdlib_types.SimpleNamespace(name="read_file"),
            stdlib_types.SimpleNamespace(name="search_files"),
        ],
    )

    # ``pub.func.build_agent_config`` is BOTH the function re-exported by
    # ``pub.func.__init__`` and a submodule. This stub package never runs that
    # __init__, so a later ``from pub.func.build_agent_config import ...`` (e.g.
    # test_queue_e2e) would make the import machinery set the package attribute
    # to the MODULE and shadow the lambda below. Import the submodule FIRST so
    # later imports are no-ops and the function stand-in keeps the name.
    importlib.import_module("pub.func.build_agent_config")
    # NOTE: signature must accept positional args — server/service/stream/messages.py
    # get_pending_interrupt() calls build_agent_config(session_id).
    setattr(sys.modules["pub.func"], "build_agent_config", lambda *a, **kw: {})

    models_pkg = sys.modules["models"]
    # Accept the real builders' keyword arguments (``temperature``,
    # ``thinking_kwargs`` …): the fork/background-review call sites build the
    # model BEFORE their patched run seam, so a zero-arg lambda would make them
    # raise TypeError in every test this stub module is collected into.
    setattr(models_pkg, "build_main_llm", lambda *a, **kw: None)
    setattr(models_pkg, "build_auxiliary_llm", lambda *a, **kw: None)

    setattr(
        sys.modules["agent.checkpointer"],
        "build_async_sqlite_checkpointer",
        AsyncMock(return_value=stdlib_types.SimpleNamespace(setup=AsyncMock())),
    )
    setattr(sys.modules["agent"], "checkpointer", sys.modules["agent.checkpointer"])

    # ``agent.middlewares`` re-exports resolve to the REAL classes through the
    # stub's __getattr__ mapping (_MIDDLEWARE_EXPORTS) — never to no-op lambdas.
    setattr(sys.modules["agent"], "middlewares", sys.modules["agent.middlewares"])

    setattr(sys.modules["agent.core"], "StateSchema", dict)

    # `agent.tools.subagent.delegate` imports `scan_skills` /
    # `get_skills_text` from `skills.loader` at call time. When nothing has
    # loaded the real loader yet (tests/agent/tools/subagent solo), inject a
    # stub `skills.loader` module exposing configurable, deterministic functions
    # so the import chain resolves and tests can assert on injection
    # behavior. If the REAL `skills.loader` is already in sys.modules
    # (full-suite collection imports it via other mirrored suites such as
    # tests/agent/tools/skill_tools before this conftest loads), leave it untouched:
    # call-time imports
    # (skill_list.py:42) must resolve the real module so test monkeypatches
    # stay visible, and unconditionally swapping it here is exactly what
    # leaked the stub's fixed skill list across suites.
    if "skills.loader" not in sys.modules:
        _skills_loader = stdlib_types.ModuleType("skills.loader")

        # Scope data mirrors the real frontmatter: clawhub/skill_creator are
        # `scope: main_only`, so delegate scope-validation drops them for
        # subagent callers (replaces the old hardcoded _AUTH_SKILLS mechanism).
        _SKILL_SCOPES = {  # noqa: N806
            "web_search": "all",
            "code_interpreter": "all",
            "skill_creator": "main_only",
            "clawhub": "main_only",
        }

        def _scan_skills_stub(use_cache: bool = True) -> list[dict]:
            return [
                {"name": "web_search", "scope": "all"},
                {"name": "code_interpreter", "scope": "all"},
                {"name": "skill_creator", "scope": "main_only"},
                {"name": "clawhub", "scope": "main_only"},
            ]

        def _get_skills_text_stub(
            selected_skill_names: list[str] | None = None,
            *,
            caller_scope: str = "main",
        ) -> str:
            if not selected_skill_names:
                return ""
            names = [
                n
                for n in sorted(selected_skill_names)
                if not (caller_scope == "subagent" and _SKILL_SCOPES.get(n) == "main_only")
            ]
            return "<skills>\n" + "\n".join(f'  <skill name="{n}"/>' for n in names) + "\n</skills>"

        setattr(_skills_loader, "scan_skills", _scan_skills_stub)
        setattr(_skills_loader, "get_skills_text", _get_skills_text_stub)

        # server/trigger/http/skills.py additionally imports `parse_frontmatter`
        # from skills.loader — bind the real implementation (pure text parsing
        # with only stdlib/yaml/config imports).
        _loader_spec = importlib.util.spec_from_file_location(
            "_skills_loader_real", _ROOT / "skills" / "loader.py"
        )
        if _loader_spec is None or _loader_spec.loader is None:
            raise RuntimeError("cannot load skills/loader.py: spec unavailable")
        _real_loader = importlib.util.module_from_spec(_loader_spec)
        _loader_spec.loader.exec_module(_real_loader)
        setattr(_skills_loader, "parse_frontmatter", _real_loader.parse_frontmatter)
        # `skill_view` imports pip_skill_dirs from the loader (pip-provided
        # skills discovery); keep the stub's surface aligned with the real one.
        setattr(_skills_loader, "pip_skill_dirs", _real_loader.pip_skill_dirs)
        # workspace/prompt_builder.py imports `REQUIRED_SKILLS` from the same
        # module. It is a static frozenset, so bind the real value: a later
        # suite in the same process must not see a partial stub.
        setattr(_skills_loader, "REQUIRED_SKILLS", _real_loader.REQUIRED_SKILLS)

        sys.modules["skills.loader"] = _skills_loader

    importlib.import_module("agent.tools.subagent")

    _SUBMODULE_LOADED = True


_setup_subagent_alias()


# Hermetic stand-ins that would break the REAL spawn chain (llm_e2e tests):
#   * ``agent.checkpointer`` — ``spawn/core.py::_build_child_agent`` hands the
#     factory's result to LangGraph ``create_agent``, which type-checks it
#     against ``BaseCheckpointSaver`` and rejects the ``SimpleNamespace``
#     stand-in with "Invalid checkpointer provided".
#   * ``models`` — the ``build_main_llm`` / ``build_auxiliary_llm`` no-op
#     lambdas would give the child agent a ``None`` model (crash at invoke).
#   * ``pub.func`` — the ``build_agent_config`` stand-in returns ``{}``, so the
#     real checkpointer gets no ``configurable.thread_id`` (KeyError at invoke).
#   * ``agent.core`` — its stand-in state schema is plain ``dict``, dropping the
#     ``session_id`` channel every middleware requires from agent state.
# llm_e2e-marked tests execute the real spawn → child-agent → LLM path, so for
# the duration of such a test these modules are dropped from ``sys.modules``;
# the call-time imports inside ``spawn/core.py`` then load the real packages,
# exactly like production. Everything else stays stubbed and the stand-ins are
# restored at teardown, so the hermetic suites are untouched.
_E2E_REAL_MODULES: tuple[str, ...] = (
    "agent.checkpointer",
    "agent.core",
    "models",
    "pub.func",
)


@pytest.fixture(autouse=True)
def _real_dependencies_for_llm_e2e(request: pytest.FixtureRequest):
    """Swap the checkpointer/LLM stubs for the real modules under llm_e2e."""
    if request.node.get_closest_marker("llm_e2e") is None:
        yield
        return
    saved = {name: sys.modules.pop(name) for name in _E2E_REAL_MODULES if name in sys.modules}
    try:
        yield
    finally:
        sys.modules.update(saved)
        # Importing the real ``agent.checkpointer`` re-binds it as an attribute
        # of the stubbed ``agent`` package; point that back at the stand-in so
        # ``from agent import checkpointer`` keeps behaving for hermetic tests.
        agent_pkg = sys.modules.get("agent")
        checkpointer_stub = saved.get("agent.checkpointer")
        if agent_pkg is not None and checkpointer_stub is not None:
            setattr(agent_pkg, "checkpointer", checkpointer_stub)


@pytest.fixture(autouse=True)
def _stub_lt5_memory_backflow(monkeypatch):
    """Keep this suite off the developer's real SQLite memory store.

    A non-empty completion drain reloads the shared ``MemoryStore`` rows. The
    queue/drain tests here exercise carrier plumbing, not memory I/O; the
    backflow's own coverage lives in
    ``tests/agent/middlewares/test_lt5_memory_backflow.py``.
    """
    from agent.middlewares.subagent_completion_drain import core as drain_mod

    monkeypatch.setattr(drain_mod, "_backflow_shared_memory", lambda: None)
