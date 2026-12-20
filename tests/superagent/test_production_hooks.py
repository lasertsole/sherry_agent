"""Production registration of the twelve superagent loopback hooks.

Covers the seam that turns ``/internal/superagent/*`` from a probe-only surface
into a real dispatch chain: registration, spawn -> real run_id with ownership
fields, fail-open on backend errors, and the GET read aliases used by the side
process ``Sessions`` client.
"""

from __future__ import annotations

import asyncio

import pytest

from agent.tools.subagent.registry import clear as clear_registry
from agent.tools.subagent.registry import get_run
from agent.tools.subagent.spawn import core as spawn_core
from server.service import superagent_hooks
from server.trigger.http import superagent as loopback
from superagent.app.sessions import MAIN_SESSION_KEY

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


@pytest.fixture(autouse=True)
def _clean_hooks():
    loopback.clear_hooks()
    loopback.set_events_url("")
    yield
    loopback.clear_hooks()
    loopback.set_events_url("")


@pytest.fixture
def _captured_lane(monkeypatch):
    """Spawn for real (registry + run_id) but never launch an agent process."""
    captured: list[dict] = []

    async def _fake_lane(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(spawn_core, "_execute_subagent_with_lane", _fake_lane)
    clear_registry()
    yield captured
    clear_registry()


def _dispatch_and_settle(name: str, payload: dict) -> dict:
    """Dispatch on one loop and let the spawn's background lane task run.

    ``spawn_subagent_direct`` launches the lane via ``asyncio.create_task``;
    closing the loop with ``asyncio.run`` before that task is scheduled drops
    it (a race that only shows up under CI load).  Yield once so it lands.
    """

    async def _go():
        result = await loopback.dispatch(name, payload)
        await asyncio.sleep(0.01)
        return result

    return asyncio.run(_go())


def test_install_registers_all_twelve_hooks():
    superagent_hooks.install(loopback.register_hook)

    for name in superagent_hooks.HOOK_NAMES:
        # dispatch() reports handled=True only when a hook is registered.
        # Backend availability is a separate concern (fail-open keeps ok=False).
        result = asyncio.run(loopback.dispatch(name, {}))
        assert result["handled"] is True, name


def test_install_is_idempotent():
    superagent_hooks.install(loopback.register_hook)
    superagent_hooks.install(loopback.register_hook)
    result = asyncio.run(loopback.dispatch("session.exists", {"key": "x"}))
    assert result["handled"] is True
    assert "exists" in result


def test_missing_hook_stays_fail_open():
    result = asyncio.run(loopback.dispatch("spawn", {}))
    assert result == {"ok": True, "handled": False}


def test_spawn_returns_real_run_id_and_keeps_ownership(_captured_lane):
    superagent_hooks.install(loopback.register_hook)
    ticket_id = "t-abcdef0123456789"
    payload = {
        "requester_session_key": MAIN_SESSION_KEY,
        "functional_role": "executor",
        "step_model": "",
        "run_timeout_seconds": 1800,
        "cwd": "",
        "env": {"DSH_SUPERAGENT_TICKET": ticket_id, "DSH_SUPERAGENT_NAME": "fix-login"},
        "expects_completion_message": True,
        "label": ticket_id,
    }
    result = _dispatch_and_settle("spawn", payload)

    assert result["handled"] is True
    assert result["status"] == "accepted"
    run_id = result["run_id"]
    assert isinstance(run_id, str) and run_id

    run = get_run(run_id)
    assert run is not None
    assert run.label == ticket_id
    assert run.requester_session_key == MAIN_SESSION_KEY
    assert ticket_id in run.task
    assert "fix-login" in run.task
    assert _captured_lane and _captured_lane[-1]["run"].run_id == run_id


def test_spawn_without_label_synthesizes_task(_captured_lane):
    superagent_hooks.install(loopback.register_hook)
    result = _dispatch_and_settle("spawn", {"requester_session_key": MAIN_SESSION_KEY, "env": {}})
    assert result["status"] == "accepted"
    run = get_run(result["run_id"])
    assert run is not None
    assert "unlabelled" in run.task


def test_cancel_without_run_id_is_reported():
    superagent_hooks.install(loopback.register_hook)
    result = asyncio.run(loopback.dispatch("cancel", {}))
    assert result["ok"] is False
    assert result["error"] == "missing run_id"


def test_backend_error_is_fail_open(monkeypatch):
    superagent_hooks.install(loopback.register_hook)

    def _boom(payload):
        raise RuntimeError("backend down")

    monkeypatch.setitem(superagent_hooks._HANDLERS, "session.jobs", _boom)
    # Re-install so the guarded wrapper closes over the patched handler.
    superagent_hooks.install(loopback.register_hook)
    result = asyncio.run(loopback.dispatch("session.jobs", {"key": "x"}))
    assert result["handled"] is True
    assert result["ok"] is False
    assert result["error"] == "RuntimeError"
    assert result["hook"] == "session.jobs"


def test_add_messages_unknown_run_is_reported():
    superagent_hooks.install(loopback.register_hook)
    result = asyncio.run(
        loopback.dispatch("session.add_messages", {"run_id": "no-such-run", "messages": ["hi"]})
    )
    assert result["ok"] is False
    assert result["error"] == "unknown run_id"
