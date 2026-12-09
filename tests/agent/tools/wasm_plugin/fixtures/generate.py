"""Generate deterministic WASM fixture binaries from WAT (no rust target needed)."""

from pathlib import Path
import wasmtime

FIXTURES = Path(__file__).parent

WATS = {
    "echo.wasm": r"""
(module
  (import "host" "host_return" (func $ret (param i32 i32)))
  (memory (export "memory") 16)
  (func (export "run_tool") (param $p i32) (param $n i32)
    local.get $p local.get $n call $ret
  )
)""",
    "read_file.wasm": r"""
(module
  (import "host" "host_read_file" (func $read (param i32 i32) (result i32)))
  (import "host" "host_return" (func $ret (param i32 i32)))
  (memory (export "memory") 16)
  (data (i32.const 256) "/src/data.txt")
  (func (export "run_tool") (param $p i32) (param $n i32) (local $len i32)
    i32.const 256 i32.const 13 call $read local.set $len
    i32.const 1048576 local.get $len call $ret
  )
)""",
    "stdio.wasm": r"""
(module
  (import "wasi_snapshot_preview1" "fd_write" (func $fd (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 2)
  (data (i32.const 100) "{\"from\":\"wasi\"}")
  (data (i32.const 0) "\64\00\00\00\0f\00\00\00")
  (func (export "_start")
    i32.const 1 i32.const 0 i32.const 1 i32.const 200 call $fd drop
  )
)""",
    "trap.wasm": r"""
(module
  (import "host" "host_return" (func $ret (param i32 i32)))
  (memory (export "memory") 1)
  (func (export "run_tool") (param $p i32) (param $n i32)
    unreachable
  )
)""",
}

FIXTURES.mkdir(parents=True, exist_ok=True)
for name, wat in WATS.items():
    (FIXTURES / name).write_bytes(wasmtime.wat2wasm(wat))
    print(name, (FIXTURES / name).stat().st_size)
