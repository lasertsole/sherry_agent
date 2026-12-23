"""Python REPL tool with timeout and sandbox support.

Uses subprocess to run code in an isolated Python process. On timeout a
long-running script is adopted into the shared terminal background registry
(output preserved; visible through ``terminal_bg`` and the compression
reminder), while a bare sleep is killed cleanly — no thread/memory leakage.

Sandbox-hardening additions (see wiki/sandbox/README.md):

- ``sandbox`` parameter on ``_run``/``_arun``/``_run_with_timeout`` for
  server-side callers. It is NOT in the model-facing ``args_schema``
  (``PythonReplInput`` carries ``query`` only): an LLM must not be able to
  turn its own sandbox off, so the server keeps that decision.
- scope/policy guards: ``caller_scope != "main"`` + ``sandbox=False`` is
  denied outright; ``SANDBOX_POLICY=required`` + ``sandbox=False`` is denied.
- env scrub: the child process always gets ``env=scrub_env()``.
- cwd clamp: the child process always starts in ``ROOT_DIR`` (feasibility gap
  5: inheriting the server's launch directory is a defect).
- OS sandbox wrap: ``sandbox=True`` + policy != OFF + usable backend → the
  interpreter argv is wrapped via ``backend.wrap`` (list exec form); backend
  ``None`` degrades to the direct spawn (HITL-gated on the main path) with one
  loguru info line.
"""

from __future__ import annotations

from typing import Any, ClassVar

import asyncio
import ast
import sys
import os
import re
from pathlib import Path
import json
import textwrap
import subprocess
from loguru import logger
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool, ToolException
from langchain_core.tools.base import ArgsSchema
from langchain_core.callbacks import CallbackManagerForToolRun, AsyncCallbackManagerForToolRun

from config.path import ROOT_DIR
from config.features import TOOLS_TIMEOUTS
from agent.tools.pub_base import (
    SessionId,
    _extract_session_id,
    resolve_tool_session_id,
)
from agent.tools.pub_base.shadow_git import ensure_checkpoint

from agent.tools.pub_base.env_scrub import scrub_env
from agent.tools.pub_base.process_reap import kill_process_tree
from agent.tools.pub_base.stdout_fd import discard_stdout_tmp, open_stdout_tmp
from agent.tools.pub_base.sandbox import (
    NetworkPolicy,
    SandboxPolicy,
    get_backend,
    protected_subpaths_for,
    read_network_policy,
    read_policy,
    record_extra_roots_event,
    resolve_sandbox_grants,
    with_own_session_root,
    wrap_backend,
)
from agent.tools.pub_base.sandbox_guard import SandboxGuardMixin
from agent.tools.pub_base.schema_utils import class_or_instance_schema
from agent.tools.pub_base.safe_exec import validate_restricted_code
from agent.tools.pub_base.evidence_recorder import record_verification_evidence

#: Injected calling session (see terminal.SessionId for why the runnable-config
#: fallback is never enough in production).

# Bound to the feature registry (single source of truth); name preserved.
PYTHON_REPL_TIMEOUT = TOOLS_TIMEOUTS["python_repl_timeout_seconds"]
#: Hard ceiling shared with the terminal tool; no per-call timeout exceeds it.
_PYTHON_REPL_MAX_TIMEOUT = TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]

#: Temp-file prefix for the child's stdout/stderr (the shared ``.sherry-tmp-``
#: sweep contract): the JSON envelope and the stderr fallback are files, never
#: pipes, so a killed grandchild cannot keep a pipe open.
_REPL_TMP_PREFIX = ".sherry-tmp-repl-"


