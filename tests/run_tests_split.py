#!/usr/bin/env python3
"""Process-isolated test runner: executes the pytest suite as five separate OS
processes so import-time ``sys.modules`` mutations can never leak across suites.

Why this exists
---------------
``tests/agent/tools/subagent/conftest.py`` installs stub callables into
process-global ``sys.modules`` at conftest import time. Under a single-process
full-suite run, pytest imports *all* conftests and test modules during
collection, before any test executes — so that pollution is live for every
test in the process, regardless of directory. Running the subagent
tree in a different process from the other test groups makes cross-suite
pollution structurally impossible.

Groups
------
  A1  marker: unit, deselect: everything outside tests/agent/tools/ (parallel with A2)
  A2  marker: unit, deselect: tests/agent/tools/ (parallel with A1)
  B1  marker: integration                          (parallel with B2)
  B2  marker: module or system                     (parallel with B1)
  C   marker: regression                           (serial — perf guards need
                                                    an uncontended host)

A1/A2 touch disjoint directories (their conftests cannot collide) and B1/B2
are disjoint marker expressions (no file carries both integration and
module/system), so each pair is safe to overlap. The two batches themselves
run one after another, and C runs alone: this keeps CPU/LLM contention bounded
while giving roughly 2x over the old three-sequential-group layout.

Every group is bounded
-----------------------
Streaming a child's pipe and waiting for EOF is not enough to know a group is
done: a grandchild that inherited stdout (a test that leaked ``sh -c sleep …``)
keeps the write end open after pytest exited, and the runner then blocks on a
pipe nothing will close. Each group therefore runs in its own session, its
output is drained by a daemon reader, and the group is considered finished when
the *process* exits — a still-open pipe is treated as a leaked process and the
leftover session is killed. Two budgets back that up: no output for
``GROUP_IDLE_TIMEOUT_SECONDS`` and a total of ``GROUP_TOTAL_TIMEOUT_SECONDS``
both abort the group with a stack dump (SIGABRT + faulthandler) instead of
burning the CI job's whole budget on a silent stall. In a parallel batch the
budgets are enforced per group, independently.

Usage
-----
    uv run python tests/run_tests_split.py
    uv run python tests/run_tests_split.py --with-llm-e2e
    uv run python tests/run_tests_split.py -- -k spawn -q

Exit codes: 0 = all groups passed; 1 = at least one group failed.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO, cast

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class GroupSpec:
    """One pytest process: a marker expression plus node-id deselects."""

    name: str
    desc: str
    marker: str
    #: Node-id prefixes passed to pytest as ``--deselect=<p>``.
    deselect: tuple[str, ...] = ()


def _deselect_except_agent_tools() -> tuple[str, ...]:
    """Node-id prefixes selecting only ``tests/agent/tools/`` within the A group.

    Deselect (not ``--ignore`` / a subpath argument) is deliberate: pytest must
    collect the WHOLE ``tests/`` tree in the original order so conftests load
    identically to the baseline. Running ``pytest tests/agent/tools`` directly
    loads ``tests/agent/tools/subagent/conftest.py`` too early and its
    ``sys.modules`` stub breaks ``from agent import built_agent`` during
    collection; ``--deselect`` prunes selection without touching conftest
    loading. Derived from the filesystem so new directories are covered too.
    """
    root = REPO_ROOT / "tests"
    out: list[str] = []
    for child in sorted(root.iterdir()):
        name = child.name
        if name == "agent":
            for sub in sorted((root / "agent").iterdir()):
                sub_name = sub.name
                if sub_name != "tools" and not sub_name.startswith("_"):
                    out.append(f"tests/agent/{sub_name}")
            continue
        if name.startswith("_"):
            continue
        if child.is_file() and not name.startswith("test_"):
            continue
        # tests/full is a real-LLM tree, handled by --ignore / --with-llm-e2e.
        if name != "full":
            out.append(f"tests/{name}")
    return tuple(out)


# Grouping is BY MARKER plus PATH, not by directory alone — test files mirror
# the source tree (tests/agent/..., tests/server/...) and carry a module-level
# pytestmark. A1 + A2 partition the old group A; B1 + B2 partition the old
# group B; C is unchanged. Overlapping markers (e.g. module+regression) keep
# belonging to both groups exactly as before.
GROUPS: tuple[GroupSpec, ...] = (
    GroupSpec("A1", "unit / agent/tools", "unit", _deselect_except_agent_tools()),
    GroupSpec("A2", "unit / other", "unit", ("tests/agent/tools",)),
    GroupSpec("B1", "integration", "integration"),
    GroupSpec("B2", "module + system", "module or system"),
    GroupSpec("C", "regression", "regression"),
)

# Groups named in each tuple start together and run concurrently; every group
# not named here runs serially in declaration order. The tuples themselves are
# ordered and non-overlapping.
PARALLEL_BATCHES: tuple[tuple[str, ...], ...] = (("A1", "A2"), ("B1", "B2"))

# pytest exit codes (see `pytest --help` / _pytest.main.ExitCode)
RC_NAMES: dict[int, str] = {
    0: "all tests passed",
    1: "tests failed",
    2: "interrupted by user",
    3: "internal error",
    4: "pytest usage error",
    5: "no tests collected",
    -9: "killed by the runner (stalled or over budget — see the group's abort dump above)",
    -6: "aborted (SIGABRT stack dump from the runner's stall detection)",
}

#: A group that prints nothing for this long is hung. 600 s (not 300) because
#: the docs-parity calibration test walks the whole checkout — including
#: ``client/node_modules`` and ``.venv`` — and one quiet test can legitimately
#: take minutes on a cold/loaded host. Hermetic mode only; llm_e2e mode uses
#: the larger LLM_E2E_* budgets below.
GROUP_IDLE_TIMEOUT_SECONDS = 600.0

#: Hard wall clock per group. The unit group runs ~10 min on this host and the
#: budget exists so a pathological group fails the job with a summary instead
#: of hitting the job's own (much longer) timeout with no diagnostics.
GROUP_TOTAL_TIMEOUT_SECONDS = 1800.0

#: llm_e2e mode budgets: a single real-LLM test can stream quietly for many
#: minutes (per-test pytest-timeout caps reach 1500s in tests/full), and the
#: one group that collects (integration+module+system) legitimately runs for
#: hours. An idle budget below the largest per-test timeout would abort a
#: healthy run mid-test.
LLM_E2E_IDLE_TIMEOUT_SECONDS = 1800.0
LLM_E2E_TOTAL_TIMEOUT_SECONDS = 7200.0


def group_budgets(with_llm_e2e: bool) -> tuple[float, float]:
    """(idle, total) wall-clock budgets for one group, by mode."""
    if with_llm_e2e:
        return LLM_E2E_IDLE_TIMEOUT_SECONDS, LLM_E2E_TOTAL_TIMEOUT_SECONDS
    return GROUP_IDLE_TIMEOUT_SECONDS, GROUP_TOTAL_TIMEOUT_SECONDS


#: Grace for draining an exited child's buffered output before a still-open pipe
#: is declared leaked and its session killed.
_EXIT_DRAIN_GRACE_SECONDS = 5.0

#: Process groups of every live child. A cancelled CI job (SIGTERM) has to take
#: *all* running groups down with the runner: each child owns its own session,
#: so it would otherwise outlive the runner and keep writing to a pipe nobody
#: reads. Guarded by a lock because output pumps run in daemon threads and the
#: signal handler may fire at any time.
_ACTIVE_PGIDS: set[int] = set()
_ACTIVE_PGIDS_LOCK = threading.Lock()


def _on_terminate(signum: int, _frame: object) -> None:  # pragma: no cover - signal path
    with _ACTIVE_PGIDS_LOCK:
        pgids = tuple(_ACTIVE_PGIDS)
    for pgid in pgids:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
    raise SystemExit(128 + signum)


@dataclass(frozen=True)
class RunnerOptions:
    """Typed view of the runner's own flags."""

    with_llm_e2e: bool


