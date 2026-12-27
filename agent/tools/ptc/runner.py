"""PTC execution orchestration.

:func:`run_ptc` wires the pieces together: start the loopback RPC server,
generate the ``sherry_tools.py`` stub, write a wrapper script that executes the
model-authored code under restricted builtins, spawn the child process with a
scrubbed environment, then capture and truncate its output.

Safety invariants:

- The child gets ``env=scrub_env()`` (no ``*_KEY`` / ``*_TOKEN`` / secrets) plus
  only ``PYTHONPATH=<tmpdir>`` and a one-time RPC token. The token is generated
  per run (``secrets.token_urlsafe``), lives only in memory, and is passed to
  the child through the ``SHERRY_PTC_RPC_TOKEN`` environment variable — never
  written to ``sherry_tools.py`` or any other file.
- The child starts in its own process group; on timeout the whole group is
  SIGKILLed, so no orphan process (or grandchild) survives.
- stdout/stderr are truncated to the configured byte caps.
- The child argv is wrapped by the OS-native sandbox backend (the same
  ``pub_base/sandbox.py`` backends ``terminal`` and ``python_repl`` use) when a
  backend is available: ``required`` unavailable ⇒ the run is refused
  (fail-closed); ``auto`` unavailable ⇒ one loguru warning then an unsandboxed
  degrade; ``off`` ⇒ no wrap.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess  # noqa: S404 - intentional isolated child spawn
import sys
import tempfile
import threading
from typing import Any

from loguru import logger

from config.path import ROOT_DIR, TEMP_DIR
from agent.tools.pub_base.env_scrub import scrub_env
from agent.tools.pub_base.process_reap import kill_process_tree, reap_process
from agent.tools.pub_base.safe_exec import validate_restricted_code
from agent.tools.pub_base.sandbox import (
    SandboxPolicy,
    get_backend,
    protected_subpaths_for,
    read_policy,
    wrap_backend,
)
from agent.tools.pub_base.stdout_fd import discard_stdout_tmp, open_stdout_tmp

from .builtins import render_allowed_modules, render_restricted_builtins
from .rpc_server import PtcRpcServer
from .stub_generator import PTC_RPC_TOKEN_ENV, generate_stub, tool_specs_from_base_tools

#: Prefix for the per-call temporary directory (also used by orphan checks).
PTC_TMP_PREFIX = "sherry_ptc_"

#: The per-call scripts live under the process TEMP_DIR, which the sandbox
#: backends always bind writable. The OS /tmp is masked by bwrap's
#: ``--tmpfs /tmp``, so a script written there is invisible inside the sandbox
#: ("can't open file '/tmp/sherry_ptc_.../script.py'").
_PTC_TMP_ROOT = Path(TEMP_DIR)

#: Temp-file prefix for the child's stdout/stderr envelopes (the shared sweep contract).
_PTC_TMP_PREFIX = ".sherry-tmp-ptc-"


class PtcSandboxUnavailableError(RuntimeError):
    """``SANDBOX_POLICY=required`` and no OS backend: refuse the run."""


def _resolve_sandboxed_argv(
    argv: list[str],
    env: dict[str, str],
    writable_roots: list[Path],
    *,
    allow_network: bool = False,
    operator_in_scope: bool = False,
) -> tuple[list[str], dict[str, str]]:
    """Wrap ``argv`` with the OS-native backend per the ``SANDBOX_POLICY`` mapping.

    PTC never runs in the main session and exposes no ``sandbox`` bypass flag,
    so it always requests sandboxing — identical to a ``sandbox=True`` call:

    - ``off`` → no wrap, backend never probed.
    - ``auto`` → a usable backend wraps the argv; an unavailable one RAISES:
      PTC has no HITL middleware, so the AUTO degrade would silently fall back
      to the restricted-builtins/AST layer alone. The operator's explicit
      ``off`` is the escape hatch.
    - ``required`` → a usable backend wraps the argv; an unavailable one raises
      :class:`PtcSandboxUnavailableError` so the run is refused (fail-closed).
    """
    policy = read_policy()
    if policy is SandboxPolicy.OFF:
        return argv, env
    try:
        backend = get_backend(policy)
    except RuntimeError as exc:
        raise PtcSandboxUnavailableError(
            "execute_code refused: SANDBOX_POLICY=required but no OS sandbox backend is "
            f"available ({exc}). Install bubblewrap (Linux) or use macOS Seatbelt, or set "
            "SANDBOX_POLICY=off as a deliberate operator choice."
        ) from exc
    if backend is None:
        if operator_in_scope:
            # The child of a FULL-ACCESS session inherits the operator's
            # explicit unrestricted choice (same rule as ``sandbox_guard``).
            logger.info(
                "execute_code: sandbox unavailable (policy=auto) — running unsandboxed "
                "under the session's full-access mode"
            )
            return argv, env
        raise PtcSandboxUnavailableError(
            "execute_code refused: SANDBOX_POLICY=auto and no OS sandbox backend is "
            "available on this host. PTC has no operator approval path, so it will not run "
            "unsandboxed; install bubblewrap (Linux) / use macOS Seatbelt, or set "
            "SANDBOX_POLICY=off as a deliberate operator choice."
        )
    try:
        root = writable_roots[0] if writable_roots else Path(ROOT_DIR)
        read_only = protected_subpaths_for(root)
    except ValueError as exc:
        raise PtcSandboxUnavailableError(str(exc)) from exc
    return wrap_backend(
        backend,
        argv,
        env,
        writable_roots,
        allow_network=allow_network,
        read_only_subpaths=read_only,
    )


_SCRIPT_TEMPLATE = """\
import json
import sys
import traceback
from io import StringIO

