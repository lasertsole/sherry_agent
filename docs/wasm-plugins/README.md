# WASM 插件开发者指南

WASM 插件是介于「技能（无代码）」与「MCP 服务（外部进程）」之间的扩展层：进程内运行、跨语言、默认无权限。一个插件就是一个自包含目录：

```
APP_HOME/wasm_plugins/<name>/
├── plugin.json     # manifest：工具名/描述/参数 schema/能力声明
└── module.wasm     # 编译好的 WASM 二进制（首字节必须为 \0asm）
```

工具名自动注册为 `wasm__<name>`，主 agent 与子 agent 都可用（manifest 可通过 `metadata.scope` 覆盖）。

## 两种 ABI

宿主根据模块导出自动选择调用约定：

| ABI | 模块导出 | 输入 | 输出 |
|---|---|---|---|
| **WASI stdio**（默认，适合标准工具链） | `_start` | args JSON 写入 stdin | result JSON 写入 stdout |
| **自定义 host ABI**（能力函数必需） | `run_tool(ptr, len)` | args JSON 写入线性内存 `ptr..ptr+len` | 调用 `host.host_return(ptr, len)` 返回 result JSON |

自定义 ABI 的 host 函数（仅当 manifest 声明对应能力时注入）：

| 函数 | 签名 | 能力 |
|---|---|---|
| `host_return` | `(ptr: i32, len: i32) -> ()` | 始终可用 |
| `host_log` | `(ptr: i32, len: i32) -> ()` | 始终可用 |
| `host_read_file` | `(path_ptr, path_len) -> i32` | `fs_read` |
| `host_write_file` | `(path_ptr, path_len, data_ptr, data_len) -> ()` | `fs_write` |
| `host_http_get` | `(url_ptr, url_len) -> i32` | `http` |
| `host_env_get` | `(name_ptr, name_len) -> i32` | `env` |

读类函数把字节数据写入线性内存固定偏移 `1048576`（1 MiB），返回写入字节数。路径是 **guest 绝对路径**（`/src/foo.py`），宿主按 manifest glob 校验，越权即拒绝。

## manifest 示例

```json
{
  "name": "ast-analyzer",
  "version": "1.0.0",
  "description": "Parse and analyze AST of source files",
  "language": "rust",
  "abi": "custom",
  "module": "module.wasm",
  "args_schema": {
    "type": "object",
    "properties": {"path": {"type": "string"}},
    "required": ["path"]
  },
  "capabilities": {"fs_read": ["/src/**"]},
  "metadata": {"concurrent_safe": true, "idempotent": true},
  "timeout_ms": 5000,
  "memory_limit_mb": 64,
  "fuel": 50000000
}
```

`capabilities` 默认全空：不声明 `fs_read` 就没有 `host_read_file`，不声明 `http` 就完全无法联网。`metadata` 可覆盖保守默认值（并发安全/幂等/可压缩）。`evidence_command` 是可选字段：声明后，每次调用会按模板替换为验证命令并写入 evidence ledger。

## 快速开始

- Rust（WASI stdio）：[rust-template/](rust-template/)
- AssemblyScript（自定义 ABI）：[assemblyscript-template/](assemblyscript-template/)

## 安全边界

- **能力默认关闭**：未声明的能力没有对应 host function。
- **glob 校验**：路径按段匹配（`**` 跨目录，`*` 不跨目录），拒绝 `..`、相对路径、NUL。
- **WASI preopen**：只 preopen 声明目录，只读授权用 `fs_mutable=False`。
- **fuel + 内存 + 超时**：三重上限，任一触发即终止。
- **lane 门控**：调用占用 `MAIN` lane 预算，不会绕过并发控制。
- **失败隔离**：单个插件加载/调用失败不影响其他插件与主流程。
- **始终沙箱化**：WASM 工具不接受 `sandbox=False` 降级——能力门控本身就是沙箱，
  因此 `SandboxGuardMixin` 的 bypass 路径不适用（没有需要 OS 沙箱兜底的裸执行）。
  插件无法请求关闭 WASM 沙箱。

## 管理 API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/wasm-plugins` | 列出插件 |
| GET | `/wasm-plugins/<name>` | 读取 manifest |
| POST | `/wasm-plugins/upload` | 上传 `plugin.json` + `.wasm` |
| POST | `/wasm-plugins/<name>/toggle` | 启用/禁用 |
| DELETE | `/wasm-plugins/<name>` | 删除 |
| POST | `/wasm-plugins/<name>/test` | 测试运行 |

前端入口：资产库面板 → **WASM 插件** tab。