def _clamp_timeout(timeout: int | None) -> int:
    """Clamp a per-call timeout to ``[PYTHON_REPL_TIMEOUT, _PYTHON_REPL_MAX_TIMEOUT]``.

    ``None``/0/negative falls back to the default; the lower bound prevents a
    model from asking for a shorter expiry than the tool's own wall clock (the
    terminal keeps short positive values for caller-side quick probes), and the
    upper bound keeps a turn bounded.
    """
    if timeout is None or timeout <= 0:
        return PYTHON_REPL_TIMEOUT
    return max(PYTHON_REPL_TIMEOUT, min(int(timeout), _PYTHON_REPL_MAX_TIMEOUT))


def _should_auto_background_python(command: str) -> bool:
    """Whether a timed-out Python script is adopted into background instead of killed.

    Aligns with terminal's ``_should_auto_background``: a bare sleep is not
    worth preserving; everything else (data processing, long computation) keeps
    running and its output stays readable through ``terminal_bg``. Imports are
    refused before spawn by ``_import_refusal``, so the ``time.sleep`` guard
    covers direct callers of ``_run_with_timeout`` too.
    """
    code = command.strip().lower()
    if not code:
        return False
    if re.match(r"^(import\s+time\s*;?\s*)?time\.sleep\s*\(", code):
        return False
    if code.startswith("sleep "):
        return False
    return True


def _process_group_kwargs() -> dict[str, Any]:
    """Isolate the REPL child so a cancellation can kill its whole tree."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


# Path-hardening assessment — deliberately NO deny-read scan here:
# the wrapper's restricted builtins omit `open` / `__import__` (and, since the
# 2026-11-09 audit, `getattr` / `type` / `dir` / `vars`), so a literal
# `open("/etc/passwd")` fails with NameError before any file is touched
# (locked by tests/agent/tools/pub_base/test_python_repl_tool.py). The
# remaining class-introspection route is refused by the AST guard in
# ``pub_base/safe_exec.py`` before the child spawns; the real barrier is still
# the OS sandbox read-shield in sandbox_bwrap.py / sandbox_seatbelt.py.
_REPL_WRAPPER = textwrap.dedent("""\
import sys, json, traceback
from io import StringIO

_real_stdout = sys.stdout

# Restricted builtins (safe subset)
__builtins__ = {{
    "True": True, "False": False, "None": None,
    "int": int, "float": float, "str": str, "bool": bool,
    "list": list, "dict": dict, "tuple": tuple, "set": set,
    "len": len, "range": range, "enumerate": enumerate,
    "zip": zip, "map": map, "filter": filter,
    "reversed": reversed, "sorted": sorted,
    "any": any, "all": all, "sum": sum, "min": min, "max": max,
    "abs": abs, "round": round, "pow": pow,
    "print": print,
    "isinstance": isinstance, "hasattr": hasattr,
    "id": id, "repr": repr,
    "Exception": Exception, "ValueError": ValueError,
    "TypeError": TypeError, "KeyError": KeyError,
    "IndexError": IndexError, "AttributeError": AttributeError,
    "RuntimeError": RuntimeError, "ZeroDivisionError": ZeroDivisionError,
}}

sys.stdout = StringIO()
sys.stderr = StringIO()
_images = []

def emit_image(path):
    # Attach an image file (a chart, a screenshot) to this tool result.
    # The file must already exist: the restricted builtins have no open(), so a
    # chart is produced by another tool and this call only carries its path.
    _images.append(str(path))

try:
    exec({command_repr}, {{"__builtins__": __builtins__, "emit_image": emit_image}}, {{}})
    out = sys.stdout.getvalue()
    err = sys.stderr.getvalue()
    print(json.dumps({{"out": out, "err": err, "exc": None, "tb": None, "images": _images}}), file=_real_stdout, end="")
except Exception as e:
    out = sys.stdout.getvalue()
    err = sys.stderr.getvalue()
    tb = traceback.format_exc()
    print(json.dumps({{"out": out, "err": err, "exc": repr(e), "tb": tb, "images": _images}}), file=_real_stdout, end="")
