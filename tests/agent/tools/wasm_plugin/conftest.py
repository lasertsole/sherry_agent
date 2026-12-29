"""Shared fixtures for WASM plugin tests (offline, deterministic WAT fixtures)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent.tools.wasm_plugin.host import WasmPlugin

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def plugin_dir(tmp_path: Path) -> Path:
    root = tmp_path / "wasm_plugins"
    root.mkdir()
    return root


@pytest.fixture()
def make_plugin(plugin_dir: Path):
    """Write a plugin.json + fixture .wasm into an isolated plugins dir."""

    def _make(
        name: str,
        wasm_name: str = "echo.wasm",
        *,
        manifest_overrides: dict[str, Any] | None = None,
        root: Path | None = None,
    ) -> tuple[WasmPlugin, Path]:
        base = root or plugin_dir
        directory = base / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "module.wasm").write_bytes((FIXTURES / wasm_name).read_bytes())
        manifest: dict[str, Any] = {
            "name": name,
            "version": "1.0.0",
            "description": f"Test plugin {name}",
            "module": "module.wasm",
            "abi": "custom",
            "args_schema": {
                "type": "object",
                "properties": {"msg": {"type": "string"}},
                "required": ["msg"],
            },
            "capabilities": {},
            "timeout_ms": 3000,
        }
        if manifest_overrides:
            manifest.update(manifest_overrides)
        (directory / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        return WasmPlugin.from_manifest(manifest, directory / "module.wasm"), directory

    return _make


@pytest.fixture()
def project_root(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "data.txt").write_text('{"ok": true}', encoding="utf-8")
    return tmp_path
