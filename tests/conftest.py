"""Shared pytest fixtures for the sherry_agent test suite.

Consolidates the former per-type-directory conftests (the pre-mirror ``unit`` and
``integration`` trees) after the mirror-structure migration: their autouse safety nets now apply
suite-wide. Markers are declared in ``pyproject.toml`` only — the hook that used to
re-register them here had drifted out of sync with that list.
"""

import asyncio
import faulthandler
import logging
import threading
from pathlib import Path

# Pin the repo-root ``scripts`` namespace package before any skill test inserts
# ``skills/builtin/core/multimodal_rag/scripts`` (which carries an ``__init__.py``)
# at ``sys.path[0]``. Without this, a full pytest collection resolves
# ``from scripts import trace_bug`` to the skill's package and errors out
# (seen in risk-coverage.yml when that gate moved onto push).
import scripts  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[1]
assert (
    scripts.__path__
    and Path(list(scripts.__path__)[0]).resolve() == (_REPO_ROOT / "scripts").resolve()
), "repo-root scripts namespace package was shadowed at conftest import"

import aiosqlite
import pytest
import tempfile
from pathlib import Path
from unittest.mock import patch

logger = logging.getLogger(__name__)

# Keep ``server.trigger.*`` test modules importable on hosts without a ``robyn``
# wheel (some Windows installs): a minimal, explicitly-marked stub lets pure
# policy/verdict tests run while pipeline tests skip per-test via
# ``robyn_test_client``. No-op when a real ``robyn`` is installed.
from tests.support.robyn_client import install_robyn_stub_if_missing  # noqa: E402

install_robyn_stub_if_missing()


@pytest.fixture(autouse=True)
def _disable_pip_skill_discovery(monkeypatch):
    """Keep the dev venv's pip-installed skills out of the test catalogue.

    The test environment may have ``cli-anything-*`` installed; without this
    every exact skill-set assertion would depend on the developer's venv.
    Tests that exercise the scan opt back in by patching ``pip_skill_dirs``.
    """
    monkeypatch.setenv("SHERRY_PIP_SKILLS", "0")