""")


def _resolve_session_cwd(run_manager: Any, session_id: str = "") -> str | None:
    """The session's project directory for this call, or ``None`` (-> ROOT_DIR).

    Read per call: the REPL tool is a process-level singleton, so resolving the
    root at construction time would pin every session to the first caller's
    directory.
    """
    from agent.tools.pub_base import session_workspace_root

    # The injected state is the production channel; the runnable-config lookup
    # below it stays as a fallback for direct/test callers (it is empty at runtime).
    bound = session_workspace_root(resolve_tool_session_id(session_id, run_manager))
    return str(bound) if bound is not None else None


def _import_refusal(source: str) -> str | None:
    """Return the model-readable refusal when *source* imports anything.

    The restricted builtins omit ``__import__``, so an import fails inside the
    child with an opaque ``ImportError('__import__ not found')`` — the model
    kept retrying it as if the tool were broken. Refuse it before the spawn and
    name the tools that CAN reach modules (the terminal runs a real shell).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None  # validate_restricted_code reports syntax errors by line
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return (
                "Error: python_repl runs with restricted builtins and cannot import modules. "
                "Use the terminal tool (shell) or the file tools instead."
            )
    return None


def _adopt_python_bg(
    proc: subprocess.Popen[str],
    stdout_path: Path,
    command: str,
    session_id: str,
    timeout: int,
    *,
    loop: asyncio.AbstractEventLoop | None = None,
) -> str | None:
    """Turn a timed-out Python subprocess into a background task (no kill).

    Aligns with terminal's ``_adopt_timed_out_background``: registers into the
    SAME ``background_registry`` so ``terminal_bg(action='output', ...)`` /
    ``terminal_bg(action='kill', ...)`` work and ``reminder_catalog`` re-injects
    the task after compression. ``None`` means adoption could not be registered
    and the caller must fall back to the kill path.
    """
    import time as _time
    import uuid as _uuid

    from agent.tools.terminal._internal.spawn import _read_partial_stdout
    from agent.tools.terminal.bg_registry import (
        BackgroundTask,
        background_registry,
        open_background_output,
    )

    task_id = f"pybg-{_uuid.uuid4().hex[:12]}"
    retained = open_background_output(session_id, task_id)
    if retained is None:
        return None

    task = BackgroundTask(
        task_id=task_id,
        session_id=session_id,
        pid=proc.pid,
        command=f"python_repl: {command[:200]}",
        output_path=stdout_path,
        started_at=_time.monotonic(),
        pgid=proc.pid,  # _process_group_kwargs() made it the leader
        retained_path=retained,
    )
    task.live = True
    background_registry.register(task)
    background_registry.start_popen_watcher(task_id, proc, session_id, loop=loop)

    logger.info(
        "python_repl: timed-out script adopted as background task {} (pid {})",
        task_id,
        proc.pid,
    )
    partial = _read_partial_stdout(stdout_path)
    message = (
        f"Python REPL timed out after {timeout} seconds and was automatically moved to "
        f"the background (task: {task_id}). The process is still running and its "
        f"output keeps being captured. Use terminal_bg(action='output', "
        f"task_id='{task_id}') to check progress, and terminal_bg(action='kill', "
        f"task_id='{task_id}') to stop it. You will be notified when it exits."
    )
    if partial:
        message += f"\n\nPartial output before the timeout ({len(partial)} chars):\n\n{partial}"
    return message


