"""Real process crash: kill -9 a worker mid-turn, restart, heal the checkpoint."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = [pytest.mark.recovery, pytest.mark.system, pytest.mark.timeout(120)]

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKERS = Path(__file__).resolve().parent / "workers"


def _env(tmp_path: Path, session_id: str, marker: Path) -> dict[str, str]:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    return {
        **dict(os.environ),
        "SHERRY_HOME": str(home),
        "SHERRY_WORKSPACE_DIR": str(workspace),
        "RECOVERY_SESSION_ID": session_id,
        "RECOVERY_MARKER": str(marker),
        "MAIN_LLM_MAX_TOKEN": "200000",
        "AUXILIARY_LLM_MAX_TOKEN": "200000",
        "PYTHONPATH": str(REPO_ROOT),
    }


def _wait_for(path: Path, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file():
            return True
        time.sleep(0.2)
    return False


def test_kill9_mid_turn_then_restart_heals_the_checkpoint(
    tmp_path: Path, recovery_recorder
) -> None:
    session_id = "recovery-kill9"
    marker = tmp_path / "checkpoint-ready"
    env = _env(tmp_path, session_id, marker)
    worker = subprocess.Popen(
        [sys.executable, str(WORKERS / "crash_turn_worker.py")],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert _wait_for(marker, 60), "worker never wrote the checkpoint"
        os.killpg(os.getpgid(worker.pid), signal.SIGKILL)
    finally:
        try:
            worker.wait(timeout=30)
        except subprocess.TimeoutExpired:
            worker.kill()

    resumed = subprocess.run(
        [sys.executable, str(WORKERS / "resume_worker.py")],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert resumed.returncode == 0, resumed.stderr[-2000:]
    payload = json.loads(resumed.stdout.strip().splitlines()[-1])

    assert payload["dangling_before"] is True, "the killed turn left a dangling tool call"
    assert payload["healed_calls"] >= 1
    assert payload["marker_written"] is True
    assert payload["marker_present"] is True
    assert payload["dangling_after"] is False

    recovery_recorder.cover(
        "backend.process.kill9_mid_turn_resume",
        layer="backend",
        fault="worker SIGKILL with a dangling tool call",
        expected="restart heals the checkpoint and writes the interrupt marker",
    )