_real_stdout = sys.stdout
_real_stderr = sys.stderr

import builtins as _builtins

_real_import = _builtins.__import__

_ALLOWED_MODULES = __ALLOWED_MODULES__


def _restricted_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = name.split(".")[0]
    if root not in _ALLOWED_MODULES:
        raise ImportError("import of %r is not allowed in PTC" % (name,))
    return _real_import(name, globals, locals, fromlist, level)


_restricted_builtins = __RESTRICTED_BUILTINS__
_restricted_builtins["__import__"] = _restricted_import

_USER_CODE = __USER_CODE__

sys.stdout = StringIO()
sys.stderr = StringIO()
_globals = {"__builtins__": _restricted_builtins, "__name__": "__main__"}
try:
    exec(compile(_USER_CODE, "<ptc>", "exec"), _globals, _globals)
    _out = sys.stdout.getvalue()
    _err = sys.stderr.getvalue()
    sys.stdout = _real_stdout
    sys.stderr = _real_stderr
    print(json.dumps({"out": _out, "err": _err, "exc": None}), file=_real_stdout, end="")
except BaseException as _e:
    _out = sys.stdout.getvalue()
    _err = sys.stderr.getvalue()
    sys.stdout = _real_stdout
    sys.stderr = _real_stderr
    print(
        json.dumps({"out": _out, "err": _err, "exc": repr(_e), "tb": traceback.format_exc()}),
        file=_real_stdout,
        end="",
    )
"""


def build_child_script(user_code: str) -> str:
    """Render the wrapper script that runs ``user_code`` under restricted builtins."""
    return (
        _SCRIPT_TEMPLATE.replace("__ALLOWED_MODULES__", render_allowed_modules())
        .replace("__RESTRICTED_BUILTINS__", render_restricted_builtins())
        .replace("__USER_CODE__", repr(user_code))
    )


def build_child_env(tmpdir: str, token: str) -> dict[str, str]:
    """Build the scrubbed child environment: stub dir on PYTHONPATH + RPC token."""
    env = scrub_env()
    env["PYTHONPATH"] = tmpdir
    env["PYTHONUNBUFFERED"] = "1"
    env[PTC_RPC_TOKEN_ENV] = token
    return env


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill the child and any grandchildren it spawned."""
    if proc.poll() is not None:
        return
    outcome = kill_process_tree(proc, grace=1.0)
    if outcome == "exited":
        return
    # ``kill_process_tree`` already falls back to reap_process on platforms
    # without killpg; this is only a final belt-and-braces direct kill.
    try:
        proc.kill()
    except OSError as exc:
        logger.debug("PTC final direct kill failed: {}", exc)


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n...[truncated {len(value) - limit} bytes]"


def _parse_envelope(stdout: str, stderr: str) -> tuple[str, str, str | None]:
    """Return ``(user_stdout, user_stderr, error_or_None)``."""
    payload: Any = None
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        payload = None
    if isinstance(payload, dict) and "out" in payload:
        out = str(payload.get("out") or "")
        err = str(payload.get("err") or "")
        exc = payload.get("exc")
        tb = payload.get("tb") or ""
        if exc:
            detail = str(tb).strip() or str(exc)
            if err.strip():
                detail = f"{detail}\n[stderr]\n{err}"
            return out, err, detail
        return out, err, None
    # No envelope (e.g. interpreter-level failure) — surface raw stderr.
    return stdout, stderr, (stderr.strip() or None)


def _result(
    status: str,
    output: str,
    error: str,
    exit_code: int,
    tool_calls: int,
    calls_log: list[dict[str, Any]] | None = None,
) -> str:
    return json.dumps(
        {
            "status": status,
            "output": output,
            "error": error,
            "exit_code": exit_code,
            "tool_calls_made": tool_calls,
            "calls_log": calls_log or [],
        },
        ensure_ascii=False,
    )


