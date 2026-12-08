"""Host invocation tests: custom ABI, WASI stdio, fuel/memory/timeout, traps."""

from __future__ import annotations

import pytest

from agent.tools.wasm_plugin.host import WasmPlugin, WasmPluginError

pytestmark = [pytest.mark.unit]


def test_custom_abi_returns_echo(make_plugin, project_root: object) -> None:
    plugin, _ = make_plugin("echo")
    result = plugin.invoke({"msg": "hello"}, project_root=project_root)  # type: ignore[arg-type]
    assert result["msg"] == "hello"
    assert result["_wasm"]["plugin"] == "echo"
    assert result["_wasm"]["fuel_remaining"] > 0


def test_wasi_stdio_returns_stdout(make_plugin, project_root: object) -> None:
    plugin, _ = make_plugin(
        "stdio",
        "stdio.wasm",
        manifest_overrides={"abi": "wasi_stdio"},
    )
    result = plugin.invoke({}, project_root=project_root)  # type: ignore[arg-type]
    assert result == {"from": "wasi", "_wasm": result["_wasm"]}


def test_read_file_within_grant(make_plugin, project_root: object) -> None:
    plugin, _ = make_plugin(
        "reader",
        "read_file.wasm",
        manifest_overrides={"capabilities": {"fs_read": ["/src/data.txt"]}},
    )
    result = plugin.invoke({}, project_root=project_root)  # type: ignore[arg-type]
    assert result == {"ok": True, "_wasm": result["_wasm"]}


def test_read_file_outside_grant_is_denied(make_plugin, project_root: object) -> None:
    plugin, _ = make_plugin(
        "reader",
        "read_file.wasm",
        manifest_overrides={"capabilities": {"fs_read": ["/src/other.txt"]}},
    )
    with pytest.raises(WasmPluginError, match="trapped|denied"):
        plugin.invoke({}, project_root=project_root)  # type: ignore[arg-type]


def test_trap_is_isolated(make_plugin, project_root: object) -> None:
    plugin, _ = make_plugin("trap", "trap.wasm")
    with pytest.raises(WasmPluginError, match="trapped|failed"):
        plugin.invoke({}, project_root=project_root)  # type: ignore[arg-type]


def test_timeout_and_memory_budget_are_clamped(make_plugin) -> None:
    plugin, _ = make_plugin(
        "limits",
        manifest_overrides={"timeout_ms": 999_999_999, "memory_limit_mb": 9999},
    )
    assert plugin.timeout_ms() <= 60_000
    assert plugin.memory_bytes() <= 256 * 1024 * 1024
    assert plugin.fuel() > 0


def test_fuel_budget_is_enforced(tmp_path: object) -> None:
    """A loop plugin with a tiny fuel budget must trap before finishing."""
    import json

    import wasmtime

    from agent.tools.wasm_plugin.host import WasmPlugin

    wat = """
    (module
      (import "host" "host_return" (func $ret (param i32 i32)))
      (memory (export "memory") 1)
      (func (export "run_tool") (param $p i32) (param $n i32)
        (local $i i64)
        (local.set $i (i64.const 0))
        (loop $forever
          (local.set $i (i64.add (local.get $i) (i64.const 1)))
          (br $forever)
        )
      )
    )
    """
    directory = tmp_path / "loop"  # type: ignore[operator]
    directory.mkdir()
    (directory / "module.wasm").write_bytes(wasmtime.wat2wasm(wat))
    manifest = {
        "name": "loop",
        "description": "infinite loop",
        "module": "module.wasm",
        "abi": "custom",
        "args_schema": {"type": "object", "properties": {}},
        "capabilities": {},
        "timeout_ms": 3000,
        "fuel": 100,
    }
    (directory / "plugin.json").write_text(json.dumps(manifest))
    plugin = WasmPlugin.from_manifest(manifest, directory / "module.wasm")
    with pytest.raises(WasmPluginError, match="trapped|failed"):
        plugin.invoke({}, project_root=tmp_path)  # type: ignore[arg-type]


def test_manifest_requires_name() -> None:
    from pathlib import Path

    with pytest.raises(ValueError, match="name"):
        WasmPlugin.from_manifest({}, Path("x.wasm"))


def test_module_cache_reused(make_plugin) -> None:
    plugin, _ = make_plugin("echo")
    first = plugin._get_module()
    assert plugin._get_module() is first
