"""WASM plugin management route tests (fake Robyn requests, no live server)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import server.service.wasm_plugin_service as service
import server.trigger.http.wasm_plugins as routes
from tests.server.conftest import http_response

pytestmark = [pytest.mark.unit]

FIXTURES = Path(__file__).parents[3] / "agent" / "tools" / "wasm_plugin" / "fixtures"


class _JsonRequest:
    def __init__(self, body: dict[str, Any] | None = None) -> None:
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body or {}


class _UploadRequest:
    def __init__(self, files: dict[str, bytes], form: dict[str, str]) -> None:
        self.files = files
        self.form_data = form


@pytest.fixture()
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "wasm_plugins"
    root.mkdir()
    monkeypatch.setattr(service, "WASM_PLUGINS_DIR", root)
    monkeypatch.setattr(service, "STATE_FILE", root / ".state.json")
    return root


def _body(response: Any) -> dict[str, Any]:
    return json.loads(response.description)


def _install(root: Path, name: str = "echo") -> None:
    manifest = json.dumps(
        {
            "name": name,
            "description": "echo",
            "module": "module.wasm",
            "args_schema": {"type": "object", "properties": {}},
            "capabilities": {},
        }
    ).encode("utf-8")
    service.upload_plugin(name, manifest, (FIXTURES / "echo.wasm").read_bytes())


def test_list_route(isolated: Path) -> None:
    _install(isolated)
    response = http_response(routes.list_wasm_plugins_handler(_JsonRequest()))
    assert response.status_code == 200
    assert _body(response)["plugins"][0]["name"] == "echo"


def test_get_route(isolated: Path) -> None:
    _install(isolated)
    response = http_response(routes.get_wasm_plugin_handler(_JsonRequest(), {"name": "echo"}))
    assert response.status_code == 200
    assert _body(response)["manifest"]["name"] == "echo"


def test_get_route_not_found(isolated: Path) -> None:
    response = http_response(routes.get_wasm_plugin_handler(_JsonRequest(), {"name": "missing"}))
    assert response.status_code == 404


def test_upload_route(isolated: Path) -> None:
    manifest = json.dumps(
        {
            "name": "echo",
            "description": "echo",
            "module": "module.wasm",
            "args_schema": {"type": "object", "properties": {}},
            "capabilities": {},
        }
    ).encode("utf-8")
    response = http_response(
        routes.upload_wasm_plugin_handler(
            _UploadRequest(
                {"plugin.json": manifest, "module.wasm": (FIXTURES / "echo.wasm").read_bytes()},
                {"name": "echo"},
            )
        )
    )
    assert response.status_code == 200
    assert _body(response)["success"] is True


def test_upload_route_missing_module(isolated: Path) -> None:
    response = http_response(
        routes.upload_wasm_plugin_handler(_UploadRequest({"plugin.json": b"{}"}, {}))
    )
    assert response.status_code == 400


def test_toggle_route(isolated: Path) -> None:
    _install(isolated)
    response = http_response(
        routes.toggle_wasm_plugin_handler(_JsonRequest({"enabled": False}), {"name": "echo"})
    )
    assert response.status_code == 200
    assert _body(response)["enabled"] is False


def test_toggle_route_requires_bool(isolated: Path) -> None:
    _install(isolated)
    response = http_response(
        routes.toggle_wasm_plugin_handler(_JsonRequest({"enabled": "yes"}), {"name": "echo"})
    )
    assert response.status_code == 400


def test_delete_route(isolated: Path) -> None:
    _install(isolated)
    response = http_response(routes.delete_wasm_plugin_handler(_JsonRequest(), {"name": "echo"}))
    assert response.status_code == 200
    assert service.list_plugins() == []


def test_delete_route_not_found(isolated: Path) -> None:
    response = http_response(routes.delete_wasm_plugin_handler(_JsonRequest(), {"name": "missing"}))
    assert response.status_code == 404


def test_test_route(isolated: Path) -> None:
    _install(isolated)
    response = http_response(
        routes.test_wasm_plugin_handler(_JsonRequest({"args": {"msg": "hi"}}), {"name": "echo"})
    )
    assert response.status_code == 200
    assert _body(response)["success"] is True
    assert _body(response)["result"]["msg"] == "hi"


def test_test_route_invalid_args(isolated: Path) -> None:
    _install(isolated)
    response = http_response(
        routes.test_wasm_plugin_handler(_JsonRequest({"args": []}), {"name": "echo"})
    )
    assert response.status_code == 400
