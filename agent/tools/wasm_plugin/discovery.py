"""Discovery of WASM plugins dropped into ``APP_HOME/wasm_plugins/<name>/``.

Mirrors MCP's failure-isolation contract: a malformed plugin is reported with
an ``error`` (never silently dropped), while ``build_wasm_tools`` logs and
skips it. The state file (``.state.json``) stores per-plugin ``enabled`` flags
written by the management API; a missing entry defaults to enabled.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Mapping

from config import WASM_PLUGINS_DIR
from config.features import WASM_PLUGINS
from config.path import validate_expert_id

from .host import WasmPlugin

STATE_FILE = WASM_PLUGINS_DIR / ".state.json"
WASM_MAGIC = b"\x00asm"


@dataclass(frozen=True)
class DiscoveredPlugin:
    """Discovery result: exactly one of ``plugin`` / ``error`` is set."""

    name: str
    directory: Path
    plugin: WasmPlugin | None = None
    error: str | None = None
    enabled: bool = True

    def __post_init__(self) -> None:
        if (self.plugin is None) == (self.error is None):
            raise ValueError("exactly one of plugin/error must be set")


def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def read_state() -> dict[str, Any]:
    """Read the enable/disable state file (fail-open: {} on any error)."""
    try:
        if not STATE_FILE.exists():
            return {}
        raw = _read_json(STATE_FILE)
        plugins = raw.get("plugins")
        return plugins if isinstance(plugins, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def validate_manifest(manifest: Mapping[str, Any]) -> str:
    """Validate a manifest and return its normalised plugin name."""
    name = str(manifest.get("name", "")).strip()
    if not name:
        raise ValueError("manifest.name is required")
    validate_expert_id(name)  # shared 1-64 char whitelist; blocks traversal
    if not str(manifest.get("description", "")).strip():
        raise ValueError("manifest.description is required")
    schema = manifest.get("args_schema")
    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        raise ValueError("manifest.args_schema must be an object JSON Schema")
    return name


def validate_module(module_path: Path) -> None:
    """Reject non-WASM or oversized modules before compilation."""
    if not module_path.is_file():
        raise ValueError(f"module not found: {module_path.name}")
    size = module_path.stat().st_size
    if size <= 0 or size > int(WASM_PLUGINS["max_module_bytes"]):
        raise ValueError(
            f"module size {size} exceeds the {WASM_PLUGINS['max_module_bytes']} byte limit"
        )
    with module_path.open("rb") as handle:
        if handle.read(4) != WASM_MAGIC:
            raise ValueError("module has no WASM magic header (\\0asm)")


def discover_wasm_plugins(
    plugins_dir: Path | None = None,
) -> list[DiscoveredPlugin]:
    """Scan ``plugins_dir/*/plugin.json`` and load each plugin independently."""
    root = plugins_dir or WASM_PLUGINS_DIR
    if not root.exists():
        return []
    state = read_state()
    results: list[DiscoveredPlugin] = []
    for manifest_path in sorted(root.glob("*/plugin.json")):
        directory = manifest_path.parent
        name = directory.name
        try:
            manifest = _read_json(manifest_path)
            name = validate_manifest(manifest)
            module_name = str(manifest.get("module", "module.wasm"))
            # module must be a single path segment inside the plugin dir
            if Path(module_name).name != module_name or module_name in ("", ".", ".."):
                raise ValueError("manifest.module must be a file name, not a path")
            module_path = directory / module_name
            validate_module(module_path)
            plugin = WasmPlugin.from_manifest(manifest, module_path)
            enabled = bool(state.get(name, {}).get("enabled", True))
            results.append(
                DiscoveredPlugin(name=name, directory=directory, plugin=plugin, enabled=enabled)
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            results.append(
                DiscoveredPlugin(name=name, directory=directory, error=str(exc), enabled=False)
            )
    return results


def load_plugin(name: str, plugins_dir: Path | None = None) -> WasmPlugin:
    """Load one plugin by name for management/test operations."""
    validate_expert_id(name)
    root = plugins_dir or WASM_PLUGINS_DIR
    directory = root / name
    manifest = _read_json(directory / "plugin.json")
    validate_manifest(manifest)
    module_path = directory / str(manifest.get("module", "module.wasm"))
    validate_module(module_path)
    return WasmPlugin.from_manifest(manifest, module_path)


__all__ = [
    "DiscoveredPlugin",
    "STATE_FILE",
    "WASM_MAGIC",
    "discover_wasm_plugins",
    "load_plugin",
    "read_state",
    "validate_manifest",
    "validate_module",
]
