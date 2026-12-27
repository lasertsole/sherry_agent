"""P1-5: ingress proxy failures bind ``tenant_id`` structurally.

The ingress has no session view (it proxies to a cell); ``tenant_id`` is the
correct trace primary key for its logs. Regression: the failure line carried
the tenant only in the message text, not in ``record.extra``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from loguru import logger

from fleet import ingress


class _FailingSession:
    """A context-manager session whose .request() raises a ClientError."""

    def request(self, *args, **kwargs):
        raise aiohttp.ClientError("cell unreachable")


class _FakeRequest:
    def __init__(self) -> None:
        self.app = {  # type: ignore[dict-item]
            ingress.CLIENT_KEY: _FailingSession(),
            ingress.CONFIG_KEY: SimpleNamespace(trust_forwarded=False),  # type: ignore[dict-item]
        }
        self.method = "GET"
        self.scheme = "http"
        self.rel_url = type("U", (), {"raw_path_qs": "/sessions", "query": {}})()
        self.headers: dict[str, str] = {}
        self.can_read_body = False
        self.content = None


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_http_proxy_failure_carries_tenant_id_in_extra(monkeypatch):
    captured: list[dict[str, Any]] = []

    def _sink(message):
        captured.append(message.record)

    cell = {"tenant_id": "tenant-x", "host": "127.0.0.1", "port": 1, "gateway_token": "t"}
    # _request_headers only needs a gateway token; the failure happens before
    # any session IO that matters.
    sink_id = logger.add(_sink, level="DEBUG", format="{message}")
    try:
        resp = await ingress._http_proxy(_FakeRequest(), cell)  # type: ignore[arg-type]
    finally:
        logger.remove(sink_id)

    assert resp.status == 502
    lines = [r for r in captured if "cell request failed" in r["message"]]
    assert lines, "failure log not captured"
    assert lines[-1]["extra"].get("tenant_id") == "tenant-x"
