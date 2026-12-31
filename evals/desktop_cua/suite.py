"""Product desktop CUA capability eval runner.

Host-mode suite over the product ``desktop`` tool: each task launches its app,
drives the real main agent for one turn, and judges the final desktop/artifact
state with a fail-closed verifier. Dry-run validates the dataset schema and
reports the host environment without touching the desktop or spending tokens.

Usage:
    uv run python evals/evals.py desktop_cua --dry-run
    uv run python evals/evals.py desktop_cua --tasks desktop-type-save,desktop-scroll-note
    uv run python evals/evals.py desktop_cua --backend pixel --timeout 600
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals import external_bench  # noqa: E402
from evals.desktop_cua.fixtures import (  # noqa: E402
    BUILTIN_TASKS,
    DATASET_ENV_VAR,
    SUITE,
    DesktopTask,
    load_dataset,
)
from evals.desktop_cua.verifiers import expand_placeholders, verify_task  # noqa: E402
from evals.shared import batch_runner, env_setup, score_reporter  # noqa: E402
from evals.shared.eval_iteration_budget import pin_eval_budget  # noqa: E402
from evals.shared.eval_session import set_session_yolo  # noqa: E402
from evals.shared.eval_temperature import pin_eval_temperature  # noqa: E402
from evals.shared.run_trace import (  # noqa: E402
    RunTrace,
    emit_tool_calls,
    emit_tool_results,
    open_trace,
)
from evals.shared.tool_ledger import (  # noqa: E402
    ToolCallLedger,
    install as install_tool_ledger,
    uninstall as uninstall_tool_ledger,
)

_REEXEC_MARKER = "SHERRY_EVAL_DESKTOP_CUA_CHILD"
_SCREENSHOT_RE = re.compile(r"desktop screenshot saved:\s*(\S+)")
_PROMPT = """{instruction}

