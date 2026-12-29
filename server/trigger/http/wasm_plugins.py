"""Management endpoints for user-installed WASM plugins."""

from __future__ import annotations

import asyncio
import json

from server.service import wasm_plugin_service as service
from server.trigger.core import app
from server.trigger.http.helpers import bad_request, failure_detail, not_found, ok, read_body


def _upload_request_info(request: object) -> tuple[bytes | None, bytes | None, str]:
    """Extract (manifest_bytes, module_bytes, name) from a Robyn multipart request.

    Robyn keys ``request.files`` by the multipart *filename*, so we identify
    parts by their filename ("plugin.json" / "*.wasm") rather than field name.
    """
    files = getattr(request, "files", None) or {}
    form_data = getattr(request, "form_data", None) or {}
    manifest_bytes: bytes | None = None
    module_bytes: bytes | None = None
    for filename, content in files.items():
        lower = str(filename).lower()
        data = content if isinstance(content, bytes) else str(content).encode("utf-8")
        if lower == "plugin.json":
            manifest_bytes = data
        elif lower.endswith(".wasm"):
            module_bytes = data
    name = str(form_data.get("name", "") or "").strip()
    return manifest_bytes, module_bytes, name


@app.get("/wasm-plugins")
async def list_wasm_plugins_handler(request):  # noqa: ARG001
    plugins = await asyncio.to_thread(service.list_plugins)
    return ok({"plugins": plugins, "success": True})


@app.get("/wasm-plugins/<name>")
async def get_wasm_plugin_handler(request, path_params):
    name = str(path_params.get("name", ""))
    try:
        detail = await asyncio.to_thread(service.get_plugin, name)
    except service.WasmPluginError as exc:
        return not_found(str(exc))
    return ok({"success": True, **detail})


@app.post("/wasm-plugins/upload")
async def upload_wasm_plugin_handler(request):
    manifest_bytes, module_bytes, name = _upload_request_info(request)
    if not manifest_bytes or not module_bytes:
        return bad_request("Both plugin.json and a .wasm module are required")
    try:
        payload = json.loads(manifest_bytes.decode("utf-8"))
        name = name or str(payload.get("name", ""))
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        return bad_request("plugin.json is not valid JSON")
    if not name:
        return bad_request("Plugin name is required")
    try:
        result = await asyncio.to_thread(service.upload_plugin, name, manifest_bytes, module_bytes)
    except service.WasmPluginError as exc:
        return bad_request(str(exc))
    except Exception as exc:  # noqa: BLE001 — internal failures stay server-side
        return bad_request(failure_detail(exc))
    return ok(result)


@app.post("/wasm-plugins/<name>/toggle")
async def toggle_wasm_plugin_handler(request, path_params):
    name = str(path_params.get("name", ""))
    body = read_body(request)
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        return bad_request("enabled must be a boolean")
    try:
        result = await asyncio.to_thread(service.set_enabled, name, body["enabled"])
    except service.WasmPluginError as exc:
        return not_found(str(exc))
    return ok(result)


@app.delete("/wasm-plugins/<name>")
async def delete_wasm_plugin_handler(request, path_params):  # noqa: ARG001
    name = str(path_params.get("name", ""))
    deleted = await asyncio.to_thread(service.delete_plugin, name)
    if not deleted:
        return not_found(f"Plugin '{name}' not found")
    return ok({"success": True, "name": name})


@app.post("/wasm-plugins/<name>/test")
async def test_wasm_plugin_handler(request, path_params):
    name = str(path_params.get("name", ""))
    body = read_body(request) or {}
    args = body.get("args", {}) if isinstance(body, dict) else {}
    if not isinstance(args, dict):
        return bad_request("args must be an object")
    try:
        result = await asyncio.to_thread(service.test_plugin, name, args)
    except service.WasmPluginError as exc:
        return not_found(str(exc))
    return ok(result)