@pytest.fixture
def unit_test_config():
    """Patch ROOT_DIR and AUTO_SKILLS_DIR to temp directories for isolated tests."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        with (
            patch("config.path.ROOT_DIR", tmp_path),
            patch("config.path.SRC_DIR", tmp_path / "src"),
            patch("config.path.AUTO_SKILLS_DIR", tmp_path / "skills" / "auto"),
            patch("config.path.WORKSPACE_DIR", tmp_path / "workspace"),
            patch("config.path.TEMP_DIR", tmp_path / "temp"),
            patch("config.path.MODELS_DIR", tmp_path / "models"),
            patch("config.path.SKILLS_DIR", tmp_path / "skills"),
        ):
            yield tmp_path


@pytest.fixture(scope="session")
def _memory_test_repo(tmp_path_factory):
    """One isolated memory database per test process.

    Building the schema per test (the initial approach) added minutes to the
    8k-test unit gate; the session-scoped database is wiped between tests
    instead. Each process (``run_tests_split`` group) gets its own file.
    """
    from context_engine.store.memory_entry_repository import MemoryEntryRepository

    repo = MemoryEntryRepository(db_path=tmp_path_factory.mktemp("memory") / "memory.db")
    yield repo
    repo.close()


@pytest.fixture(autouse=True)
def _isolated_memory_repository(_memory_test_repo, monkeypatch):
    """No test reads or writes the developer's real long-term memory.

    The process-wide ``MemoryStore`` resolves its repository dynamically, so
    pointing the module attribute at the session's temp database and reloading
    the store isolates every test — including the full e2e suite, which calls
    ``agent_core.init()``. A test that needs seeded rows overrides the module
    attribute itself (its patch lands after this fixture and wins).
    """
    try:
        import agent.tools.memory as memory_module
    except Exception:  # noqa: BLE001 - unrelated suites must still run
        yield None
        return
    _memory_test_repo.delete_all()
    _memory_test_repo.clear_settings()
    monkeypatch.setattr(memory_module, "memory_entry_repo", _memory_test_repo)
    memory_module.memory_store.reset_in_memory()
    yield _memory_test_repo


@pytest.fixture(autouse=True)
def _isolated_prompt_data_provider():
    """No test may leak a registered prompt data provider into the next test."""
    from runtime import data_provider

    yield
    data_provider.clear_prompt_data_provider()


@pytest.fixture(autouse=True)
def _isolated_shadow_store(tmp_path, monkeypatch):
    """Point every test at its own shared shadow store.

    The store moved out of the project (``APP_HOME/checkpoints/store``); without
    this fixture a write-path test would snapshot into the developer's real app
    home and share refs with unrelated tests. A test that needs a different
    store patches ``store_dir`` itself (its patch lands after this one).
    """
    try:
        import agent.tools.pub_base.shadow_git as shadow_git
        from config.features import SHADOW_GIT
    except Exception:  # noqa: BLE001 - unrelated suites must still run
        yield None
        return
    monkeypatch.setitem(SHADOW_GIT, "store_dir", str(tmp_path / "shadow-store"))
    monkeypatch.setattr(shadow_git, "_dedup", set())
    monkeypatch.setattr(shadow_git, "_turn_counts", {})
    monkeypatch.setattr(shadow_git, "_floors", {})
    monkeypatch.setattr(shadow_git, "_floors_loaded", set())
    monkeypatch.setattr(shadow_git, "_frozen", set())
    monkeypatch.setattr(shadow_git, "_active_writers", {})
    yield shadow_git


@pytest.fixture(autouse=True)
def _isolated_read_license_db(tmp_path, monkeypatch):
    """No test reads or writes the developer's real read-license table.

    ``read_state`` now persists licenses in the shared registry DB. A test that
    calls ``forget_all()`` simulates a process restart — it intentionally does
    NOT delete the rows. Without per-test DB redirection, one test's license
    would make an unrelated later test's re-read return the "unchanged" stub.
    A test that needs a different DB patches ``_LICENSE_DB_PATH`` itself; its
    patch lands after this fixture and wins.
    """
    try:
        from agent.tools.pub_base import read_state
    except Exception:  # noqa: BLE001 - unrelated suites must still run
        yield None
        return

    db_path = tmp_path / "read-licenses.db"
    monkeypatch.setattr(read_state, "_LICENSE_DB_PATH", str(db_path))
    read_state.forget_all()
    initialized_key = str(db_path.resolve())
    yield read_state
    read_state.forget_all()
    read_state._initialized_paths.discard(initialized_key)


@pytest.fixture(autouse=True)
def _hermetic_sandbox_policy(request, monkeypatch):
    """Pin the sandbox policy for every test (CI parity).

    The shipped, git-tracked ``.env`` sets ``SANDBOX_POLICY=auto`` — the desktop
    release needs the degrade-with-a-warning behaviour on hosts without an OS
    sandbox backend — and this fixture pins the same value, so the suite behaves
    identically whether or not an explicit ``SANDBOX_POLICY`` reaches the process
    from the environment. Tests that assert a specific policy (the sandbox matrix,
    the REQUIRED denials) patch ``read_policy`` themselves — their patch lands
    after this fixture and wins.

    The suite also pretends a usable OS sandbox exists (``sandbox_degraded``
    False): most tests predate the sandbox-degradation approval routing and would otherwise start
    asking for an operator merely because the CI host cannot run bwrap. Tests
    that exercise the real degradation predicates opt out with
    ``@pytest.mark.real_sandbox_policy``; the marker is declared in
    ``pyproject.toml`` and skips the predicate pin while keeping the env pin.
    """
    monkeypatch.setenv("SANDBOX_POLICY", "auto")
    if request.node.get_closest_marker("real_sandbox_policy") is not None:
        return
    import agent.tools.pub_base.sandbox as sandbox

    monkeypatch.setattr(sandbox, "sandbox_degraded", lambda requested=True: False)
    monkeypatch.setattr(sandbox, "sandbox_effective", lambda requested=True: bool(requested))


@pytest.fixture(autouse=True)
def _isolated_skill_scan_cache(tmp_path):
    """Point the SkillSpector verdict cache at per-test tmp storage and freeze
    the scanner-version fingerprint.

    Freezing ``_scanner_version_fingerprint`` keeps unit tests fully hermetic
    (no real ``skillspector --version`` subprocess), makes cache keys
    deterministic, and prevents the probe from consuming patched
    ``subprocess.run`` calls that test_skill_scanner.py counts with
    ``assert_called_once``.
    """
    try:
        import server.service.skills.scanner  # noqa: F401
    except Exception:
        # PART2 §12: a broken skill_scanner import (e.g. langgraph
        # ExecutionInfo environment issues) must not crash every unit
        # test at fixture setup; degrade to no-patching so unrelated
        # tests keep running.
        logger.warning(
            "server.service.skills.scanner import failed; "
            "SkillSpector scan-cache isolation patches skipped",
            exc_info=True,
        )
        yield
        return
    with (
        patch(
            "server.service.skills.scanner._CACHE_PATH",
            tmp_path / "skills_scan_cache.json",
        ),
        patch(
            "server.service.skills.scanner._scanner_version_fingerprint",
            return_value="SkillSpector v-unit-stable",
        ),
    ):
        yield


#: Every aiosqlite Connection object this session's recorder saw, in creation
#: order — the session-end sweep re-closes them because aiosqlite starts its
#: worker THREAD only on first await: a connection created in one test and first
#: awaited in a later one is closed (as a no-op) by the wrong test's teardown and
#: would otherwise outlive the session as a live non-daemon thread.
_RECORDED_AIOSQLITE: list[aiosqlite.Connection] = []


def _close_recorded_aiosqlite_connections() -> None:
    """Close every recorded connection (idempotent — close() re-closes safely).

    ``close()`` early-returns when the connection never finished connecting, so
    a worker whose awaiting task was cancelled keeps its thread parked forever.
    ``stop()`` is the thread-stopping half of that pair and is what actually
    releases such a worker (it enqueues the sentinel the loop exits on).
    """
    while _RECORDED_AIOSQLITE:
        conn = _RECORDED_AIOSQLITE.pop()
        try:
            asyncio.run(conn.close())
        except Exception:  # noqa: BLE001 - the sweep must never mask results
            logger.debug("aiosqlite session sweep close skipped", exc_info=True)
        thread = getattr(conn, "_thread", None)
        if thread is not None and thread.is_alive():
            try:
                conn.stop()
            except Exception:  # noqa: BLE001 - same contract as above
                logger.debug("aiosqlite session sweep stop skipped", exc_info=True)


@pytest.fixture
def _close_aiosqlite_connections_at_teardown(monkeypatch):
    """Opt-in aiosqlite connection sweep for tests that intentionally spawn
    legacy code paths without their own close owner.

    This fixture is deliberately NOT autouse any more: production now owns
    every aiosqlite connection lifecycle (``ThreadSafeAsyncSqliteSaver.aclose``
    on child-checkpointer retry/final cleanup, ``hold_agent``/``release_agent``
    on checkpointer replacement, and ``try/finally: await db.close()`` on
    short-lived connections). An autouse monkeypatch around ``aiosqlite.connect``
    silently closed whatever production forgot, masking real connection leaks.
    Leaks that still occur are now surfaced by ``pytest_sessionfinish`` instead
    of being hidden; a test that knowingly uses a leaky stub can request this
    fixture explicitly.
    """
    opened: list[aiosqlite.Connection] = []
    real_connect = aiosqlite.connect

    def _recording_connect(*args, **kwargs):
        # aiosqlite.connect() returns the Connection object synchronously;
        # the connection (and its worker thread) materializes on first await.
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        _RECORDED_AIOSQLITE.append(conn)
        return conn

    monkeypatch.setattr(aiosqlite, "connect", _recording_connect)

    yield

    for conn in opened:
        try:
            # Connection.close() is idempotent (it early-returns when the
            # connection is already closed) and loop-agnostic in effect: it
            # only uses the ambient loop for its completion future, which the
            # connection's own worker thread resolves, and its finally block
            # enqueues the stop sentinel that terminates that worker.
            # asyncio.run() supplies a fresh loop because the test's
            # pytest-asyncio loop may already be closed at this point.
            asyncio.run(conn.close())
        except Exception:  # noqa: BLE001 — teardown must never mask test results
            logger.debug(
                "aiosqlite teardown close skipped (likely already closed)",
                exc_info=True,
            )


@pytest.fixture(scope="session")
def matrix_recorder():
    """One FSM coverage recorder per pytest process.

    ``tests/run_tests_split.py`` starts isolated processes, so each process
    writes its own shard at session end and the CI aggregator merges them.
    """
    from tests.support.fsm_matrix import MatrixRecorder

    recorder = MatrixRecorder()
    yield recorder
    recorder.write_shard()


def pytest_runtest_setup(item):
    """Record marker-driven coverage cells for the five-dimension ratchet gates.

    Only tests carrying a ``scenario`` / ``boundary`` / ``combination`` / ``property``
    marker are recorded; ordinary tests pay one marker lookup. Cell ids come from
    the first marker argument, metadata from its keyword arguments. Property
    tests have no marker arguments, so their cell id is derived from the node id.
    """
    from tests.support.marker_coverage import (
        BOUNDARY_RECORDER,
        COMBINATION_RECORDER,
        PROPERTY_RECORDER,
        SCENARIO_RECORDER,
        property_cell_id,
    )

    for marker_name, recorder in (
        ("scenario", SCENARIO_RECORDER),
        ("boundary", BOUNDARY_RECORDER),
        ("combination", COMBINATION_RECORDER),
    ):
        for mark in item.iter_markers(name=marker_name):
            recorder.record_from_mark(mark, item.nodeid)

    if item.get_closest_marker("property") is not None:
        PROPERTY_RECORDER.record_cell(
            property_cell_id(item.nodeid),
            item.nodeid,
            category="property",
            layer="backend",
            expected="property-based invariant holds",
        )


def _executor_worker_threads() -> set[threading.Thread]:
    """Threads owned by a ThreadPoolExecutor, which cannot hang the exit.

    Their workers are non-daemon, but ``concurrent.futures.thread`` registers a
    ``threading`` atexit handler that wakes every idle worker *before* the
    interpreter's join runs — so an idle ``asyncio_0`` worker is not a leak,
    and only genuinely abandoned threads are.
    """
    from concurrent.futures import thread as futures_thread

    queues = getattr(futures_thread, "_threads_queues", None)
    return set(queues) if queues else set()


def _stop_leaked_aiosqlite_worker(thread: threading.Thread) -> bool:
    """Stop an already-started aiosqlite worker thread via its sentinel queue.

    ``Thread.daemon`` cannot be changed once a thread has started (CPython
    raises ``RuntimeError``), so the only way a leaked aiosqlite worker stops
    hanging interpreter shutdown is to enqueue the stop sentinel its own
    ``Connection.stop()`` uses. Best-effort: unknown threads return False.
    """
    target = getattr(thread, "_target", None)
    if getattr(target, "__name__", "") != "_connection_worker_thread":
        return False
    args = getattr(thread, "_args", ())
    if not args:
        return False
    try:
        from aiosqlite.core import _STOP_RUNNING_SENTINEL

        args[0].put_nowait((None, lambda: _STOP_RUNNING_SENTINEL))
        return True
    except Exception:  # noqa: BLE001 - best-effort teardown
        logger.debug("aiosqlite survivor stop skipped", exc_info=True)
        return False


def pytest_sessionfinish(session, exitstatus) -> None:
    """No session may end with live non-daemon threads.

    CPython's exit joins every non-daemon thread before the interpreter can
    finish, so a single leaked worker turns a fully *passing* session into a
    process that prints its summary and then hangs forever — in CI that burned
    a whole 30-minute job with group A's "5269 passed" as the final log line
    (neither an aiosqlite connection nor an snkv store had been closed; see
    ``_close_aiosqlite_connections_at_teardown`` above for the per-test fix).

    Anything that still slips through is reported with its stacks, then marked
    daemon so CPython's exit join cannot hang the process. We deliberately do
    NOT call ``os._exit``: that used to bypass pytest's terminal summary,
    atexit hooks (including coverage write-out) and any later failure, and
    forced the exit code captured at sessionfinish time over the real result.
    """
    # Flush marker-driven coverage shards before the thread leak check. Failures
    # here must never change the test outcome, so each write is best-effort.
    try:
        from tests.support.marker_coverage import (
            BOUNDARY_RECORDER,
            COMBINATION_RECORDER,
            PROPERTY_RECORDER,
            SCENARIO_RECORDER,
        )

        for recorder in (
            SCENARIO_RECORDER,
            BOUNDARY_RECORDER,
            COMBINATION_RECORDER,
            PROPERTY_RECORDER,
        ):
            recorder.write_shard()
    except Exception:  # noqa: BLE001 — teardown must never mask test results
        logger.debug("marker coverage shard write skipped", exc_info=True)

    _close_recorded_aiosqlite_connections()
    executor_workers = _executor_worker_threads()
    survivors = [
        thread
        for thread in threading.enumerate()
        if thread is not threading.main_thread()
        and not thread.daemon
        and thread not in executor_workers
    ]
    if not survivors:
        return

    print(
        f"\n[tests/conftest] {len(survivors)} non-daemon thread(s) outlived the session: "
        f"{[thread.name for thread in survivors]}\n"
        "Whoever opened them must close them (production owns aiosqlite "
        "lifecycle via aclose / hold_agent / try-finally); marking them daemon "
        "so they cannot hang the process while pytest exits normally.",
        flush=True,
    )
    faulthandler.dump_traceback(all_threads=True)
    for thread in survivors:
        try:
            thread.daemon = True
        except RuntimeError:
            # Started threads reject daemon=True; stop known aiosqlite workers
            # explicitly so their non-daemon thread cannot join-hang exit.
            _stop_leaked_aiosqlite_worker(thread)