---
Work on the desktop with the `desktop` tool only (screenshot, get_state, click,
drag, type, press_key, scroll, list_apps, list_windows, focus_app, set_value,
check_state). The target application is `{app}`. The task workspace is
`{project_dir}`.
Backend: {backend_note}
Keep the action count minimal: state-changing desktop actions return a fresh
screenshot automatically, so request an extra screenshot only when necessary.
Do not use terminal, python_repl, search_files, read_file or filesystem search
to verify, and do not open a terminal, file manager, or another application
through the desktop to inspect the workspace; the harness checks the final state
after you finish. Stop once the task action is complete and saved.
"""


def environment_info(backend_hint: str = "") -> dict[str, Any]:
    """Read-only local capability summary used by --dry-run and reports."""
    with contextlib.suppress(Exception):
        from agent.tools.desktop.backends._semantic import ensure_pyatspi_path

        ensure_pyatspi_path()
    modules = {
        name: importlib.util.find_spec(name) is not None
        for name in (
            "pyautogui",
            "PIL",
            "mss",
            "pynput",
            "Xlib",
            "gi",
            "pyatspi",
            "pywinauto",
            "atomacos",
        )
    }
    display = os.environ.get("DISPLAY", "")
    x11_socket = bool(display and Path("/tmp/.X11-unix").exists())
    dbus_session = bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
    no_at_bridge = os.environ.get("NO_AT_BRIDGE", "")
    if sys.platform.startswith("linux"):
        semantic_ready = bool(
            modules.get("gi") and modules.get("pyatspi") and dbus_session and not no_at_bridge
        )
    elif sys.platform.startswith("win"):
        semantic_ready = bool(modules.get("pywinauto"))
    elif sys.platform == "darwin":
        semantic_ready = bool(modules.get("atomacos"))
    else:
        semantic_ready = False
    return {
        "platform": sys.platform,
        "display": display,
        "wayland_display": os.environ.get("WAYLAND_DISPLAY", ""),
        "x11_socket_dir": x11_socket,
        "backend_hint": backend_hint or os.environ.get("SHERRY_DESKTOP_BACKEND", ""),
        "modules": modules,
        "dbus_session": dbus_session,
        "no_at_bridge": no_at_bridge,
        "semantic_ready": semantic_ready,
        "approval_disabled": os.environ.get("SHERRY_DESKTOP_REQUIRE_APPROVAL") == "0",
        "auto_screenshot": os.environ.get("SHERRY_DESKTOP_AUTO_SCREENSHOT") == "1",
    }


def _parse_args(args: list[str]) -> dict[str, Any]:
    options: dict[str, Any] = {
        "dataset": None,
        "batch": None,
        "n_tasks": None,
        "tasks": [],
        "timeout": None,
        "dry_run": False,
        "resume": False,
        "backend": "",
    }
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ("--dry-run", "--resume"):
            options["dry_run" if arg == "--dry-run" else "resume"] = True
        elif arg in ("--dataset", "--batch", "--n-tasks", "--tasks", "--timeout", "--backend"):
            if index + 1 >= len(args):
                raise SystemExit(f"{arg} needs a value")
            value: Any = args[index + 1]
            if arg == "--n-tasks":
                value = int(value)
            elif arg == "--timeout":
                value = env_setup.resolve_timeout(float(value))
            elif arg == "--tasks":
                options["tasks"].extend(
                    item.strip() for item in str(value).split(",") if item.strip()
                )
                index += 2
                continue
            options[
                {
                    "--dataset": "dataset",
                    "--batch": "batch",
                    "--n-tasks": "n_tasks",
                    "--timeout": "timeout",
                    "--backend": "backend",
                }[arg]
            ] = value
            index += 1
        elif arg.startswith("--"):
            raise SystemExit(f"unknown flag: {arg}")
        else:
            options["tasks"].extend(item.strip() for item in arg.split(",") if item.strip())
        index += 1
    return options


def _find_dataset(directory: Path) -> Path | None:
    if not directory.is_dir():
        return None
    try:
        return env_setup.pick_dataset_file(directory, "tasks.json", "tasks.jsonl")
    except ValueError:
        return None


def _resolve_tasks(options: dict[str, Any]) -> tuple[list[DesktopTask], str]:
    explicit = str(options.get("dataset") or os.environ.get(DATASET_ENV_VAR, "")).strip()
    dataset_label = "built-in desktop fixture tasks"
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            print(
                f"[evals] {SUITE} SKIPPED: dataset {path} does not exist; "
                "a skipped suite is not a pass.",
                flush=True,
            )
            raise SystemExit(3)
        tasks = list(load_dataset(path))
        dataset_label = str(path)
    else:
        data_dir = env_setup.resolve_dataset_dir(SUITE, DATASET_ENV_VAR)
        file_path = _find_dataset(data_dir)
        if file_path is not None:
            tasks = list(load_dataset(file_path))
            dataset_label = str(file_path)
        else:
            tasks = list(BUILTIN_TASKS)
    return tasks, dataset_label


def _select(tasks: list[DesktopTask], options: dict[str, Any]) -> list[DesktopTask]:
    ids = [task.task_id for task in tasks]
    ids = batch_runner.apply_batch(ids, options.get("batch"))
    by_id = {task.task_id: task for task in tasks}
    wanted = list(options.get("tasks") or [])
    if wanted:
        unknown = [task_id for task_id in wanted if task_id not in by_id]
        if unknown:
            raise SystemExit(f"unknown task id(s): {unknown}")
        selected = [by_id[task_id] for task_id in wanted]
    else:
        selected = [by_id[task_id] for task_id in ids]
    if options.get("n_tasks"):
        selected = selected[: int(options["n_tasks"])]
    if options.get("resume"):
        keep = set(
            batch_runner.apply_resume(
                [task.task_id for task in selected],
                REPO_ROOT / "evals" / "results" / SUITE,
            )
        )
        selected = [task for task in selected if task.task_id in keep]
    return selected


def _apply_backend_option(backend: str) -> None:
    if not backend:
        return
    os.environ["SHERRY_DESKTOP_BACKEND"] = backend


def _enable_desktop(backend: str = "") -> None:
    """Configure the product desktop tool for an automated capability run."""
    os.environ["SHERRY_DESKTOP_AGENT_ENABLED"] = "1"
    os.environ["SHERRY_DESKTOP_REQUIRE_APPROVAL"] = "0"
    os.environ["SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK"] = "1"
    os.environ["SHERRY_DESKTOP_AUTO_SCREENSHOT"] = "1"
    os.environ.pop("NO_AT_BRIDGE", None)
    _apply_backend_option(backend)
    from config.features import DESKTOP_AGENT

    DESKTOP_AGENT["enabled"] = 1
    DESKTOP_AGENT["require_approval"] = 0
    DESKTOP_AGENT["allow_pixel_fallback"] = 1
    DESKTOP_AGENT["auto_screenshot"] = 1
    if backend:
        DESKTOP_AGENT["backend_hint"] = backend


def _report_path(results_dir: Path | None) -> Path:
    if results_dir is not None:
        return Path(results_dir)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    return REPO_ROOT / "evals" / "results" / SUITE / run_id


def _validate_dry_run(selected: list[DesktopTask], backend: str) -> dict[str, Any]:
    environment = environment_info(backend)
    rows = [
        {
            "task_id": task.task_id,
            "group": task.group,
            "app": task.app,
            "backend_requirement": task.backend_requirement,
            "verifier_kind": task.verifier.get("kind"),
        }
        for task in selected
    ]
    print(
        f"[evals] {SUITE} dry-run: {len(selected)} task(s); backend_hint="
        f"{environment['backend_hint'] or 'auto'} display={environment['display'] or '(none)'}",
        flush=True,
    )
    for row in rows:
        print(
            f"[evals] dry-run ok: {row['task_id']} group={row['group']} "
            f"app={row['app']} verifier={row['verifier_kind']} "
            f"backend={row['backend_requirement']}",
            flush=True,
        )
    return {"suite": SUITE, "dry_run": True, "environment": environment, "tasks": rows}


def _expand_launch(argv: list[str], workspace: Path) -> list[str]:
    return [
        str(item).replace("{workspace}", str(workspace)).replace("{python}", sys.executable)
        for item in argv
    ]


def _seed_setup_files(setup: dict[str, Any], workspace: Path) -> None:
    files = setup.get("seed_files") or []
    if isinstance(files, dict):
        files = [{"path": key, "content": value} for key, value in files.items()]
    for item in files:
        if isinstance(item, str):
            relative, content = item, ""
        elif isinstance(item, dict):
            relative = str(item.get("path") or "").strip()
            content = str(item.get("content") or "")
        else:
            continue
        if not relative:
            continue
        target = workspace / expand_placeholders(relative, workspace)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


async def _launch_setup(
    task: DesktopTask, workspace: Path, log_dir: Path
) -> subprocess.Popen[bytes]:
    """Start the task's app command and wait for its ready file when declared."""
    setup = task.setup or {}
    launch = setup.get("launch") or []
    if isinstance(launch, str):
        launch = [launch]
    if not launch:
        raise RuntimeError(f"task {task.task_id}: setup.launch is empty")
    command = _expand_launch([str(item) for item in launch], workspace)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"launch-{task.task_id}.log"
    log_file = log_path.open("wb")
    process = subprocess.Popen(
        command,
        cwd=str(REPO_ROOT),
        env={**os.environ},
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log_file.close()
    try:
        ready = str(setup.get("ready_file") or "").strip()
        if ready:
            ready_path = Path(expand_placeholders(ready, workspace))
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if ready_path.is_file():
                    return process
                if process.poll() is not None:
                    raise RuntimeError(
                        f"task {task.task_id}: launcher exited early with {process.returncode}; "
                        f"see {log_path}"
                    )
                await asyncio.sleep(0.1)
            raise RuntimeError(f"task {task.task_id}: ready file not created: {ready_path}")
        await asyncio.sleep(0.5)
        return process
    except BaseException:
        _stop_process(process)
        raise


def _stop_process(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except OSError:
        process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            process.kill()
        process.wait(timeout=3)


async def _screenshot_refs(session_id: str) -> list[str]:
    try:
        from agent.state_port import read_messages

        messages = await read_messages(session_id)
    except Exception:  # noqa: BLE001 - reporting telemetry only
        return []
    refs: list[str] = []
    for message in messages:
        content = getattr(message, "content", "")
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        for match in _SCREENSHOT_RE.finditer(text or ""):
            path = match.group(1)
            if path not in refs:
                refs.append(path)
    return refs[:20]


_DESKTOP_ONLY_REPLY = (
    "This CUA capability arm exposes only the `desktop` tool. Use desktop actions "
    "(screenshot, click, type, press_key, scroll, list_windows, ...)."
)


class DesktopOnlyToolGate(AgentMiddleware):
    """Eval-only middleware that hides every non-desktop tool from the model.

    Required product scaffolding tools stay registered so the agent build's
    tool-scaffolding assertion still passes; only the model-visible face is
    narrowed, matching a capability arm that measures the desktop tool alone.
    """

    @staticmethod
    def _filtered_tools(request: Any) -> Any:
        tools = getattr(request, "tools", None)
        if not isinstance(tools, list):
            return request
        kept = [
            tool
            for tool in tools
            if (
                getattr(tool, "name", None)
                or (tool.get("name") if isinstance(tool, dict) else None)
            )
            == "desktop"
        ]
        if len(kept) == len(tools):
            return request
        return request.override(tools=kept)

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        """Narrow the synchronous model request's tool list."""
        return handler(self._filtered_tools(request))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        """Narrow the async model request's tool list."""
        return await handler(self._filtered_tools(request))

    @staticmethod
    def _rejection(request: Any) -> Any | None:
        from langchain_core.messages import ToolMessage

        name = str(request.tool_call.get("name") or "")
        if not name or name == "desktop":
            return None
        return ToolMessage(
            content=_DESKTOP_ONLY_REPLY,
            tool_call_id=request.tool_call.get("id", ""),
            name=name,
            status="error",
        )

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        """Refuse a non-desktop call in the synchronous tool path."""
        refusal = self._rejection(request)
        if refusal is not None:
            return refusal
        return handler(request)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        """Refuse a non-desktop call in the async tool path."""
        refusal = self._rejection(request)
        if refusal is not None:
            return refusal
        return await handler(request)


def _install_desktop_only_gate() -> None:
    """Inject DesktopOnlyToolGate into the next main-agent graph build."""
    import agent.core as agent_core

    original = agent_core._build_middlewares
    if getattr(original, "_desktop_only_gate", False):
        return

    def build_with_gate(*args: Any, **kwargs: Any) -> list[Any]:
        return [*original(*args, **kwargs), DesktopOnlyToolGate()]

    build_with_gate._desktop_only_gate = True  # type: ignore[attr-defined]
    agent_core._build_middlewares = build_with_gate


def _backend_summary() -> tuple[str, bool]:
    from agent.tools.desktop._service import backend

    instance = backend()
    return str(getattr(instance, "name", "unknown")), bool(getattr(instance, "semantic", False))


async def _bind_session(session_id: str, workspace: Path) -> None:
    from runtime.session.project_dir import write_project_dir

    write_project_dir(session_id, workspace)
    set_session_yolo(session_id)


async def _run_task(
    task: DesktopTask,
    *,
    eval_workspace: Path,
    results_dir: Path,
    options: dict[str, Any],
    semantic_available: bool,
    backend_name: str,
    trace: RunTrace | None = None,
) -> dict[str, Any]:
    from evals.coding_capability import suite as harness

    started = time.monotonic()
    session_id = f"evals-{SUITE}-{task.task_id}-{uuid.uuid4().hex[:6]}"
    workspace = eval_workspace / session_id
    workspace.mkdir(parents=True, exist_ok=True)
    # A semantic backend only applies to the GTK semantic fixture. Pixel tasks
    # keep the Tk fixture + pixel backend (its window_title X11 verifier needs
    # the pixel backend), unless the operator explicitly pinned --backend.
    task_backend_name = backend_name
    task_semantic = semantic_available
    if not str(options.get("backend") or "").strip() and semantic_available:
        from agent.tools.desktop._service import reset_backend
        from config.features import DESKTOP_AGENT

        if task.backend_requirement == "pixel_ok":
            target_hint = "pixel"
            task_backend_name = "pixel"
            task_semantic = False
        else:
            target_hint = backend_name
        if DESKTOP_AGENT.get("backend_hint") != target_hint:
            DESKTOP_AGENT["backend_hint"] = target_hint
        reset_backend()
    if trace is not None:
        trace.emit(
            "task_start",
            task_id=task.task_id,
            group=task.group,
            app=task.app,
            session_id=session_id,
            backend_name=task_backend_name,
            backend_requirement=task.backend_requirement,
            verifier_kind=task.verifier.get("kind"),
            timeout_s=float(options.get("timeout") or task.timeout_s),
        )
    result: dict[str, Any] = {
        "id": task.task_id,
        "group": task.group,
        "app": task.app,
        "session_id": session_id,
        "backend_requirement": task.backend_requirement,
        "backend": task_backend_name,
        "approval_disabled": True,
        "status": "unjudged",
        "verified": False,
        "resolved": False,
        "reason": "",
        "failure_kind": "",
        "duration_s": 0.0,
        "tool_calls": 0,
        "tool_names": {},
        "timeout": False,
        "error": "",
        "reply": "",
        "screenshot_refs": [],
        "tokens": {},
        "verifier_evidence": {},
    }
    if task.backend_requirement == "semantic" and not task_semantic:
        result["reason"] = "semantic accessibility backend is unavailable"
        result["failure_kind"] = "unjudged"
        result["duration_s"] = round(time.monotonic() - started, 1)
        if trace is not None:
            trace.emit("task_end", **result)
        return result
    process: subprocess.Popen[bytes] | None = None
    try:
        _seed_setup_files(task.setup or {}, workspace)
        await _bind_session(session_id, workspace)
        service = None
        process = await _launch_setup(task, workspace, results_dir / "logs")
        if trace is not None:
            trace.emit(
                "app_launched",
                task_id=task.task_id,
                session_id=session_id,
                pid=getattr(process, "pid", None),
                workspace=str(workspace),
            )
        backend_note = (
            "accessibility-tree verbs (get_state/check_state/set_value/"
            "element-index click/drag) are unavailable; use screenshot and coordinates."
            if not task_semantic
            else "accessibility tree is available."
        )
        prompt = _PROMPT.format(
            instruction=task.instruction,
            app=task.app,
            project_dir=workspace,
            backend_note=backend_note,
        )
        timeout = float(options.get("timeout") or task.timeout_s)
        last_tool_calls = {"count": 0}

        def progress(state: dict[str, Any]) -> None:
            if trace is None:
                return
            count = int(state.get("tool_calls") or 0)
            if count == last_tool_calls["count"]:
                return
            last_tool_calls["count"] = count
            trace.emit(
                "drive_progress",
                task_id=task.task_id,
                session_id=session_id,
                tool_calls=count,
                tool_names=dict(state.get("tool_names") or {}),
                text_chars=len(str(state.get("text") or "")),
                resumes=int(state.get("resumes") or 0),
                interrupted=int(state.get("interrupted") or 0),
                timeout=bool(state.get("timeout")),
                error=str(state.get("error") or ""),
            )

        try:
            drive = await asyncio.wait_for(
                harness._drive(session_id, prompt, progress=progress), timeout=timeout
            )
        except TimeoutError:
            drive = {
                "tool_calls": 0,
                "tool_names": {},
                "text": "",
                "timeout": True,
                "error": "",
            }
        if trace is not None:
            trace.emit(
                "drive_end",
                task_id=task.task_id,
                session_id=session_id,
                tool_calls=int(drive.get("tool_calls") or 0),
                tool_names=dict(drive.get("tool_names") or {}),
                resumes=int(drive.get("resumes") or 0),
                interrupted=int(drive.get("interrupted") or 0),
                timeout=bool(drive.get("timeout")),
                error=str(drive.get("error") or ""),
                reply_chars=len(str(drive.get("text") or "")),
            )
            emit_tool_calls(trace, session_id)
        try:
            from agent.state_port import read_messages

            messages = await read_messages(session_id)
        except Exception:  # noqa: BLE001 - transcript telemetry is best-effort
            messages = []
        tool_results = (
            emit_tool_results(trace, session_id, messages)
            if trace is not None
            else {"total": 0, "errors": 0, "blocked": 0}
        )
        tokens: dict[str, Any] = {**await harness._session_tokens(session_id)}
        cost = score_reporter.estimate_cost_usd(tokens)
        if cost is not None:
            tokens["cost_usd"] = cost
            tokens["cost_basis"] = "list_price_estimate"
        result.update(
            {
                "tool_calls": int(drive.get("tool_calls") or 0),
                "tool_names": dict(drive.get("tool_names") or {}),
                "timeout": bool(drive.get("timeout")),
                "error": str(drive.get("error") or ""),
                "reply": str(drive.get("text") or "")[:2000],
                "tokens": tokens,
                "tool_errors": int(tool_results["errors"]),
                "tool_blocked": int(tool_results["blocked"]),
                "screenshot_refs": await _screenshot_refs(session_id),
            }
        )
        if trace is not None:
            trace.emit(
                "verify_start",
                task_id=task.task_id,
                verifier_kind=task.verifier.get("kind"),
                tokens=result["tokens"],
                screenshot_refs=result["screenshot_refs"],
            )
        verdict = await verify_task(
            task,
            workspace,
            service=service,
            semantic_available=task_semantic,
        )
        result["status"] = verdict.status
        result["verified"] = verdict.verified
        result["resolved"] = verdict.verified
        result["reason"] = verdict.reason
        result["verifier_evidence"] = verdict.evidence
        if trace is not None:
            trace.emit(
                "verifier_result",
                task_id=task.task_id,
                status=verdict.status,
                verified=verdict.verified,
                reason=verdict.reason,
                evidence=verdict.evidence,
            )
        if verdict.status == "unjudged":
            result["failure_kind"] = "unjudged"
        elif not verdict.verified:
            if result["timeout"]:
                result["failure_kind"] = "timeout"
            elif result["error"]:
                result["failure_kind"] = harness._failure_kind(False, drive)
            else:
                result["failure_kind"] = "task"
        if result["failure_kind"] in {"provider", "harness"}:
            result["invalid_run"] = True
    except Exception as exc:  # noqa: BLE001 - one task failure must not end the run
        result["status"] = "failed"
        result["failure_kind"] = "harness"
        result["invalid_run"] = True
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["reason"] = result["error"]
    finally:
        _stop_process(process)
        result["duration_s"] = round(time.monotonic() - started, 1)
        if trace is not None:
            trace.emit("task_end", **result)
    return result


def _build_report(
    *,
    run_id: str,
    results_dir: Path,
    dataset_label: str,
    tasks: list[DesktopTask],
    results: list[dict[str, Any]],
    backend_name: str,
    semantic_available: bool,
    started: float,
    options: dict[str, Any],
) -> dict[str, Any]:
    verified = sum(1 for row in results if row.get("resolved"))
    unjudged = [row["id"] for row in results if row.get("status") == "unjudged"]
    skipped = [row["id"] for row in results if row.get("status") == "skipped"]
    failed = [row["id"] for row in results if row.get("status") == "failed"]
    invalid = [row["id"] for row in results if row.get("invalid_run")]
    valid = len(results) - len(invalid)
    return {
        "run_id": run_id,
        "suite": SUITE,
        "kind": "product desktop tool CUA capability (self-designed task set)",
        "dataset": dataset_label,
        "benchmark": {
            "tools": "desktop (main_only; approval_disabled=true)",
            "verifiers": ["artifact", "check_state", "window_title"],
            "backend": backend_name,
            "semantic_backend": semantic_available,
            "approval_disabled": True,
            "auto_screenshot": True,
            "allowed_tools": ["desktop"],
        },
        "environment": environment_info(options.get("backend") or ""),
        "model": {
            "provider": os.getenv("MAIN_LLM_PROVIDER", ""),
            "model": os.getenv("MAIN_LLM_NAME", ""),
            "base_url": os.getenv("MAIN_LLM_API_BASE", ""),
            "temperature": 0.0,
        },
        "isolation": {
            "mode": "host desktop",
            "approval_disabled": True,
            "note": "desktop actions target the host display; run on a disposable VM/desktop",
        },
        "aggregate": {
            "tasks_total": len(results),
            "verified": verified,
            "failed": len(failed),
            "unjudged": len(unjudged),
            "skipped": len(skipped),
            "invalid_runs": invalid,
            "verified_rate": round(verified / max(1, valid), 4),
            "verified_rate_basis": "valid runs only (provider failures excluded)",
            "duration_s": round(time.monotonic() - started, 1),
            "n_of_m": f"{verified} of {len(results)}",
        },
        "unjudged_tasks": unjudged,
        "skipped_tasks": skipped,
        "tasks_selected": [task.task_id for task in tasks],
        "token_summary": score_reporter.token_summary(results),
        "trace_file": str(results_dir / "trace.jsonl"),
        "tasks": results,
    }


async def _run_host(
    tasks: list[DesktopTask],
    options: dict[str, Any],
    dataset_label: str,
    results_dir: Path,
) -> dict[str, Any]:
    from evals.coding_capability import suite as harness
    from evals.sandbox import EvalSandbox

    _enable_desktop(str(options.get("backend") or ""))
    eval_workspace = results_dir / "sandbox" / "workspace"
    os.environ["SHERRY_WORKSPACE_DIR"] = str(eval_workspace)
    import config.path  # noqa: F401 - hydrates env before model key check
    import agent.core  # noqa: F401

    pin_eval_budget(0)
    pin_eval_temperature()
    if not os.getenv("MAIN_LLM_API_KEY", "").strip():
        print(
            f"[evals] {SUITE} SKIPPED: MAIN_LLM_API_KEY is not configured "
            "(a skipped suite is not a pass)",
            flush=True,
        )
        raise SystemExit(3)
    _enable_desktop(str(options.get("backend") or ""))
    sandbox = EvalSandbox(results_dir)
    sandbox.apply()
    os.environ["SANDBOX_POLICY"] = "auto"
    started = time.monotonic()
    results: list[dict[str, Any]] = []
    trace = open_trace(results_dir, SUITE, results_dir.name)
    install_tool_ledger(ToolCallLedger())
    try:
        harness._seed_persona(eval_workspace)
        harness.init_agent()
        _install_desktop_only_gate()
        if "desktop" not in harness._main_tool_names():
            print("[evals] HARNESS FAILURE: desktop tool is not registered", flush=True)
            raise SystemExit(2)
        from agent.tools.desktop._service import reset_backend

        reset_backend()
        backend_name, semantic_available = _backend_summary()
        trace.emit(
            "run_start",
            dataset=dataset_label,
            backend=backend_name,
            semantic_available=semantic_available,
            approval_disabled=True,
            selected=[task.task_id for task in tasks],
            environment=environment_info(str(options.get("backend") or "")),
        )
        for task in tasks:
            result = await _run_task(
                task,
                eval_workspace=eval_workspace,
                results_dir=results_dir,
                options=options,
                semantic_available=semantic_available,
                backend_name=backend_name,
                trace=trace,
            )
            results.append(result)
            print(
                f"[evals] {result['id']}: status={result['status']} "
                f"verified={result['verified']} backend={result.get('backend', backend_name)} "
                f"reason={result['reason'][:100]!r}",
                flush=True,
            )
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 - setup bugs are harness failures
        traceback.print_exc()
        raise SystemExit(2) from None
    finally:
        uninstall_tool_ledger()
        sandbox.restore()
        sandbox.close_aiosqlite_connections()
    report = _build_report(
        run_id=results_dir.name,
        results_dir=results_dir,
        dataset_label=dataset_label,
        tasks=tasks,
        results=results,
        backend_name=backend_name,
        semantic_available=semantic_available,
        started=started,
        options=options,
    )
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "eval_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    trace.emit(
        "run_end",
        aggregate=report["aggregate"],
        task_statuses={row["id"]: row.get("status") for row in results},
    )
    trace.close()
    print(f"[evals] {SUITE} aggregate: {report['aggregate']}", flush=True)
    print(f"[evals] report: {results_dir}", flush=True)
    print(f"[evals] trace: {results_dir / 'trace.jsonl'}", flush=True)
    return report


def main(argv: list[str] | None = None, *, results_dir: Path | None = None) -> dict[str, Any]:
    """CLI entry: dry-run validates; otherwise run the host desktop suite."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == SUITE:
        args_list = args_list[1:]
    options = _parse_args(args_list)
    tasks, dataset_label = _resolve_tasks(options)
    selected = _select(tasks, options)
    if options["dry_run"]:
        return _validate_dry_run(selected, str(options.get("backend") or ""))
    external_bench.maybe_reexec(_REEXEC_MARKER, Path(__file__))
    _apply_backend_option(str(options.get("backend") or ""))
    out_dir = _report_path(results_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    _enable_desktop(str(options.get("backend") or ""))
    try:
        return asyncio.run(_run_host(selected, options, dataset_label, out_dir))
    except SystemExit as exc:
        if exc.code == 3:
            shutil.rmtree(out_dir, ignore_errors=True)
        raise


if __name__ == "__main__":
    main()
