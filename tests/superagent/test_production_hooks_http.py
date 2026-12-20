"""HTTP-level acceptance for the installed superagent loopback hooks."""

from __future__ import annotations

import pytest

pytest.importorskip("robyn.testing", reason="robyn.testing is unavailable")

from robyn.testing import TestClient as _TestClient  # noqa: E402

from agent.tools.subagent.registry import clear as clear_registry  # noqa: E402
from agent.tools.subagent.spawn import core as spawn_core  # noqa: E402
from server.service import superagent_hooks  # noqa: E402
from server.trigger.auth import TOKEN_HEADER, gateway_token  # noqa: E402
from server.trigger.core import app  # noqa: E402
from server.trigger.http import superagent as loopback  # noqa: E402
from superagent.app.sessions import MAIN_SESSION_KEY  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]
client = _TestClient(app)


@pytest.fixture(autouse=True)
def _installed(monkeypatch):
    loopback.clear_hooks()
    loopback.set_events_url("")
    captured: list[dict] = []

    async def _fake_lane(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(spawn_core, "_execute_subagent_with_lane", _fake_lane)
    clear_registry()
    superagent_hooks.install(loopback.register_hook)
    yield captured
    loopback.clear_hooks()
    clear_registry()


def _headers() -> dict[str, str]:
    return {TOKEN_HEADER: gateway_token()}


def test_all_twelve_routes_are_handled():
    paths = [
        ("/internal/superagent/spawn", {"requester_session_key": MAIN_SESSION_KEY}),
        ("/internal/superagent/cancel", {}),
        ("/internal/superagent/session/ensure", {"session_key": "s"}),
        ("/internal/superagent/session/exists", {"key": "s"}),
        ("/internal/superagent/session/inject", {"session_key": "s", "text": "hi"}),
        ("/internal/superagent/session/heal", {"session_key": "s"}),
        ("/internal/superagent/session/add_messages", {"session_key": "s", "messages": []}),
        ("/internal/superagent/session/truncate", {"session_key": "s", "after_turn": 0}),
        ("/internal/superagent/session/state", {"key": "s"}),
        ("/internal/superagent/session/jobs", {"key": "s"}),
        ("/internal/superagent/session/kill_job", {"session_key": "s", "job_id": "x"}),
        ("/internal/superagent/session/trajectory", {"key": "s"}),
    ]
    for path, body in paths:
        response = client.post(path, json_data=body, headers=_headers())
        assert response.status_code == 200, path
        assert response.json()["handled"] is True, path


def test_spawn_endpoint_returns_real_run_id():
    ticket_id = "t-1234abcd5678ef90"
    response = client.post(
        "/internal/superagent/spawn",
        json_data={
            "requester_session_key": MAIN_SESSION_KEY,
            "functional_role": "executor",
            "label": ticket_id,
            "env": {"DSH_SUPERAGENT_TICKET": ticket_id},
        },
        headers=_headers(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "accepted"
    assert body["run_id"]
    from agent.tools.subagent.registry import get_run

    run = get_run(body["run_id"])
    assert run is not None
    assert run.label == ticket_id
    assert run.requester_session_key == MAIN_SESSION_KEY


def test_get_read_aliases_match_sessions_client():
    """The side-process Sessions client reads state/jobs/trajectory via GET."""
    for path in (
        "/internal/superagent/session/state",
        "/internal/superagent/session/jobs",
        "/internal/superagent/session/trajectory",
    ):
        response = client.get(path, query_params={"key": MAIN_SESSION_KEY}, headers=_headers())
        assert response.status_code == 200, path
        body = response.json()
        assert body["handled"] is True, path
        assert body["ok"] is True, path


def test_get_jobs_alias_returns_jobs_key():
    response = client.get(
        "/internal/superagent/session/jobs",
        query_params={"key": MAIN_SESSION_KEY},
        headers=_headers(),
    )
    assert response.status_code == 200
    assert isinstance(response.json()["jobs"], list)