def parse_args() -> tuple[RunnerOptions, list[str]]:
    """Parse runner flags; anything after ``--`` is forwarded verbatim to pytest."""
    argv: list[str] = sys.argv[1:]
    passthrough: list[str] = []
    if "--" in argv:
        split = argv.index("--")
        passthrough = argv[split + 1 :]
        argv = argv[:split]

    parser = argparse.ArgumentParser(
        description=(
            "Run the test suite in five isolated pytest processes "
            "(unit/agent-tools | unit/other | integration | module+system | "
            "regression) so import-time sys.modules stubs cannot leak across "
            "suites. A1||A2 and B1||B2 run in parallel; C runs serially."
        ),
        epilog="Extra args after '--' are forwarded to pytest, e.g. -- -k spawn -q",
    )
    _llm_flag = parser.add_argument(
        "--with-llm-e2e",
        action="store_true",
        help=(
            "Run ONLY the real-LLM e2e tests (`-m llm_e2e`, dedicated-job mode) "
            "instead of the default hermetic selection (`-m 'not llm_e2e'`). "
            "Those tests hit real LLM APIs, cost tokens and carry 300s "
            "pytest-timeout budgets."
        ),
    )
    ns = parser.parse_args(argv)
    options = RunnerOptions(with_llm_e2e=cast("bool", ns.with_llm_e2e))
    return options, passthrough


