"""Management operations for user-installed WASM plugins.

Pure functions + module-level constants (same shape as asset_library_service):
the trigger layer owns HTTP concerns and wraps blocking calls in
``asyncio.to_thread``. Every name crosses the shared whitelist before it
becomes a path segment; manifest/module validation is reused from discovery so
the UI cannot install a plugin the tool builder would later reject.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any
from collections.abc import Mapping

from config import WASM_PLUGINS_DIR
from config.path import validate_expert_id
from loguru import logger

from agent.tools.wasm_plugin.discovery import (
    STATE_FILE,
    WASM_MAGIC,
    validate_manifest,
    validate_module,
)
from config.features import WASM_PLUGINS

__all__ = [
    "WasmPluginError",
    "delete_plugin",
    "get_plugin",
    "list_plugins",
    "set_enabled",
    "test_plugin",
    "upload_plugin",
]


class WasmPluginError(ValueError):
    """A client-facing plugin management error."""


def _plugins_root() -> Path:
    return WASM_PLUGINS_DIR


def _state_file() -> Path:
    return STATE_FILE


def _read_state() -> dict[str, Any]:
    try:
        if not _state_file().exists():
            return {}
        raw = json.loads(_state_file().read_text(encoding="utf-8"))
        plugins = raw.get("plugins") if isinstance(raw, dict) else None
        return plugins if isinstance(plugins, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _write_state(state: Mapping[str, Any]) -> None:
    root = _plugins_root()
    root.mkdir(parents=True, exist_ok=True)
    target = _state_file()
    tmp = target.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"plugins": dict(state)}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    tmp.replace(target)


def _plugin_dir(name: str) -> Path:
    return _plugins_root() / validate_expert_id(name)


def _manifest_of(name: str) -> tuple[Path, dict[str, Any]]:
    directory = _plugin_dir(name)
    manifest_path = directory / "plugin.json"
    if not manifest_path.is_file():
        raise WasmPluginError(f"Plugin '{name}' not found")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise WasmPluginError(f"Plugin '{name}' has an invalid manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise WasmPluginError(f"Plugin '{name}' has an invalid manifest")
    return directory, manifest


def list_plugins() -> list[dict[str, Any]]:
    """List installed plugins with their manifest summary + enable state."""
    root = _plugins_root()
    if not root.exists():
        return []
    state = _read_state()
    plugins: list[dict[str, Any]] = []
    for manifest_path in sorted(root.glob("*/plugin.json")):
        directory = manifest_path.parent
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("manifest is not an object")
            name = validate_manifest(manifest)
            module_name = str(manifest.get("module", "module.wasm"))
            validate_module(directory / module_name)
            plugins.append(
                {
                    "name": name,
                    "version": str(manifest.get("version", "")),
                    "description": str(manifest.get("description", "")),
                    "language": str(manifest.get("language", "")),
                    "module": module_name,
                    "capabilities": manifest.get("capabilities", {}),
                    "metadata": manifest.get("metadata", {}),
                    "timeout_ms": manifest.get("timeout_ms"),
                    "enabled": bool(state.get(name, {}).get("enabled", True)),
                    "healthy": True,
                }
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            plugins.append(
                {
                    "name": directory.name,
                    "enabled": False,
                    "healthy": False,
                    "error": str(exc),
                }
            )
    return plugins


def get_plugin(name: str) -> dict[str, Any]:
    """Return the full manifest for one plugin."""
    _, manifest = _manifest_of(name)
    state = _read_state()
    return {
        "name": name,
        "manifest": manifest,
        "enabled": bool(state.get(name, {}).get("enabled", True)),
    }


def upload_plugin(
    name: str,
    manifest_bytes: bytes,
    module_bytes: bytes,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Install a plugin from raw upload bytes (validated before any write)."""
    name = validate_expert_id(name)
    if not manifest_bytes or not module_bytes:
        raise WasmPluginError("Both plugin.json and module.wasm are required")
    if len(module_bytes) > int(WASM_PLUGINS["max_module_bytes"]):
        raise WasmPluginError("WASM module exceeds the size limit")
    if module_bytes[:4] != WASM_MAGIC:
        raise WasmPluginError("WASM module has an invalid magic header")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise WasmPluginError(f"plugin.json is invalid: {exc}") from exc
    if not isinstance(manifest, dict):
        raise WasmPluginError("plugin.json must be an object")
    manifest_name = validate_manifest(manifest)
    if manifest_name != name:
        raise WasmPluginError("manifest.name must match the target plugin name")
    module_name = str(manifest.get("module", "module.wasm"))
    if Path(module_name).name != module_name or module_name in ("", ".", ".."):
        raise WasmPluginError("manifest.module must be a file name")

    directory = _plugin_dir(name)
    if directory.exists() and not overwrite:
        raise WasmPluginError(f"Plugin '{name}' already exists")
    staging = _plugins_root() / f".staging-{name}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        (staging / "plugin.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (staging / module_name).write_bytes(module_bytes)
        validate_module(staging / module_name)
        if directory.exists():
            shutil.rmtree(directory)
        staging.replace(directory)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {"success": True, "plugin": get_plugin(name)["manifest"]}


def set_enabled(name: str, enabled: bool) -> dict[str, Any]:
    """Persist the plugin's enable flag in the shared state file."""
    _plugin_dir(name)  # name whitelist
    _manifest_of(name)  # existence check
    state = _read_state()
    state[name] = {"enabled": bool(enabled)}
    _write_state(state)
    return {"success": True, "name": name, "enabled": bool(enabled)}


def delete_plugin(name: str) -> bool:
    """Remove a plugin directory and its state entry."""
    directory = _plugin_dir(name)
    if not directory.is_dir():
        return False
    shutil.rmtree(directory)
    state = _read_state()
    if name in state:
        del state[name]
        _write_state(state)
    return True


def test_plugin(name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Run one plugin in-process and return its result (management UI test run)."""
    from agent.tools.wasm_plugin.host import WasmPlugin, WasmPluginError as HostError

    _, manifest = _manifest_of(name)
    module_name = str(manifest.get("module", "module.wasm"))
    plugin = WasmPlugin.from_manifest(manifest, _plugin_dir(name) / module_name)
    try:
        plugin.warmup()
        result = plugin.invoke(dict(args or {}), session_id="", project_root=_plugins_root())
        return {"success": True, "result": result}
    except HostError as exc:
        logger.info("WASM plugin test run failed for {}: {}", name, exc)
        return {"success": False, "message": str(exc)}
