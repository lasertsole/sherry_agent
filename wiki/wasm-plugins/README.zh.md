# 🧩 WASM 插件宿主

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> Sherry 如何通过 WebAssembly 在进程内运行沙箱化、跨语言的函数：能力门控的 host 函数、两套调用约定、fuel/内存/时间上限、管理 API 与资产库界面。

单一真源：`agent/tools/wasm_plugin/`（`host.py`、`discovery.py`、`security.py`、`tool.py`、`metadata.py`）、`config/features/infra_side/wasm_plugins.py`、`config/path.py`、`server/service/wasm_plugin_service.py`、`server/trigger/http/wasm_plugins.py`、`client/app/composables/bridge/wasm-plugins.ts`、`client/app/pages/home/components/asset-library/WasmPluginsTab.vue`、`WasmPluginDetail.vue`，以及 `docs/wasm-plugins/`（开发者指南与模板）和 ADR-0006。

## 🎯 概述

WASM 插件是介于**技能**（无代码）与 **MCP 服务**（外部进程）之间的扩展层：它**进程内**运行、**跨语言**、**默认无权限**。宿主内嵌 `wasmtime`，在沙箱中执行编译好的模块；模型看到的只是一个名为 `wasm__<name>` 的普通工具。

| 属性 | 技能 | WASM 插件 | MCP 服务 |
| :--- | :--- | :-------- | :------- |
| 执行方式 | 提示文本 | 进程内沙箱 | 外部进程 |
| 语言 | Markdown | 任意 WASM 目标 | 任意（stdio/HTTP） |
| 权限 | 无需 | 能力门控 | 进程级 |
| 失败影响面 | 无 | 单个插件 | 单个服务 |

每个插件是 `APP_HOME/wasm_plugins/<name>/` 下的自包含目录：

```text
APP_HOME/wasm_plugins/<name>/
├── plugin.json     # manifest：工具名/描述/参数 schema/能力声明
└── module.wasm     # 编译好的 WASM 二进制（首字节必须为 \0asm）
```

工具名注册为 `wasm__<name>`，主代理与子代理都可用（manifest 的 `metadata.scope` 可收窄）。发现或调用失败的插件会被跳过或错误隔离——绝不会拖垮 agent。

## ⚙️ 配置

全局护栏在 `WASM_PLUGINS` TypedDict（`config/features/infra_side/wasm_plugins.py`）里，来自环境变量并被夹到硬上限：

| 字段 | 含义 |
| :--- | :--- |
| `enabled` | 整个宿主的全局开关。 |
| `default_timeout_ms` / `max_timeout_ms` | 单次调用墙钟预算及其上限。 |
| `memory_limit_mb` / `max_memory_mb` | 线性内存上限及其天花板。 |
| `fuel_per_ms` / `max_fuel` | 由超时推导的指令 fuel 预算。 |
| `max_module_bytes` / `max_result_bytes` | 上传/结果体积限制。 |

管理器把插件存在 `WASM_PLUGINS_DIR` 下，用 `.state.json` 记录启停映射。manifest 的 `abi` 只是提示——宿主根据模块的**实际导出**选择调用约定。

## 🔌 两套 ABI

| ABI | 模块导出 | 输入 | 输出 |
| :-- | :------- | :--- | :--- |
| WASI stdio（默认） | `_start` | args JSON 写入 stdin | result JSON 写入 stdout |
| 自定义 host ABI | `run_tool(ptr, len)` | args JSON 写入线性内存 `ptr..ptr+len` | 调用 `host.host_return(ptr, len)` |

自定义 ABI 的 host 函数**仅当** manifest 声明对应能力时注入：

| 函数 | 签名 | 能力 |
| :--- | :--- | :--- |
| `host_return` | `(ptr: i32, len: i32) -> ()` | 始终可用 |
| `host_log` | `(ptr: i32, len: i32) -> ()` | 始终可用 |
| `host_read_file` | `(path_ptr, path_len) -> i32` | `fs_read` |
| `host_write_file` | `(path_ptr, path_len, data_ptr, data_len) -> ()` | `fs_write` |
| `host_http_get` | `(url_ptr, url_len) -> i32` | `http` |
| `host_env_get` | `(name_ptr, name_len) -> i32` | `env` |