def _run_with_timeout(
    command: str,
    timeout: int,
    sandbox: bool = True,
    cwd: str | None = None,
    writable_roots: list[Path] | None = None,
    session_id: str = "",
    proc_out: list[subprocess.Popen[str]] | None = None,
    images_out: list[str] | None = None,
    network_policy: NetworkPolicy | None = None,
    *,
    loop: asyncio.AbstractEventLoop | None = None,
    **_kwargs: Any,
) -> tuple[str, bool]:
    """Execute Python code in a subprocess with timeout (adopt-or-kill).

    Spawn-point hardening ():

    - ``env=scrub_env()``: the child never sees secret-named variables.
    - ``cwd``: the session's project directory when given (resolved per call by
      the caller — the tool is a process-level singleton, so caching a root here
      would freeze every session onto the first caller's directory); otherwise
      ``ROOT_DIR``, the pre-project-binding behaviour. Either way the child
      never inherits the server's launch dir.
    - ``sandbox=True`` + policy != OFF: ``get_backend`` resolves the OS
      sandbox — a usable backend wraps the interpreter argv (list exec form,
      no shell); ``None`` degrades to the direct unsandboxed spawn with one
      loguru info line (the HITL middleware already asked for approval when an
      operator is in scope). ``REQUIRED`` + unavailable backend raises
      ``RuntimeError`` (surfaced as a tool error via ``handle_tool_error``).

    ``loop`` is the caller's owning event loop (passed from ``_arun`` so the
    adopted background watcher can be scheduled off a worker thread). Extra
    ``**kwargs`` are absorbed for forward compatibility and deliberately ignored.

    Model-authored code is statically screened first (H4): a class-introspection
    escape does not need ``open``/``__import__``, so it is refused before the
    child spawns. The OS sandbox remains the barrier; this is the cheap layer.
    """
    try:
        validate_restricted_code(command, label="python_repl")
    except ValueError as exc:
        return f"Error: {exc}", False
    refusal = _import_refusal(command)
    if refusal is not None:
        return refusal, False

    safe_repr = repr(command)
    script = _REPL_WRAPPER.format(command_repr=safe_repr)

    env = scrub_env()
    argv: list[str] = [sys.executable, "-c", script]
    ran_sandboxed = False
    if sandbox:
        policy = read_policy()
        if policy is not SandboxPolicy.OFF:
            backend = get_backend(policy)
            if backend is not None:
                # The sandbox's write surface: the session's project dir (the
                # same root the cwd came from), falling back to the process root
                # when no session is in scope.
                roots = writable_roots or [Path(cwd or ROOT_DIR)]
                try:
                    read_only: list[Path] = []
                    for root in roots:
                        for protected in protected_subpaths_for(root):
                            if protected not in read_only:
                                read_only.append(protected)
                    policy_now = (
                        network_policy if network_policy is not None else read_network_policy()
                    )
                except ValueError as exc:
                    return f"Error: {exc}", False
                effective_network = None if policy_now is NetworkPolicy.INHERIT else policy_now
                argv, env = wrap_backend(
                    backend,
                    argv,
                    env,
                    roots,
                    read_only_subpaths=read_only,
                    network_policy=effective_network,
                )
                ran_sandboxed = True
            else:
                logger.info(
                    "python_repl: sandbox unavailable "
                    f"(policy={policy.value}) — running unsandboxed "
                    "(HITL-gated when an operator is in scope)"
                )

    proc: subprocess.Popen[str] | None = None
    # fd-direct-write (the terminal tool's contract): the caller's code may fork
    # grandchildren that inherit the write end — with pipes, an unbounded
    # ``communicate()`` after a kill would block until those grandchildren exit
    # (forever for `os.system("sleep 9999")`). The envelope and the stderr
    # fallback land in temp files, so ``wait()`` depends only on this child and
    # the timeout path uses the bounded ``reap_process`` escalation.
    stdout_path, stdout_handle = open_stdout_tmp(session_id, prefix=_REPL_TMP_PREFIX)
    stderr_path, stderr_handle = open_stdout_tmp(session_id, prefix=_REPL_TMP_PREFIX)
    stdout = stderr = ""
    try:
        try:
            proc = subprocess.Popen(
                argv,
                stdout=stdout_handle,
                stderr=stderr_handle,
                env=env,
                cwd=cwd or str(ROOT_DIR),
                **_process_group_kwargs(),
            )
            if proc_out is not None:
                proc_out.append(proc)
            stdout_handle.close()
            stderr_handle.close()
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Adopt-or-kill: align with terminal's `_adopt_timed_out_background`.
            # A long-running computation keeps its output readable via
            # terminal_bg; a bare sleep is killed with a bounded tree reap.
            from agent.tools.terminal._internal.spawn import _read_partial_stdout

            if proc and _should_auto_background_python(command):
                adopted = _adopt_python_bg(
                    proc, stdout_path, command, session_id, timeout, loop=loop
                )
                if adopted is not None:
                    stdout_path = None  # the bg task now owns the tmp output
                    stderr_path = None  # child still holds its stderr fd
                    return adopted, ran_sandboxed
            partial = _read_partial_stdout(stdout_path)
            if proc:
                kill_process_tree(proc, grace=1.0)
            logger.warning("python_repl timed out after {}s", timeout)
            message = (
                f"Python REPL execution timed out after {timeout} seconds. "
                "Please simplify your code or try a different approach."
            )
            if partial:
                message += (
                    f"\n\nPartial output before the timeout ({len(partial)} chars):\n\n{partial}"
                )
            return message, ran_sandboxed
        stdout = stdout_path.read_bytes().decode("utf-8", errors="replace")
        stderr = stderr_path.read_bytes().decode("utf-8", errors="replace")
    finally:
        # Adopted tasks own their output files (the retained evicted/ path is
        # moved into place by the watcher once the child exits).
        discard_stdout_tmp(None, stdout_path)
        discard_stdout_tmp(None, stderr_path)

    assert proc is not None  # spawned above; a failure would have raised
    if proc.returncode != 0:
        return f"Error: subprocess exited with code {proc.returncode}\n{stderr}", ran_sandboxed

    try:
        result = json.loads(stdout)
    except json.JSONDecodeError:
        logger.debug("python_repl: result JSON decode failed", exc_info=True)
        return f"Error: failed to parse output\n{stdout[:500]}", ran_sandboxed
    if not isinstance(result, dict) or "exc" not in result:
        # A corrupted-but-valid JSON stdout used to raise KeyError here, which
        # escaped the tool as an unhandled exception.
        logger.debug("python_repl: malformed result envelope: {}", stdout[:200])
        return f"Error: malformed REPL output\n{stdout[:500]}", ran_sandboxed

    if result.get("exc"):
        parts = [f"Error: {result['exc']}"]
        if result.get("out"):
            parts.append(f"stdout:\n{result['out']}")
        if result.get("err"):
            parts.append(f"stderr:\n{result['err']}")
        if result.get("tb"):
            parts.append(f"Traceback:\n{result['tb']}")
        return "\n".join(parts), ran_sandboxed
    if images_out is not None:
        for raw_path in result.get("images") or []:
            path = str(raw_path).strip()
            if path:
                images_out.append(path)
    return result.get("out") or "(no output)", ran_sandboxed


