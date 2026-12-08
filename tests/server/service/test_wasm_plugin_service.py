"""WASM plugin management service tests (isolated plugins dir)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import server.service.wasm_plugin_service as svc

pytestmark = [pytest.mark.unit]

FIXTURES = Path(__file__).parents[2] / "agent" / "tools" / "wasm_plugin" / "fixtures"


@pytest.fixture()
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "wasm_plugins"
    root.mkdir()
    state = root / ".state.json"
    monkeypatch.setattr(svc, "WASM_PLUGINS_DIR", root)
    monkeypatch.setattr(svc, "STATE_FILE", state)
    return root


def _manifest(name: str = "echo") -> bytes:
    return json.dumps(
        {
            "name": name,
            "version": "1.0.0",
            "description": "echo",
            "language": "rust",
            "module": "module.wasm",
            "args_schema": {"type": "object", "properties": {}},
            "capabilities": {},
        }
    ).encode("utf-8")


def _upload(root: Path, name: str = "echo") -> None:
    svc.upload_plugin(name, _manifest(name), (FIXTURES / "echo.wasm").read_bytes())


def test_list_empty(isolated: Path) -> None:
    assert svc.list_plugins() == []


def test_upload_and_list(isolated: Path) -> None:
    result = svc.upload_plugin("echo", _manifest(), (FIXTURES / "echo.wasm").read_bytes())
    assert result["success"] is True
    plugins = svc.list_plugins()
    assert [p["name"] for p in plugins] == ["echo"]
    assert plugins[0]["enabled"] is True


def test_upload_rejects_duplicate(isolated: Path) -> None:
    _upload(isolated)
    with pytest.raises(svc.WasmPluginError, match="already exists"):
        _upload(isolated)


def test_upload_rejects_bad_magic(isolated: Path) -> None:
    with pytest.raises(svc.WasmPluginError, match="magic"):
        svc.upload_plugin("echo", _manifest(), b"not wasm bytes")


def test_upload_rejects_name_mismatch(isolated: Path) -> None:
    with pytest.raises(svc.WasmPluginError, match="must match"):
        svc.upload_plugin("other", _manifest("echo"), (FIXTURES / "echo.wasm").read_bytes())


def test_upload_rejects_traversal_name(isolated: Path) -> None:
    with pytest.raises(ValueError):
        svc.upload_plugin("../evil", _manifest("evil"), (FIXTURES / "echo.wasm").read_bytes())


def test_toggle_persists(isolated: Path) -> None:
    _upload(isolated)
    result = svc.set_enabled("echo", False)
    assert result["enabled"] is False
    assert svc.list_plugins()[0]["enabled"] is False
    assert json.loads((isolated / ".state.json").read_text())["plugins"]["echo"]["enabled"] is False


def test_toggle_missing_plugin(isolated: Path) -> None:
    with pytest.raises(svc.WasmPluginError, match="not found"):
        svc.set_enabled("missing", True)


def test_delete(isolated: Path) -> None:
    _upload(isolated)
    svc.set_enabled("echo", False)
    assert svc.delete_plugin("echo") is True
    assert svc.list_plugins() == []
    assert svc.delete_plugin("echo") is False


def test_get_manifest(isolated: Path) -> None:
    _upload(isolated)
    detail = svc.get_plugin("echo")
    assert detail["name"] == "echo"
    assert detail["manifest"]["description"] == "echo"


def test_test_run(isolated: Path) -> None:
    _upload(isolated)
    result = svc.test_plugin("echo", {"msg": "hi"})
    assert result["success"] is True
    assert result["result"]["msg"] == "hi"


def test_test_run_failure_is_reported(isolated: Path) -> None:
    manifest = json.dumps(
        {
            "name": "trap",
            "description": "trap",
            "module": "module.wasm",
            "args_schema": {"type": "object", "properties": {}},
            "capabilities": {},
        }
    ).encode("utf-8")
    svc.upload_plugin("trap", manifest, (FIXTURES / "trap.wasm").read_bytes())
    result = svc.test_plugin("trap", {})
    assert result["success"] is False
    assert "message" in result
