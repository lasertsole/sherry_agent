# 🧩 WASM Plugin Host

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> How Sherry runs sandboxed, cross-language functions in-process through WebAssembly: capability-gated host functions, two calling conventions, fuel/memory/time limits, a management API and an asset-library UI.

Source of truth: `agent/tools/wasm_plugin/` (`host.py`, `discovery.py`, `security.py`, `tool.py`, `metadata.py`), `config/features/infra_side/wasm_plugins.py`, `config/path.py`, `server/service/wasm_plugin_service.py`, `server/trigger/http/wasm_plugins.py`, `client/app/composables/bridge/wasm-plugins.ts`, `client/app/pages/home/components/asset-library/WasmPluginsTab.vue`, `WasmPluginDetail.vue`, plus `docs/wasm-plugins/` (developer guide and templates) and ADR-0006.

## 🎯 Overview

A WASM plugin is an extension layer between a **skill** (no code) and an **MCP server** (external process): it runs **in-process**, is **cross-language**, and is **permissionless by default**. The host embeds `wasmtime` and executes a compiled module in a sandbox; the model only sees a normal tool named `wasm__<name>`.

| Property | Skill | WASM plugin | MCP server |
| :------- | :---- | :---------- | :--------- |
| Execution | Prompt text | In-process sandbox | External process |
| Language | Markdown | Any WASM target | Any (stdio/HTTP) |
| Permissions | None needed | Capability-gated | Process-level |
| Failure blast radius | None | One plugin | One server |

Each plugin is a self-contained directory under `APP_HOME/wasm_plugins/<name>/`:

```text
APP_HOME/wasm_plugins/<name>/
├── plugin.json     # manifest: tool name / description / args schema / capabilities
└── module.wasm     # compiled WASM binary (first bytes must be \0asm)
```

The tool name is registered as `wasm__<name>` and is available to both the main agent and subagents (a manifest `metadata.scope` override can narrow it). A plugin that fails discovery or invocation is skipped or error-isolated — it never takes down the agent.

## ⚙️ Configuration

The global guardrails live in the `WASM_PLUGINS` TypedDict (`config/features/infra_side/wasm_plugins.py`), sourced from the environment and clamped to hard ceilings:

| Field | Meaning |
| :---- | :------ |
| `enabled` | Global on/off for the whole host. |
| `default_timeout_ms` / `max_timeout_ms` | Per-call wall-clock budget and its ceiling. |
| `memory_limit_mb` / `max_memory_mb` | Linear-memory cap and its ceiling. |
| `fuel_per_ms` / `max_fuel` | Instruction fuel budget derived from timeout. |
| `max_module_bytes` / `max_result_bytes` | Upload/result size limits. |

The manager stores plugins under `WASM_PLUGINS_DIR` with a `.state.json` enable/disable map. A `true` manifest `abi` is only a hint — the host picks the calling convention from the module's **actual exports**.

## 🔌 Two ABIs

| ABI | Module export | Input | Output |
| :-- | :------------ | :---- | :----- |
| WASI stdio (default) | `_start` | args JSON on stdin | result JSON on stdout |
| Custom host ABI | `run_tool(ptr, len)` | args JSON in linear memory `ptr..ptr+len` | call `host.host_return(ptr, len)` |

Custom-ABI host functions are injected **only** when the manifest declares the matching capability:

| Function | Signature | Capability |
| :------- | :-------- | :--------- |
| `host_return` | `(ptr: i32, len: i32) -> ()` | always |
| `host_log` | `(ptr: i32, len: i32) -> ()` | always |
| `host_read_file` | `(path_ptr, path_len) -> i32` | `fs_read` |
| `host_write_file` | `(path_ptr, path_len, data_ptr, data_len) -> ()` | `fs_write` |
| `host_http_get` | `(url_ptr, url_len) -> i32` | `http` |
| `host_env_get` | `(name_ptr, name_len) -> i32` | `env` |