def _image_result(text: str, images: list[str], session_id: str) -> str | list[dict[str, Any]]:
    """The tool result with the emitted images attached when the model can read them.

    The text always stays and names every path, so a model without native vision
    (or one whose blocks the media pipeline later strips) still has the file
    names. ``native_image_content`` owns the capability check, the downscale and
    the fail-open on a missing/unreadable file.
    """
    if not images or text.startswith("Error:"):
        return text
    named = text.rstrip() + "\n\nemitted images:\n" + "\n".join(f"- {path}" for path in images)
    from agent.middlewares.media_pipeline.tool_media import native_image_content

    content: list[dict[str, Any]] = [{"type": "text", "text": named}]
    for path in images:
        rendered = native_image_content(session_id, "", path)
        if isinstance(rendered, list):
            content.extend(block for block in rendered if block.get("type") != "text")
    return content if len(content) > 1 else named


class PythonReplInput(BaseModel):
    """The LLM-facing schema.

    The ``sandbox`` switch stays server-owned (H2 in the 2026-11-09 audit).
    Per-call ``network_access`` and ``extra_writable_roots`` are explicit
    requests gated by the HITL approval flow (never direct sandbox control).
    """

    query: str
    network_access: bool = Field(
        default=False,
        description=(
            "Request network access for this call. Under SANDBOX_NETWORK=ask or "
            "inherit this requires main-session human approval; deny rejects the "
            "request and allow makes it redundant."
        ),
    )
    extra_writable_roots: list[str] = Field(
        default_factory=list,
        description=(
            "Optional extra absolute directories to make writable for THIS call only "
            "(max 3; requires main-session human approval; never persisted)."
        ),
    )
    timeout: int | None = Field(
        default=None,
        description=(
            "Optional max execution time in seconds. "
            f"Defaults to {PYTHON_REPL_TIMEOUT}s, max {_PYTHON_REPL_MAX_TIMEOUT}s. "
            "Use a longer value for long-running computation or data processing; "
            "on timeout a non-trivial script is moved to the background instead of killed."
        ),
    )