async def run_ptc(
    code: str,
    tools_map: dict[str, Any],
    session_id: str,
    config: Any,
    *,
    cwd: str | None = None,
    scope: str | None = None,
    operator_in_scope: bool = False,
) -> str:
    """Execute ``code`` in an isolated child process with RPC tool access.

    Returns a JSON string describing the outcome. ``tools_map`` maps tool name
    to a live BaseTool; ``config`` is the :data:`config.features.PTC` mapping.
    ``scope`` is the root session whose high-risk ledger the script's calls
    share; a caller holding a synthetic session key (the LDW leaf prefill)
    passes it explicitly, otherwise it resolves from the state register.
    """
    max_stdout = int(config["ptc_max_stdout_bytes"])
    max_stderr = int(config["ptc_max_stderr_bytes"])
    timeout = int(config["ptc_timeout_seconds"])

    # H4 (2026-11-09 audit): refuse class-introspection escapes BEFORE any
    # server/temp-dir/child exists. The restricted builtins close `open` and
    # most imports; the object graph would otherwise reopen both.
    try:
        validate_restricted_code(code, label="execute_code")
    except ValueError as exc:
        return _result("error", "", str(exc), -1, 0)

    loop = asyncio.get_running_loop()
    token = secrets.token_urlsafe(32)
    server = PtcRpcServer(
        tools_map,
        loop,
        int(config["ptc_max_tool_calls"]),
        session_id,
        tool_call_timeout=float(timeout),
        token=token,
        scope=scope,
    )
    host, port = server.start()

    _PTC_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix=PTC_TMP_PREFIX, dir=_PTC_TMP_ROOT)
    serve_thread = threading.Thread(target=server.serve_forever, name="ptc-rpc", daemon=True)
    proc: subprocess.Popen[bytes] | None = None
    try:
        stubs = tool_specs_from_base_tools(tools_map.values())
        with open(os.path.join(tmpdir, "sherry_tools.py"), "w", encoding="utf-8") as fh:
            fh.write(generate_stub(host, port, stubs))

        script_path = os.path.join(tmpdir, "script.py")
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(build_child_script(code))

        env = build_child_env(tmpdir, token)
        serve_thread.start()

        argv: list[str] = [sys.executable, script_path]
        try:
            # The child's write surface is its own working directory (the
            # session's project root, resolved by the tool before the call).
            # Network is kept: the child calls BACK to this process's loopback
            # RPC listener for every tool invocation.
            argv, env = _resolve_sandboxed_argv(
                argv,
                env,
                [Path(cwd or str(ROOT_DIR))],
                allow_network=True,
                operator_in_scope=operator_in_scope,
            )
        except PtcSandboxUnavailableError as exc:
            return _result("sandbox_unavailable", "", str(exc), -1, 0, server.calls_log)

        # fd-direct-write (the terminal tool's contract): the envelope and the
        # stderr fallback go to FILES, never pipes. A pipe must be drained to
        # EOF, and an unbounded post-kill ``communicate()`` hangs when the child
        # left a grandchild holding the write end (or on an unkillable IO wait);
        # ``wait()`` depends only on the direct child, and the timeout path uses
        # the bounded ``reap_process`` escalation.
        stdout_path, stdout_handle = open_stdout_tmp(session_id, prefix=_PTC_TMP_PREFIX)
        stderr_path, stderr_handle = open_stdout_tmp(session_id, prefix=_PTC_TMP_PREFIX)
        try:
            proc = subprocess.Popen(  # noqa: S603 - argv is fully controlled
                argv,
                stdout=stdout_handle,
                stderr=stderr_handle,
                env=env,
                cwd=cwd or str(ROOT_DIR),
                start_new_session=True,
            )
            stdout_handle.close()
            stderr_handle.close()

            try:
                # wait() blocks; run it off-loop so the RPC thread can still
                # dispatch tool calls onto this event loop while the child runs.
                assert proc is not None  # just spawned above
                await asyncio.to_thread(proc.wait, timeout)
            except subprocess.TimeoutExpired:
                if proc is not None:
                    _kill_process_tree(proc)
                    await asyncio.to_thread(reap_process, proc)
                return _result(
                    "timeout",
                    _truncate(
                        stdout_path.read_bytes().decode("utf-8", errors="replace"), max_stdout
                    ),
                    _truncate(
                        stderr_path.read_bytes().decode("utf-8", errors="replace"), max_stderr
                    ),
                    int(proc.returncode or -1) if proc is not None else -1,
                    server.calls_made,
                    server.calls_log,
                )
            stdout = stdout_path.read_bytes().decode("utf-8", errors="replace")
            stderr = stderr_path.read_bytes().decode("utf-8", errors="replace")
        finally:
            discard_stdout_tmp(None, stdout_path)
            discard_stdout_tmp(None, stderr_path)

        out, _err, error = _parse_envelope(stdout or "", stderr or "")
        exit_code = int(proc.returncode or 0) if proc is not None else 0
        if server.budget_exhausted:
            status = "budget_exceeded"
        elif error is not None or exit_code != 0:
            status = "error"
        else:
            status = "ok"
        return _result(
            status,
            _truncate(out, max_stdout),
            _truncate(error or "", max_stderr),
            exit_code,
            server.calls_made,
            server.calls_log,
        )
    finally:
        server.stop()
        serve_thread.join(timeout=1.0)
        shutil.rmtree(tmpdir, ignore_errors=True)
        if proc is not None and proc.poll() is None:
            logger.warning("PTC child process survived cleanup — killing")
            _kill_process_tree(proc)