def build_group_cmd(
    group_expr: str,
    with_llm_e2e: bool,
    passthrough: list[str],
    *,
    deselect: tuple[str, ...] = (),
) -> list[str]:
    """Build the pytest command line for one group."""
    cmd: list[str] = [sys.executable, "-m", "pytest", "tests/", "-q"]
    if not with_llm_e2e:
        # Hermetic gate only: tests/full is real-LLM e2e and stays out of it
        # entirely. The --with-llm-e2e mode (the llm-e2e workflow's dedicated
        # job) MUST be able to reach it — an unconditional ignore there made
        # the manual gate structurally unable to run those 52 cases.
        cmd += ["--ignore=tests/full"]
    # Selection-without-pruning: keep the full-tree conftest import order.
    for node_id in deselect:
        cmd += [f"--deselect={node_id}"]
    # Marker selection. The group expression is composed with the llm_e2e
    # policy on the CLI (after pyproject addopts) so the script stays
    # self-contained: the last -m wins over ini addopts.
    llm = "llm_e2e" if with_llm_e2e else "not llm_e2e"
    cmd += ["-m", f"({group_expr}) and {llm}"]
    cmd += passthrough
    return cmd


def child_env() -> dict[str, str]:
    """Environment for child pytest processes.

    PYTHONIOENCODING=utf-8: on Windows the console codepage is often GBK/cp936;
    forcing UTF-8 keeps pytest output intact, and our capture decodes with
    errors="replace" so stray bytes can never crash the runner.

    PYTHONUNBUFFERED=1: pytest's ``-q`` progress goes through a PIPE, so a
    block-buffered stdout delivered the whole suite's dots in a few large
    chunks. A legitimate ~7-minute group then tripped the 300 s idle watchdog
    even though it was making progress. Unbuffered output keeps the watchdog
    measuring real silence.
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    # Defense-in-depth: hermetic runs must never spawn the SkillSpector CLI
    # (~120s subprocess) nor its LLM API round-trip. The historical trigger —
    # agent.core import-time build_skills_snapshot -> _scan_builtin_skills ->
    # scan_skill once per process during collection — is gone (moved into the
    # explicit agent.core.init()), but any residual
    # snapshot/scanner path stays fire-and-forget log-only and no test
    # asserts it; scanner unit tests patch module attributes and are immune
    # (see tests/server/service/test_skill_scanner.py autouse fixture).
    env["SKILL_SCANNER_ENABLED"] = "0"
    return env


class _OutputPump:
    """Forward a child's merged output, remembering when it last arrived.

    Runs in a daemon thread because the pipe's EOF is NOT a reliable
    "group done" signal — see the module docstring. ``prefix`` is set only for
    parallel batches so two interleaved streams stay attributable; a single
    group is forwarded byte-for-byte as before.
    """

    def __init__(self, stdout: TextIO, prefix: str | None = None) -> None:
        self._stdout = stdout
        self._sink: TextIO = sys.stdout
        self._prefix = prefix
        self.last_output = time.monotonic()
        self._thread = threading.Thread(target=self._pump, name="group-output", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _pump(self) -> None:
        try:
            for line in self._stdout:
                self.last_output = time.monotonic()
                self._sink.write(f"{self._prefix}{line}" if self._prefix else line)
                self._sink.flush()
        except (OSError, ValueError):
            # The pipe was closed under us (session killed, or the runner gave
            # up on a wedged holder). Nothing left to read.
            return

    def join(self, timeout: float) -> bool:
        """Wait for the pipe to reach EOF. True when the reader finished."""
        self._thread.join(timeout=timeout)
        return not self._thread.is_alive()


def _signal_group(proc: subprocess.Popen[str], pgid: int | None, sig: int) -> None:
    """Signal the child and everything it spawned.

    ``pgid`` is read at spawn time on purpose: once the direct child has exited
    and been reaped, ``os.getpgid(proc.pid)`` fails, and a group kill built on
    it would silently miss the leaked grandchild — the exact process that holds
    the pipe. The group itself survives as long as any member does.
    """
    if pgid is not None and pgid != os.getpgid(0):
        try:
            os.killpg(pgid, sig)
            return
        except OSError:
            pass
    try:
        proc.send_signal(sig)
    except (OSError, ValueError):
        pass


def _abort_group(proc: subprocess.Popen[str], pgid: int | None, reason: str) -> None:
    """Dump every thread stack in the child, then kill its session.

    SIGABRT reaches pytest's faulthandler (the plugin enables it), so the CI
    log carries *where* the group was stuck instead of only that it was.
    """
    print(
        f"\n{'!' * 70}\nGROUP ABORT: {reason}\n"
        "Sending SIGABRT for a full stack dump, then SIGKILL.\n"
        f"{'!' * 70}",
        flush=True,
    )
    _signal_group(proc, pgid, signal.SIGABRT)
    time.sleep(2.0)  # let the dump stream through before the kill
    _signal_group(proc, pgid, signal.SIGKILL)


@dataclass
class _ChildState:
    """Live state for one pytest child in a (possibly parallel) batch."""

    proc: subprocess.Popen[str]
    pgid: int | None
    pump: _OutputPump
    start: float
    label: str
    rc: int | None = None
    end: float | None = None
    aborted_at: float | None = None


def _run_group_processes(
    cmds: list[list[str]],
    with_llm_e2e: bool = False,
    labels: list[str] | None = None,
) -> list[tuple[int, float]]:
    """Run one or more pytest commands concurrently, bounded and session-isolated.

    Budgets are read from the module constants THROUGH ``group_budgets`` at
    call time (not captured here), so tests can monkeypatch the constants.

    Returns ``(exit_code, elapsed_seconds)`` per command, in input order.
    A single command keeps the original (unprefixed) streaming behaviour.
    """
    idle_timeout, total_timeout = group_budgets(with_llm_e2e)
    labels = labels or [f"group {i + 1}" for i in range(len(cmds))]
    parallel = len(cmds) > 1
    states: list[_ChildState] = []

    try:
        for cmd, label in zip(cmds, labels):
            proc: subprocess.Popen[str] = subprocess.Popen(
                cmd,
                cwd=REPO_ROOT,
                env=child_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                # Its own session: the runner can reap pytest and every process
                # a test leaked with a single killpg, so no group can outlive
                # this script — even while its siblings are still running.
                start_new_session=(os.name == "posix"),
            )
            # The group id while the leader is alive: with start_new_session
            # this IS the child's pid, but reading it now keeps the fallback
            # honest if the platform ignored the flag. Recorded here because
            # it is unobtainable once the child has exited and been reaped.
            pgid: int | None = None
            if os.name == "posix":
                try:
                    pgid = os.getpgid(proc.pid)
                except OSError:
                    pgid = None

            stdout = cast("TextIO | None", proc.stdout)
            assert stdout is not None
            pump = _OutputPump(stdout, prefix=(f"[{label}] " if parallel else None))
            pump.start()
            with _ACTIVE_PGIDS_LOCK:
                if pgid is not None:
                    _ACTIVE_PGIDS.add(pgid)
            states.append(
                _ChildState(proc=proc, pgid=pgid, pump=pump, start=time.monotonic(), label=label)
            )
    except BaseException:
        # A spawn failure must not leave already-started siblings orphaned.
        for s in states:
            _signal_group(s.proc, s.pgid, signal.SIGKILL)
        with _ACTIVE_PGIDS_LOCK:
            _ACTIVE_PGIDS.clear()
        raise

    try:
        while True:
            now = time.monotonic()
            pending = [s for s in states if s.rc is None]
            if not pending:
                break
            for s in pending:
                rc = s.proc.poll()
                if rc is not None:
                    s.rc = rc
                    s.end = now
                    with _ACTIVE_PGIDS_LOCK:
                        if s.pgid is not None:
                            _ACTIVE_PGIDS.discard(s.pgid)
                    continue
                if s.aborted_at is not None:
                    # _abort_group already sent SIGABRT (stack dump) + SIGKILL
                    # and slept 2s; force one more kill if something survived.
                    if now - s.aborted_at > 5.0:
                        _signal_group(s.proc, s.pgid, signal.SIGKILL)
                        s.rc = -9
                        s.end = now
                    continue
                reason: str | None = None
                if now - s.pump.last_output > idle_timeout:
                    reason = f"no output for {idle_timeout:.0f}s"
                elif now - s.start > total_timeout:
                    reason = f"total budget {total_timeout:.0f}s exceeded"
                if reason is not None:
                    s.aborted_at = now
                    _abort_group(
                        s.proc,
                        s.pgid,
                        f"[{s.label}] {reason}" if parallel else reason,
                    )
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\ninterrupted — killing the groups' sessions", flush=True)
        for s in states:
            _signal_group(s.proc, s.pgid, signal.SIGKILL)
        raise
    finally:
        with _ACTIVE_PGIDS_LOCK:
            _ACTIVE_PGIDS.clear()

    # Aborted children may still be dying; bound the wait, never block.
    for s in states:
        if s.rc is None:
            try:
                rc = s.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                rc = -9
            s.rc = rc
            s.end = time.monotonic()

    for s in states:
        if not s.pump.join(timeout=_EXIT_DRAIN_GRACE_SECONDS):
            # The child is gone but its stdout is still open: something it
            # spawned inherited the pipe. Not a reason to wait — reap the
            # session.
            label = f" [{s.label}]" if parallel else ""
            print(
                f"\n{'!' * 70}\nGROUP NOTE{label}: the child exited but a leaked process "
                "still holds its output pipe; killing the leftover session.\n" + "!" * 70,
                flush=True,
            )
            _signal_group(s.proc, s.pgid, signal.SIGKILL)
            _ = s.pump.join(timeout=_EXIT_DRAIN_GRACE_SECONDS)

    # Deliberately NOT closing the pipe: the daemon pump may still hold its
    # read lock, and close() would then block on a holder that SIGKILL cannot
    # reach (uninterruptible I/O) — the very hang this function exists to
    # prevent. The fd dies with the runner.
    return [(cast("int", s.rc), cast("float", s.end) - s.start) for s in states]


def _run_group_process(cmd: list[str], with_llm_e2e: bool = False) -> int:
    """Backwards-compatible single-group entry point (used by unit tests)."""
    return _run_group_processes([cmd], with_llm_e2e)[0][0]


def run_group(
    name: str,
    desc: str,
    expr: str,
    with_llm_e2e: bool,
    passthrough: list[str],
    *,
    deselect: tuple[str, ...] = (),
) -> tuple[int, float]:
    """Run one group as a subprocess, streaming its output live.

    Returns (exit_code, elapsed_seconds).
    """
    cmd = build_group_cmd(expr, with_llm_e2e, passthrough, deselect=deselect)
    print(f"\n{'=' * 70}\nGROUP {name}: {desc}\n  $ {' '.join(cmd)}\n{'=' * 70}", flush=True)

    rc, elapsed = _run_group_processes([cmd], with_llm_e2e, [name])[0]
    return rc, elapsed


def run_group_batch(
    specs: list[GroupSpec],
    with_llm_e2e: bool,
    passthrough: list[str],
) -> list[tuple[int, float]]:
    """Start a batch of groups together; each keeps its own session and budgets."""
    cmds = [
        build_group_cmd(s.marker, with_llm_e2e, passthrough, deselect=s.deselect) for s in specs
    ]
    for spec, cmd in zip(specs, cmds):
        print(
            f"\n{'=' * 70}\nGROUP {spec.name}: {spec.desc} (parallel batch)\n"
            f"  $ {' '.join(cmd)}\n{'=' * 70}",
            flush=True,
        )
    return _run_group_processes(cmds, with_llm_e2e, [s.name for s in specs])


def main() -> int:
    options, passthrough = parse_args()

    # A cancelled job / `timeout` must not orphan a running group: SIGTERM
    # takes every live session down with the runner (SIGINT already surfaces
    # as KeyboardInterrupt inside the group loop).
    try:
        _ = signal.signal(signal.SIGTERM, _on_terminate)
    except (ValueError, OSError):  # pragma: no cover - non-main thread / platform
        pass

    # The runner's own stdout must survive GBK consoles / redirection too
    # (children get PYTHONIOENCODING=utf-8 via child_env()).
    import io

    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            _ = stream.reconfigure(encoding="utf-8", errors="replace")

    print("Process-isolated test runner (5 processes: A1||A2, B1||B2, then C)")
    print(f"  repo root : {REPO_ROOT}")
    print(
        f"  llm_e2e   : {'SELECTED ONLY (dedicated job)' if options.with_llm_e2e else 'DESELECTED (default)'}"
    )
    if passthrough:
        print(f"  passthrough: {passthrough}")

    specs_by_name = {g.name: g for g in GROUPS}
    results: dict[str, tuple[str, int, float]] = {}
    i = 0
    while i < len(GROUPS):
        spec = GROUPS[i]
        batch = next((b for b in PARALLEL_BATCHES if b[0] == spec.name), None)
        if batch is not None:
            batch_specs = [specs_by_name[name] for name in batch]
            pairs = run_group_batch(batch_specs, options.with_llm_e2e, passthrough)
            for group_spec, (rc, elapsed) in zip(batch_specs, pairs):
                results[group_spec.name] = (group_spec.desc, rc, elapsed)
            i += len(batch)
        else:
            rc, elapsed = run_group(
                spec.name,
                spec.desc,
                spec.marker,
                options.with_llm_e2e,
                passthrough,
                deselect=spec.deselect,
            )
            results[spec.name] = (spec.desc, rc, elapsed)
            i += 1

    print(f"\n{'=' * 70}\nPER-GROUP SUMMARY\n{'=' * 70}")
    any_failed = False
    for spec in GROUPS:
        desc, rc, elapsed = results[spec.name]
        if rc == 0:
            status = "PASS"
        elif rc == 5:
            # Nothing collected (e.g. group A under --with-llm-e2e has no
            # llm_e2e-marked tests). Not a failure, but flagged loudly.
            status = "PASS (no tests collected)"
        else:
            status = "FAIL"
            any_failed = True
        print(
            f"  GROUP {spec.name} ({desc}): {status}  [rc={rc} {RC_NAMES.get(rc, '?')}, {elapsed:.1f}s]"
        )

    print("=" * 70)
    verdict = "FAIL - see failing group output above" if any_failed else "PASS - all groups green"
    print(f"FINAL VERDICT: {verdict}")
    return 1 if any_failed else 0


if __name__ == "__main__":
    exit_code = main()
    raise SystemExit(exit_code)