读类函数把字节写入线性内存固定偏移 `1048576`（1 MiB），返回字节数。路径是 **guest 绝对路径**（`/src/foo.py`），宿主按 manifest glob 校验，越权即拒绝。

manifest 声明工具及其围栏：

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

`capabilities` 默认空：不声明 `fs_read` 就没有 `host_read_file`，不声明 `http` 就完全无法联网。`metadata` 覆盖保守的工具默认值（并发/幂等/可压缩）。

## 🔒 安全模型

- **默认拒绝**——未声明的能力根本没有对应 host function。
- **glob 校验**——路径按段匹配（`**` 跨目录，`*` 不跨），拒绝 `..`、相对路径与 NUL。
- **WASI preopen**——只 preopen 声明目录；只读授权不生成可写 preopen。
- **三重上限**——fuel + 内存 + 超时，任一触发即终止调用。
- **lane 门控**——调用占用 `MAIN` lane 槽位，无法绕过并发控制。
- **失败隔离**——单个插件加载/调用失败不影响其他插件与主流程。
- **始终沙箱化**——WASM 工具不接受 `sandbox=False` 降级：能力门控本身就是沙箱，因此 `SandboxGuardMixin` 的 OS 沙箱路径不适用。

宿主绕开了 `wasmtime` 51 的两个坑：`Module.from_file` 把字节转发给 wat2wasm（二进制模块必须用 `Module(engine, bytes)`），模块级 `FuncType` 会缓存其 engine——跨 engine 复用会原生 abort，因此每次调用重建 `ValType`/`FuncType`。Python 异常绝不允许跨越 host callback 的 FFI 边界；回调记录错误，宿主在模块返回后再抛出。

## 🌐 HTTP API

| 方法 | 路径 | 用途 |
| :--- | :--- | :--- |
| GET | `/wasm-plugins` | 列出插件 |
| GET | `/wasm-plugins/<name>` | 读取 manifest |
| POST | `/wasm-plugins/upload` | 上传 `plugin.json` + `.wasm` |
| POST | `/wasm-plugins/<name>/toggle` | 启用/禁用 |
| DELETE | `/wasm-plugins/<name>` | 删除 |
| POST | `/wasm-plugins/<name>/test` | 带 JSON 参数测试运行 |

前端入口是资产库 → **WASM 插件** tab（`WasmPluginsTab.vue` + `WasmPluginDetail.vue`），可列出插件、上传、启停、删除、刷新，并在详情里测试运行。

## 🧪 测试

`tests/agent/tools/wasm_plugin/` 用 WAT 生成的 fixture 覆盖安全 glob、发现/校验、host ABI 与资源上限；`tests/server/service/test_wasm_plugin_service.py` 覆盖 staging 安装、列表/启停/删除与测试运行隔离；`tests/server/trigger/http/test_wasm_plugins_api.py` 用伪 Robyn 请求驱动每个 handler。完整 Python 与前端门禁在 CI 中运行。

## 📁 文件地图

| 领域 | 路径 |
| :--- | :--- |
| 宿主运行时 | `agent/tools/wasm_plugin/host.py` |
| 发现/校验 | `agent/tools/wasm_plugin/discovery.py` |
| 能力模型 | `agent/tools/wasm_plugin/security.py` |
| 工具包装/lane | `agent/tools/wasm_plugin/tool.py` |
| 配置注册 | `config/features/infra_side/wasm_plugins.py` |
| 管理服务 | `server/service/wasm_plugin_service.py` |
| 路由 | `server/trigger/http/wasm_plugins.py` |
| 前端 | `client/app/composables/bridge/wasm-plugins.ts`、`asset-library/WasmPluginsTab.vue` |
| SDK/模板 | `docs/wasm-plugins/`、`docs/adr/0006-*.md` |