class TimedPythonREPLTool(SandboxGuardMixin, BaseTool):
    """A Python REPL that runs each call in a sandboxed, time-limited subprocess.

    Re-based on ``BaseTool``: the former ``PythonREPLTool`` parent came from the
    archived ``langchain-experimental`` and contributed nothing this tool did
    not already replace — its ``_run`` ran in-process through ``python_repl``
    (which upstream itself now calls superseded by sandboxes), while this tool
    spawns a subprocess through the repo's own sandbox.
    """

    name: str = "python_repl"
    # The DESCRIPTION is upstream PythonREPLTool's sentence verbatim: the model
    # has always been shown it, and the migration must not change the surface.
    description: str = (
        "A Python shell. Use this to execute python commands. Input should be a "
        "valid python command. If you want to see the output of a value, you "
        "should print it out with `print(...)`."
    )

    #: The explicit schema (query only) — an auto-derived one would expose the
    #: internal ``sandbox`` parameter. Pinned byte-for-byte by
    #: ``tests/agent/tools/test_tool_schema_goldens.py``.
    args_schema: ArgsSchema | None = PythonReplInput

    #: CLASS-level access keeps working through the same descriptor the terminal
    #: tool uses (langchain-core's ``tool_call_schema`` is an instance property).
    tool_call_schema: ClassVar[Any] = class_or_instance_schema(BaseTool)

    def _run(
        self,
        query: str,
        run_manager: CallbackManagerForToolRun | None = None,
        sandbox: bool = True,
        session_id: SessionId = "",
        network_access: bool = False,
        extra_writable_roots: list[str] | None = None,
        timeout: int | None = None,
    ) -> str | list[dict[str, Any]]:
        effective_timeout = _clamp_timeout(timeout)
        self._deny_sandbox_bypass(sandbox)
        self._deny_unsandboxed_degrade(sandbox)
        # Python can write files without the file tools; take the turn's shadow
        # snapshot first (fail-open).
        bound_session = resolve_tool_session_id(session_id, run_manager)
        ensure_checkpoint(
            bound_session,
            reason=f"before_write:python_repl:{query[:120]}",
        )
        session_cwd = _resolve_session_cwd(run_manager, session_id)
        try:
            extra_roots, effective_network = resolve_sandbox_grants(
                tool_name="python_repl",
                session_id=bound_session,
                command_text=query,
                scope=str(self._tool_metadata().get("caller_scope", "main") or "main"),
                network_access=network_access,
                extra_writable_roots=extra_writable_roots,
                project_root=Path(session_cwd or ROOT_DIR),
            )
        except ValueError as exc:
            raise ToolException(str(exc)) from exc
        roots = with_own_session_root([Path(session_cwd)], bound_session) if session_cwd else None
        if extra_roots:
            roots = list(roots or [Path(session_cwd or ROOT_DIR)])
            for extra_root in extra_roots:
                if extra_root not in roots:
                    roots.append(extra_root)
            record_extra_roots_event(bound_session, "python_repl", extra_roots, query)
        images: list[str] = []
        result, ran_sandboxed = _run_with_timeout(
            query,
            effective_timeout,
            sandbox,
            session_cwd,
            roots,
            session_id=bound_session,
            images_out=images,
            network_policy=effective_network,
        )
        record_verification_evidence(
            query, result, _extract_session_id(run_manager), sandboxed=ran_sandboxed
        )
        # Restricted builtins block `open`, but class introspection can still
        # reach `os` — the shadow diff inspects what actually changed on disk,
        # so a write is accounted however it was performed.
        from agent.tools.terminal import _record_shell_writes

        _record_shell_writes(_extract_session_id(run_manager))
        return _image_result(result, images, bound_session)

    async def _arun(
        self,
        query: str,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
        sandbox: bool = True,
        session_id: SessionId = "",
        network_access: bool = False,
        extra_writable_roots: list[str] | None = None,
        timeout: int | None = None,
    ) -> str | list[dict[str, Any]]:
        effective_timeout = _clamp_timeout(timeout)
        self._deny_sandbox_bypass(sandbox)
        self._deny_unsandboxed_degrade(sandbox)
        # Same fail-open snapshot as the sync path.
        bound_session = resolve_tool_session_id(session_id, run_manager)
        ensure_checkpoint(
            bound_session,
            reason=f"before_write:python_repl:{query[:120]}",
        )
        session_cwd = _resolve_session_cwd(run_manager, session_id)
        try:
            extra_roots, effective_network = resolve_sandbox_grants(
                tool_name="python_repl",
                session_id=bound_session,
                command_text=query,
                scope=str(self._tool_metadata().get("caller_scope", "main") or "main"),
                network_access=network_access,
                extra_writable_roots=extra_writable_roots,
                project_root=Path(session_cwd or ROOT_DIR),
            )
        except ValueError as exc:
            raise ToolException(str(exc)) from exc
        roots = with_own_session_root([Path(session_cwd)], bound_session) if session_cwd else None
        if extra_roots:
            roots = list(roots or [Path(session_cwd or ROOT_DIR)])
            for extra_root in extra_roots:
                if extra_root not in roots:
                    roots.append(extra_root)
            record_extra_roots_event(bound_session, "python_repl", extra_roots, query)
        proc_out: list[subprocess.Popen[str]] = []
        images: list[str] = []
        try:
            result, ran_sandboxed = await asyncio.to_thread(
                _run_with_timeout,
                query,
                effective_timeout,
                sandbox,
                session_cwd,
                roots,
                proc_out=proc_out,
                images_out=images,
                network_policy=effective_network,
                loop=asyncio.get_running_loop(),
            )
        except asyncio.CancelledError:
            # to_thread cannot cancel the blocking wait, so the child would
            # outlive the turn. Kill its whole group explicitly first.
            if proc_out:
                kill_process_tree(proc_out[0], grace=1.0)
            return "Python REPL execution was cancelled (process tree killed)."
        record_verification_evidence(
            query, result, _extract_session_id(run_manager), sandboxed=ran_sandboxed
        )
        # Restricted builtins block `open`, but class introspection can still
        # reach `os` — the shadow diff inspects what actually changed on disk,
        # so a write is accounted however it was performed.
        from agent.tools.terminal import _record_shell_writes

        _record_shell_writes(_extract_session_id(run_manager))
        return _image_result(result, images, bound_session)


def build_python_repl_tool() -> TimedPythonREPLTool:
    tool = TimedPythonREPLTool()
    tool.handle_tool_error = True
    tool.metadata = {
        "scope": "both",
        "concurrent_safe": False,
        "compactable": True,
        "prune_summary": "repl output",
        "delegation_pressure": "count",
        "idempotent": False,
        "side_effect_scope": "system",
        # Not high-risk itself; the code text is keyword-scanned.
        "high_risk": False,
        "scan_keywords": True,
        "subagent_roles": ["executor"],
    }
    return tool
