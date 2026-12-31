#!/usr/bin/env python3
"""Start a disposable Xvfb desktop and verify the product pixel backend.

Commands:
    uv run --no-sync python scripts/dev/desktop_cua_env.py smoke
    uv run --no-sync python scripts/dev/desktop_cua_env.py smoke-semantic --display :117
    uv run --no-sync python scripts/dev/desktop_cua_env.py start --display :101
    uv run --no-sync python scripts/dev/desktop_cua_env.py status --display :101
    uv run --no-sync python scripts/dev/desktop_cua_env.py stop --display :101

The smoke command starts Xvfb + openbox on an isolated display, launches the
Tk fixture app from ``evals.desktop_cua.fixture_app``, and exercises
list_windows/focus_app/screenshot/type/press_key against a real output file.
``smoke-semantic`` re-execs under ``dbus-run-session``, launches the GTK fixture
from ``evals.desktop_cua.fixture_gtk``, and validates ``get_state``/``set_value``/
``check_state`` through the product's Linux AT-SPI backend. Everything is
cleaned up on exit and no existing desktop is touched.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_DISPLAY_RE = re.compile(r"^:\d+$")


def _display_args(display: str) -> str:
    if not _DISPLAY_RE.match(display):
        raise SystemExit(f"invalid display {display!r}; use :NN")
    return display


def _state_path(display: str) -> Path:
    return Path(tempfile.gettempdir()) / f"sherry-cua-env-{display.lstrip(':')}.json"


def display_ready(display: str) -> bool:
    """Whether the display accepts a simple X11 probe."""
    probe = shutil.which("xdpyinfo")
    if probe is None:
        return False
    completed = subprocess.run(
        [probe, "-display", display],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return completed.returncode == 0


def _require_tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise SystemExit(f"{name} is required for the CUA environment but is not on PATH")
    return path


def _write_minimal_openbox_config(directory: Path) -> Path:
    """Write an openbox config with no root menu/keybindings/launchers.

    The host default openbox menu exposes terminal and file-manager launchers,
    which let a CUA model escape the task fixture through the desktop itself.
    """
    directory.mkdir(parents=True, exist_ok=True)
    menu = directory / "menu.xml"
    menu.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<openbox_menu xmlns="http://openbox.org/3.4/menu"></openbox_menu>\n',
        encoding="utf-8",
    )
    rc = directory / "rc.xml"
    rc.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<openbox_config xmlns="http://openbox.org/3.4/rc">\n'
        "  <resistance><strength>0</strength></resistance>\n"
        "  <focus><followMouse>no</followMouse><focusNew>yes</focusNew></focus>\n"
        f"  <menu><file>{menu}</file><hideDelay>0</hideDelay></menu>\n"
        "  <keyboard></keyboard>\n"
        "  <mouse></mouse>\n"
        "</openbox_config>\n",
        encoding="utf-8",
    )
    return rc


def _openbox_command(openbox: str, config: Path) -> list[str]:
    return [openbox, "--sm-disable", "--config-file", str(config)]


@contextmanager
def virtual_desktop(
    display: str = ":101", geometry: str = "1280x800x24"
) -> Iterator[dict[str, Any]]:
    """Start a private Xvfb + minimal openbox pair and tear both down afterwards."""
    _display_args(display)
    xvfb = _require_tool("Xvfb")
    openbox = _require_tool("openbox")
    with tempfile.TemporaryDirectory(prefix="sherry-cua-env-") as tmp:
        root = Path(tmp)
        xvfb_log = (root / "xvfb.log").open("wb")
        openbox_log = (root / "openbox.log").open("wb")
        openbox_config = _write_minimal_openbox_config(root / "openbox")
        xvfb_proc = subprocess.Popen(
            [xvfb, display, "-screen", "0", geometry, "-nolock", "-noreset"],
            stdout=xvfb_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        openbox_proc: subprocess.Popen[bytes] | None = None
        try:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not display_ready(display):
                if xvfb_proc.poll() is not None:
                    raise RuntimeError(
                        f"Xvfb exited early ({xvfb_proc.returncode}); see {xvfb_log.name}"
                    )
                time.sleep(0.1)
            if not display_ready(display):
                raise RuntimeError(f"display {display} did not become ready")
            openbox_proc = subprocess.Popen(
                _openbox_command(openbox, openbox_config),
                env={**os.environ, "DISPLAY": display},
                stdout=openbox_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            time.sleep(0.5)
            yield {"display": display, "tmp": root, "xvfb": xvfb_proc, "openbox": openbox_proc}
        finally:
            if openbox_proc is not None:
                _terminate_group(openbox_proc)
            _terminate_group(xvfb_proc)
            xvfb_log.close()
            openbox_log.close()


def _terminate_group(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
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


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def cmd_smoke(args: argparse.Namespace) -> dict[str, Any]:
    """Run a full pixel-backend smoke test on a private display."""
    display = _display_args(args.display)
    with virtual_desktop(display) as env:
        os.environ["DISPLAY"] = display
        output = env["tmp"] / "note.txt"
        ready = env["tmp"] / "ready"
        app = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "evals.desktop_cua.fixture_app",
                "--output",
                str(output),
                "--title",
                "Sherry Notes",
                "--ready-file",
                str(ready),
            ],
            cwd=str(REPO_ROOT),
            env={**os.environ, "DISPLAY": display},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not ready.is_file():
                if app.poll() is not None:
                    raise RuntimeError(f"fixture app exited early ({app.returncode})")
                time.sleep(0.1)
            if not ready.is_file():
                raise RuntimeError("fixture app did not create its ready file")
            from config.features import DESKTOP_AGENT

            DESKTOP_AGENT["enabled"] = 1
            DESKTOP_AGENT["require_approval"] = 0
            DESKTOP_AGENT["backend_hint"] = "pixel"
            from agent.tools.desktop._service import DesktopService, reset_backend

            reset_backend()
            service = DesktopService()

            async def run() -> dict[str, Any]:
                windows = await service.list_windows("Sherry Notes")
                focused = await service.focus_app("Sherry Notes")
                screenshot = await service.screenshot()
                typed = await service.type("hello from xvfb")
                saved = await service.press_key("s", ("ctrl",))
                await asyncio.sleep(0.4)
                text = output.read_text(encoding="utf-8") if output.is_file() else ""
                return {
                    "windows": windows,
                    "focused": focused,
                    "screenshot": str(screenshot)[:160],
                    "typed": typed,
                    "saved": saved,
                    "artifact_text": text,
                    "verified": "hello from xvfb" in text,
                }

            report = asyncio.run(run())
            if not report["verified"]:
                raise RuntimeError(f"artifact verification failed: {report['artifact_text']!r}")
        finally:
            _terminate_group(app)
    return report


def cmd_smoke_semantic(args: argparse.Namespace) -> dict[str, Any]:
    """Run a GTK + AT-SPI semantic backend smoke test on a private display."""
    if os.environ.get("_SHERRY_CUA_SEMANTIC_CHILD") != "1":
        dbus_runner = _require_tool("dbus-run-session")
        env = {**os.environ, "_SHERRY_CUA_SEMANTIC_CHILD": "1"}
        env.pop("NO_AT_BRIDGE", None)
        os.execve(
            dbus_runner,
            [dbus_runner, "--", sys.executable, __file__, *sys.argv[1:]],
            env,
        )
    os.environ.pop("NO_AT_BRIDGE", None)
    display = _display_args(args.display)
    with virtual_desktop(display):
        os.environ["DISPLAY"] = display
        output = Path(tempfile.mkdtemp(prefix="sherry-cua-semantic-")) / "note.txt"
        ready = output.with_name("ready")
        app = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "evals.desktop_cua.fixture_gtk",
                "--output",
                str(output),
                "--title",
                "Sherry Form",
                "--initial",
                "Title\n",
                "--ready-file",
                str(ready),
            ],
            cwd=str(REPO_ROOT),
            env={k: v for k, v in os.environ.items() if k != "NO_AT_BRIDGE"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not ready.is_file():
                if app.poll() is not None:
                    raise RuntimeError(f"GTK fixture exited early ({app.returncode})")
                time.sleep(0.1)
            if not ready.is_file():
                raise RuntimeError("GTK fixture did not create its ready file")
            from config.features import DESKTOP_AGENT

            DESKTOP_AGENT["enabled"] = 1
            DESKTOP_AGENT["require_approval"] = 0
            DESKTOP_AGENT["backend_hint"] = "linux"
            from agent.tools.desktop._service import DesktopService, reset_backend

            reset_backend()
            service = DesktopService()

            async def run() -> dict[str, Any]:
                apps = await service.list_apps()
                windows = await service.list_windows("Sherry Form")
                state = await service.get_state("Sherry Form")
                import re

                match = re.search(r"\[e(\d+)\] tag=text «Title»", state)
                if match is None:
                    raise RuntimeError(f"Title entry missing from AT-SPI state: {state!r}")
                index = int(match.group(1))
                updated = await service.set_value("Sherry Form", index, "Quarterly plan")
                after = await service.get_state("Sherry Form")
                check = await service.check_state("Sherry Form", index, "visible")
                return {
                    "apps": apps,
                    "windows": windows,
                    "state": state,
                    "updated": updated,
                    "after": after,
                    "check": check,
                    "verified": "Quarterly plan" in after and "visible=true" in check,
                }

            report = asyncio.run(run())
            if not report["verified"]:
                raise RuntimeError(f"semantic verification failed: {report!r}")
        finally:
            _terminate_group(app)
            for path in (output, ready):
                path.unlink(missing_ok=True)
            output.parent.rmdir()
    return report


def cmd_start(args: argparse.Namespace) -> dict[str, Any]:
    """Start Xvfb + openbox for interactive eval runs and record their PIDs."""
    display = _display_args(args.display)
    if display_ready(display):
        return {"display": display, "status": "already_running"}
    xvfb = _require_tool("Xvfb")
    openbox = _require_tool("openbox")
    state = _state_path(display)
    log_dir = Path(tempfile.gettempdir()) / f"sherry-cua-env-{display.lstrip(':')}"
    log_dir.mkdir(parents=True, exist_ok=True)
    xvfb_proc = subprocess.Popen(
        [xvfb, display, "-screen", "0", args.geometry, "-nolock", "-noreset"],
        stdout=(log_dir / "xvfb.log").open("wb"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline and not display_ready(display):
        time.sleep(0.1)
    if not display_ready(display):
        _terminate_group(xvfb_proc)
        raise SystemExit(f"failed to start display {display}; see {log_dir / 'xvfb.log'}")
    openbox_config = _write_minimal_openbox_config(log_dir / "openbox")
    openbox_proc = subprocess.Popen(
        _openbox_command(openbox, openbox_config),
        env={**os.environ, "DISPLAY": display},
        stdout=(log_dir / "openbox.log").open("wb"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    time.sleep(0.5)
    payload = {
        "display": display,
        "xvfb_pid": xvfb_proc.pid,
        "openbox_pid": openbox_proc.pid,
        "log_dir": str(log_dir),
        "openbox_config": str(openbox_config),
    }
    state.write_text(json.dumps(payload), encoding="utf-8")
    return {"status": "started", **payload}


def cmd_status(args: argparse.Namespace) -> dict[str, Any]:
    """Report whether the recorded virtual desktop is still alive."""
    display = _display_args(args.display)
    state = _state_path(display)
    payload: dict[str, Any] = {}
    if state.is_file():
        try:
            payload = json.loads(state.read_text(encoding="utf-8"))
        except ValueError:
            payload = {}
    xvfb_alive = _pid_alive(int(payload.get("xvfb_pid") or 0))
    return {
        "display": display,
        "ready": display_ready(display),
        "xvfb_alive": xvfb_alive,
        **payload,
    }


def cmd_stop(args: argparse.Namespace) -> dict[str, Any]:
    """Stop the processes recorded for a started virtual display."""
    display = _display_args(args.display)
    state = _state_path(display)
    if not state.is_file():
        return {"display": display, "status": "not_running"}
    payload = json.loads(state.read_text(encoding="utf-8"))
    for key in ("openbox_pid", "xvfb_pid"):
        pid = int(payload.get(key) or 0)
        if pid > 0 and _pid_alive(pid):
            try:
                os.killpg(pid, signal.SIGTERM)
            except OSError:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
    state.unlink(missing_ok=True)
    return {"display": display, "status": "stopped"}


def main(argv: list[str] | None = None) -> int:
    """CLI entry."""
    parser = argparse.ArgumentParser(description="Disposable CUA eval desktop helper")
    sub = parser.add_subparsers(dest="command", required=True)
    smoke = sub.add_parser("smoke", help="start a private display and run the pixel smoke test")
    smoke.add_argument("--display", default=":101")
    start = sub.add_parser("start", help="start Xvfb + openbox and leave them running")
    start.add_argument("--display", default=":101")
    start.add_argument("--geometry", default="1280x800x24")
    status = sub.add_parser("status", help="show the virtual desktop status")
    status.add_argument("--display", default=":101")
    stop = sub.add_parser("stop", help="stop a started virtual desktop")
    stop.add_argument("--display", default=":101")
    semantic = sub.add_parser(
        "smoke-semantic", help="start a private display and run the GTK/AT-SPI smoke test"
    )
    semantic.add_argument("--display", default=":101")
    args = parser.parse_args(argv)
    handlers = {
        "smoke": cmd_smoke,
        "smoke-semantic": cmd_smoke_semantic,
        "start": cmd_start,
        "status": cmd_status,
        "stop": cmd_stop,
    }
    report = handlers[args.command](args)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if args.command not in ("smoke", "smoke-semantic") or report.get("verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
