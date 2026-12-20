"""wasmtime-backed host for in-process WASM plugins.

One ``WasmPlugin`` = one discovered ``plugin.json`` + ``module.wasm`` pair.
Each ``invoke`` builds a fresh ``Store`` (so concurrent invocations cannot
share linear memory), configures WASI with only the declared preopens/env,
injects ONLY the host functions the manifest grants, and runs with both a fuel
budget (instruction count, ADR-0006) and a byte-size memory ceiling.

Two calling conventions are supported so plugin authors can use either the
standard Rust/AS WASI toolchain or the finer-grained custom ABI:

* **WASI stdio** (default for ``language`` in ``rust``/``c``/``go``): the args
  JSON is written to stdin, the plugin writes result JSON to stdout.
* **custom host ABI**: the plugin exports ``run_tool(ptr, len)`` and calls
  ``host.host_return(ptr, len)`` with the result. This is the only convention
  that exposes ``host_read_file`` / ``host_http_get`` / ``host_env_get``.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from collections.abc import Callable, Mapping

from loguru import logger
from wasmtime import (
    Config,
    Engine,
    Func,
    FuncType,
    Linker,
    Memory,
    Module,
    Store,
    ValType,
    WasiConfig,
)

from config.features import WASM_PLUGINS

from .security import (
    Capabilities,
    CapabilityDeniedError,
    preopen_roots,
    require_env,
    require_path,
    require_url,
)

# FuncType instances cache the engine they were first used with in wasmtime
# 51; creating them at import time made sequential invocations abort the
# process ("comes_from_same_engine"). Each invoke builds its own types.
#: Host functions that return bytes write them at this fixed linear-memory
#: offset, leaving the low region free for the plugin's args/input buffer.
_HOST_DATA_BASE = 1024 * 1024

_PACKED_RESULT_FN = "host_return"
_LOG_FN = "host_log"
_READ_FN = "host_read_file"
_WRITE_FN = "host_write_file"
_HTTP_FN = "host_http_get"
_ENV_FN = "host_env_get"


class WasmPluginError(RuntimeError):
    """A plugin invocation failed (trap, timeout, or invalid result)."""


@dataclass
class WasmPlugin:
    """A discovered plugin, with a lazily compiled module cached on the engine."""

    name: str
    manifest: dict[str, Any]
    module_path: Path
    capabilities: Capabilities = field(default_factory=Capabilities)
    _engine: Engine | None = field(default=None, repr=False)
    _module: Module | None = field(default=None, repr=False)

    # -- construction ----------------------------------------------------
    @classmethod
    def from_manifest(cls, manifest: Mapping[str, Any], module_path: Path) -> WasmPlugin:
        """Build a plugin from a validated manifest + module path."""
        name = str(manifest.get("name", "")).strip()
        if not name:
            raise ValueError("manifest.name is required")
        return cls(
            name=name,
            manifest=dict(manifest),
            module_path=module_path,
            capabilities=Capabilities.from_manifest(manifest),
        )

    @property
    def abi(self) -> str:
        return str(self.manifest.get("abi", "wasi_stdio"))

    def timeout_ms(self) -> int:
        raw = self.manifest.get("timeout_ms")
        try:
            value = int(raw) if raw is not None else int(WASM_PLUGINS["default_timeout_ms"])
        except (TypeError, ValueError):
            value = int(WASM_PLUGINS["default_timeout_ms"])
        return max(1, min(value, int(WASM_PLUGINS["max_timeout_ms"])))

    def memory_bytes(self) -> int:
        raw = self.manifest.get("memory_limit_mb")
        try:
            mb = int(raw) if raw is not None else int(WASM_PLUGINS["memory_limit_mb"])
        except (TypeError, ValueError):
            mb = int(WASM_PLUGINS["memory_limit_mb"])
        return max(1, min(mb, int(WASM_PLUGINS["max_memory_mb"]))) * 1024 * 1024

    def fuel(self) -> int:
        """Instruction budget derived from the timeout (ADR-0006 fuel rule).

        A tighter per-plugin budget may be declared via ``manifest["fuel"]``;
        the host never lets it exceed the global ceiling.
        """
        ceiling = int(WASM_PLUGINS["max_fuel"])
        raw = self.manifest.get("fuel")
        if raw is not None:
            try:
                return max(1, min(int(raw), ceiling))
            except (TypeError, ValueError):
                pass
        per_ms = int(WASM_PLUGINS["fuel_per_ms"])
        return max(1, min(self.timeout_ms() * per_ms, ceiling))

    # -- engine/module cache ---------------------------------------------
    def _get_engine(self) -> Engine:
        if self._engine is None:
            cfg = Config()
            cfg.consume_fuel = True
            self._engine = Engine(cfg)
        return self._engine

    def _get_module(self) -> Module:
        if self._module is None:
            # wasmtime 51's Module.from_file forwards bytes to wat2wasm (which
            # demands UTF-8); construct from the raw bytes instead — that path
            # detects the \\0asm magic and compiles the binary correctly.
            self._module = Module(self._get_engine(), self.module_path.read_bytes())
        return self._module

    def warmup(self) -> None:
        """Eagerly compile the module (used by the management API's test run)."""
        self._get_module()

    # -- invocation -------------------------------------------------------
    def invoke(
        self,
        args: Mapping[str, Any],
        *,
        session_id: str = "",
        project_root: Path | None = None,
        log_sink: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Synchronously invoke the plugin and return its JSON result.

        Raises ``WasmPluginError`` on trap, missing result or bad JSON. The
        caller (``tool.py``) wraps this with timeout + lane gating.
        """
        root = (project_root or Path.cwd()).resolve()
        started = time.monotonic()
        engine = self._get_engine()
        module = self._get_module()
        i32 = ValType.i32()
        void_i32_i32 = FuncType([i32, i32], [])
        i32_i32_i32 = FuncType([i32, i32], [i32])
        i32x4_void = FuncType([i32, i32, i32, i32], [])
        linker = Linker(engine)
        linker.define_wasi()

        args_json = json.dumps(dict(args), ensure_ascii=False)
        # Custom ABI writes through host_return; WASI stdio writes through
        # stdout. Keep the two channels separate so a plugin that logs to
        # stdout cannot pollute the structured result.
        host_result: list[str] = []
        stdout_result: list[str] = []
        logs: list[str] = []
        # Python exceptions MUST NOT cross into wasmtime's C callback trampoline:
        # wasmtime 51 does not fully release the trapped Python exception's
        # frame, and a later define_func can abort the process (SIGABRT).
        # Instead every callback records the error here and returns a neutral
        # value; invoke() checks this box after the WASM run finishes.
        host_errors: list[str] = []

        def _guard(fn: Callable[..., Any]) -> Callable[..., Any]:
            def _wrapped(*fn_args: Any) -> Any:
                try:
                    return fn(*fn_args)
                except Exception as exc:  # noqa: BLE001 — all errors are captured
                    host_errors.append(str(exc) or type(exc).__name__)
                    return 0

            return _wrapped

        # Shared helper: read a (ptr, len) UTF-8 slice from the caller's memory.
        def _slice(caller: Any, ptr: int, length: int) -> bytes:
            mem: Memory | None = caller.get("memory")
            if mem is None:
                raise CapabilityDeniedError("plugin does not export 'memory'")
            limit = int(mem.data_len(caller))
            if ptr < 0 or length < 0 or ptr + length > limit:
                raise CapabilityDeniedError("host function slice out of bounds")
            return bytes(mem.read(caller, ptr, ptr + length))

        def _write_bytes(caller: Any, data: bytes) -> int:
            """Write bytes at :data:`_HOST_DATA_BASE` and return their length.

            Data lands at a fixed, documented offset so plugins never confuse
            it with the args buffer near 0. Memory is grown on demand so even
            a 1-page hand-written module can receive host data.
            """
            mem: Memory | None = caller.get("memory")
            if mem is None:
                raise CapabilityDeniedError("plugin does not export 'memory'")
            needed = _HOST_DATA_BASE + len(data)
            current = int(mem.data_len(caller))
            if needed > current:
                mem.grow(caller, max(1, (needed - current + 65535) // 65536))
            return int(mem.write(caller, data, _HOST_DATA_BASE))

        def _result(caller: Any, ptr: int, length: int) -> None:
            raw = _slice(caller, ptr, length)
            if len(raw) > int(WASM_PLUGINS["max_result_bytes"]):
                raise CapabilityDeniedError("plugin result exceeds max_result_bytes")
            host_result.append(raw.decode("utf-8", errors="replace"))

        def _log(caller: Any, ptr: int, length: int) -> None:
            message = _slice(caller, ptr, length).decode("utf-8", errors="replace")
            logs.append(message)
            if log_sink is not None:
                log_sink(message)

        linker.define_func("host", _PACKED_RESULT_FN, void_i32_i32, _guard(_result), True)
        linker.define_func("host", _LOG_FN, void_i32_i32, _guard(_log), True)

        caps = self.capabilities
        if caps.fs_read:

            def _read(caller: Any, p_ptr: int, p_len: int) -> int:
                raw_path = _slice(caller, p_ptr, p_len).decode("utf-8", errors="replace")
                safe = require_path(raw_path, caps.fs_read, action="fs_read")
                target = self._resolve_guest(root, safe)
                data = target.read_bytes()
                return _write_bytes(caller, data)

            linker.define_func("host", _READ_FN, i32_i32_i32, _guard(_read), True)

        if caps.fs_write:

            def _write(caller: Any, p_ptr: int, p_len: int, d_ptr: int, d_len: int) -> None:
                raw_path = _slice(caller, p_ptr, p_len).decode("utf-8", errors="replace")
                safe = require_path(raw_path, caps.fs_write, action="fs_write")
                target = self._resolve_guest(root, safe)
                payload = _slice(caller, d_ptr, d_len)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(payload)

            linker.define_func(
                "host",
                _WRITE_FN,
                i32x4_void,
                _guard(_write),
                True,
            )

        if caps.http:

            def _http(caller: Any, u_ptr: int, u_len: int) -> int:
                url = require_url(
                    _slice(caller, u_ptr, u_len).decode("utf-8", errors="replace"),
                    caps.http,
                )
                import urllib.request

                with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310
                    data = response.read(int(WASM_PLUGINS["max_result_bytes"]))
                return _write_bytes(caller, data)

            linker.define_func("host", _HTTP_FN, i32_i32_i32, _guard(_http), True)

        if caps.env:

            def _env(caller: Any, n_ptr: int, n_len: int) -> int:
                key = require_env(
                    _slice(caller, n_ptr, n_len).decode("utf-8", errors="replace"),
                    caps.env,
                )
                return _write_bytes(caller, os.environ.get(key, "").encode("utf-8"))

            linker.define_func("host", _ENV_FN, i32_i32_i32, _guard(_env), True)

        store = Store(engine)
        wasi = WasiConfig()
        wasi.argv = [self.name]
        wasi.env = [(key, os.environ.get(key, "")) for key in caps.env]
        for pattern in caps.fs_read:
            for host_dir, guest in preopen_roots((pattern,), root):
                wasi.preopen_dir(str(host_dir), guest, False)
        for pattern in caps.fs_write:
            for host_dir, guest in preopen_roots((pattern,), root):
                wasi.preopen_dir(str(host_dir), guest, True)
        wasi.stdout_custom = lambda data: stdout_result.append(
            bytes(data).decode("utf-8", "replace")
        )
        wasi.stderr_custom = lambda data: logs.append(bytes(data).decode("utf-8", "replace"))

        # stdin: a temp file, because wasmtime's WasiConfig only accepts a path.
        import tempfile

        with tempfile.NamedTemporaryFile("wb", prefix="wasm-args-", delete=False) as handle:
            handle.write(args_json.encode("utf-8"))
            stdin_path = handle.name
        try:
            wasi.stdin_file = stdin_path
            store.set_wasi(wasi)
            store.set_limits(memory_size=self.memory_bytes())
            store.set_fuel(self.fuel())
            instance = linker.instantiate(store, module)

            exports = instance.exports(store)
            start = cast("Func | None", exports.get("_start"))
            run = cast("Func | None", exports.get("run_tool"))
            # Dispatch on the ACTUAL exports, not just the manifest hint: a
            # plugin that declares wasi_stdio but only exports run_tool is a
            # custom-ABI plugin (common when a manifest omits ``abi``).
            if self.abi == "wasi_stdio" and start is not None:
                start(store)
            elif run is not None:
                mem = cast("Memory | None", exports.get("memory"))
                if mem is None:
                    raise WasmPluginError("custom-ABI plugin must export 'memory'")
                encoded = args_json.encode("utf-8")
                offset = int(mem.data_len(store))
                mem.grow(store, max(1, (len(encoded) + offset + 65535) // 65536))
                mem.write(store, encoded, offset)
                run(store, offset, len(encoded))
            elif start is not None:
                start(store)
            else:
                raise WasmPluginError("plugin has neither '_start' nor 'run_tool' export")
        except Exception as exc:
            from wasmtime import Trap

            if isinstance(exc, Trap | CapabilityDeniedError):
                raise WasmPluginError(f"plugin '{self.name}' trapped: {exc}") from exc
            if isinstance(exc, WasmPluginError):
                raise
            raise WasmPluginError(f"plugin '{self.name}' failed: {exc}") from exc
        finally:
            try:
                Path(stdin_path).unlink(missing_ok=True)
            except OSError:
                pass

        # A host callback recorded a capability violation / I/O error. Surface
        # it as a host error; the WASM run itself intentionally continues with
        # neutral return values so no Python exception crosses the FFI boundary.
        if host_errors:
            raise WasmPluginError(f"plugin '{self.name}' host error: {host_errors[0]}")

        # host_return wins over stdout; a plugin that uses both has a
        # deterministic result channel.
        raw_result = ("".join(host_result) or "".join(stdout_result)).strip()
        if not raw_result:
            raise WasmPluginError(f"plugin '{self.name}' produced no result")
        if len(raw_result.encode("utf-8")) > int(WASM_PLUGINS["max_result_bytes"]):
            raise WasmPluginError("plugin result exceeds max_result_bytes")
        try:
            parsed = json.loads(raw_result)
        except json.JSONDecodeError as exc:
            raise WasmPluginError(
                f"plugin '{self.name}' returned invalid JSON: {raw_result[:200]!r}"
            ) from exc
        if not isinstance(parsed, dict):
            parsed = {"result": parsed}
        parsed.setdefault("_wasm", {})
        meta = parsed["_wasm"]
        if isinstance(meta, dict):
            meta.setdefault("plugin", self.name)
            meta.setdefault("fuel_remaining", store.get_fuel())
            meta.setdefault("elapsed_ms", round((time.monotonic() - started) * 1000, 2))
        if logs:
            logger.debug("wasm plugin {} logs: {}", self.name, logs[:20])
        return parsed

    @staticmethod
    def _resolve_guest(root: Path, guest_path: str) -> Path:
        """Map a normalised guest path back under the project root."""
        relative = guest_path.lstrip("/")
        target = (root / relative).resolve()
        if target != root and root not in target.parents:
            raise CapabilityDeniedError(f"path escapes project root: {guest_path}")
        return target


__all__ = ["WasmPlugin", "WasmPluginError"]