Read-style functions write bytes at the fixed linear-memory offset `1048576` (1 MiB) and return the byte count. Paths are **guest absolute paths** (`/src/foo.py`); the host validates them against the manifest globs and refuses anything out of scope.

A manifest declares the tool and its fence:

```json
{
  "name": "ast-analyzer",
  "version": "1.0.0",
  "description": "Parse and analyze AST of source files",
  "abi": "custom",
  "module": "module.wasm",
  "args_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
  "capabilities": {"fs_read": ["/src/**"]},
  "metadata": {"concurrent_safe": true, "idempotent": true},
  "timeout_ms": 5000,
  "memory_limit_mb": 64,
  "fuel": 50000000
}
```

`capabilities` is empty by default: without `fs_read` there is no `host_read_file`, without `http` no network at all. `metadata` overrides conservative tool defaults (concurrency/idempotence/compactability).

## 🔒 Security Model

- **Deny-by-default** — an undeclared capability has no host function at all.
- **Glob validation** — paths are matched per segment (`**` crosses directories, `*` does not); `..`, relative paths and NUL are rejected.
- **WASI preopen** — only declared directories are preopened; read-only grants produce no mutable preopen.
- **Triple ceiling** — fuel + memory + timeout; any one terminates the call.
- **Lane gating** — a call takes a `MAIN` lane slot, so it cannot bypass concurrency control.
- **Failure isolation** — one plugin's load/invoke failure does not affect other plugins or the main flow.
- **Always sandboxed** — a WASM tool does not accept a `sandbox=False` bypass: the capability gate IS the sandbox, so `SandboxGuardMixin`'s OS-sandbox path does not apply.

Two `wasmtime` 51 traps that the host works around: `Module.from_file` forwards bytes to wat2wasm (so raw binary modules must use `Module(engine, bytes)`), and a module-level `FuncType` caches its engine — reusing it across engines aborts natively, so `ValType`/`FuncType` are rebuilt per invocation. A Python exception is never allowed to cross the host-callback FFI boundary; callbacks record the error and the host raises after the module returns.

## 🌐 HTTP API

| Method | Path | Purpose |
| :----- | :--- | :------ |
| GET | `/wasm-plugins` | List plugins |
| GET | `/wasm-plugins/<name>` | Read the manifest |
| POST | `/wasm-plugins/upload` | Upload `plugin.json` + `.wasm` |
| POST | `/wasm-plugins/<name>/toggle` | Enable / disable |
| DELETE | `/wasm-plugins/<name>` | Delete |
| POST | `/wasm-plugins/<name>/test` | Test-run with JSON args |

The frontend entry is the asset library → **WASM plugins** tab (`WasmPluginsTab.vue` + `WasmPluginDetail.vue`), which lists plugins and offers upload, toggle, delete, refresh and a test-run detail view.

## 🧪 Tests

`tests/agent/tools/wasm_plugin/` covers security globs, discovery/validation, the host ABI and resource ceilings with WAT-generated fixtures; `tests/server/service/test_wasm_plugin_service.py` covers staging install, list/toggle/delete and test-run isolation; `tests/server/trigger/http/test_wasm_plugins_api.py` drives every handler with a fake Robyn request. The full Python and frontend gates run in CI.

## 📁 File Map

| Area | Path |
| :--- | :--- |
| Host runtime | `agent/tools/wasm_plugin/host.py` |
| Discovery / validation | `agent/tools/wasm_plugin/discovery.py` |
| Capability model | `agent/tools/wasm_plugin/security.py` |
| Tool wrapper / lane | `agent/tools/wasm_plugin/tool.py` |
| Config registry | `config/features/infra_side/wasm_plugins.py` |
| Manager service | `server/service/wasm_plugin_service.py` |
| Routes | `server/trigger/http/wasm_plugins.py` |
| Frontend | `client/app/composables/bridge/wasm-plugins.ts`, `asset-library/WasmPluginsTab.vue` |
| SDK / templates | `docs/wasm-plugins/`, `docs/adr/0006-*.md` |
