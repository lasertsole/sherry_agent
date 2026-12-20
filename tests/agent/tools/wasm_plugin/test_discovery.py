"""Discovery tests: skip incomplete plugins, honour enable-state, validate manifest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.tools.wasm_plugin.discovery import (
    discover_wasm_plugins,
    load_plugin,
    read_state,
    validate_manifest,
    validate_module,
)

pytestmark = [pytest.mark.unit]

FIXTURES = Path(__file__).parent / "fixtures"


def _write_plugin(root: Path, name: str, *, module: bool = True, manifest=None) -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    if module:
        (directory / "module.wasm").write_bytes((FIXTURES / "echo.wasm").read_bytes())
    (directory / "plugin.json").write_text(
        json.dumps(
            manifest
            or {
                "name": name,
                "description": "test",
                "args_schema": {"type": "object", "properties": {}},
                "module": "module.wasm",
            }
        ),
        encoding="utf-8",
    )
    return directory


def test_discover_empty_dir(tmp_path: Path) -> None:
    assert discover_wasm_plugins(tmp_path) == []


def test_discover_one_plugin(tmp_path: Path) -> None:
    _write_plugin(tmp_path, "echo")
    entries = discover_wasm_plugins(tmp_path)
    assert len(entries) == 1
    assert entries[0].name == "echo"
    assert entries[0].plugin is not None
    assert entries[0].error is None


def test_discover_skips_incomplete_plugin(tmp_path: Path) -> None:
    _write_plugin(tmp_path, "broken", module=False)
    entries = discover_wasm_plugins(tmp_path)
    assert len(entries) == 1
    assert entries[0].error is not None
    assert "module not found" in entries[0].error


def test_discover_reports_bad_manifest(tmp_path: Path) -> None:
    _write_plugin(
        tmp_path,
        "bad",
        manifest={"name": "bad", "description": "", "args_schema": {"type": "object"}},
    )
    entries = discover_wasm_plugins(tmp_path)
    assert entries[0].error and "description" in entries[0].error


def test_disabled_plugin_is_marked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_plugin(tmp_path, "echo")
    import agent.tools.wasm_plugin.discovery as disc

    monkeypatch.setattr(disc, "STATE_FILE", tmp_path / ".state.json")
    (tmp_path / ".state.json").write_text(
        json.dumps({"plugins": {"echo": {"enabled": False}}}), encoding="utf-8"
    )
    entries = discover_wasm_plugins(tmp_path)
    assert entries[0].enabled is False
    assert entries[0].plugin is not None


def test_read_state_fail_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.tools.wasm_plugin.discovery as disc

    state = tmp_path / ".state.json"
    state.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(disc, "STATE_FILE", state)
    assert read_state() == {}


def test_validate_manifest_rejects_traversal_name() -> None:
    with pytest.raises(ValueError):
        validate_manifest(
            {"name": "../evil", "description": "x", "args_schema": {"type": "object"}}
        )


def test_validate_module_rejects_non_wasm(tmp_path: Path) -> None:
    fake = tmp_path / "module.wasm"
    fake.write_bytes(b"not a wasm module at all")
    with pytest.raises(ValueError, match="magic"):
        validate_module(fake)


def test_validate_module_rejects_oversize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from config.features import WASM_PLUGINS

    monkeypatch.setitem(WASM_PLUGINS, "max_module_bytes", 10)
    fake = tmp_path / "module.wasm"
    fake.write_bytes((FIXTURES / "echo.wasm").read_bytes())
    with pytest.raises(ValueError, match="exceeds"):
        validate_module(fake)


def test_load_plugin(tmp_path: Path) -> None:
    _write_plugin(tmp_path, "echo")
    plugin = load_plugin("echo", tmp_path)
    assert plugin.name == "echo"
