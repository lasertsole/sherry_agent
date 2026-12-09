# 🛡️ 执法、接口与前端

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> [Token Guard](../README.zh.md) 的一部分：强制 200K 下限的四道闸门、只读的 `GET /model-config` 接口，以及只告警不拦截的前端行为。

---

## 🚧 执法点

四道闸门，共用一个断言。下表即契约，细节见后文。

| # | 位置 | 失败行为 | 是否阻断 |
| :- | :--- | :--------------- | :-------- |
| 1 | `server/__main__.py` 启动闸门 | `logger.critical("STARTUP ABORTED: ...")` 后 `SystemExit(1)` | 进程退出，不对外服务 |
| 2 | `agent/core.py::built_agent()` | `TokenGuardError` 传播给调用方（WebSocket error chunk） | 该回合不构建图 |
| 3 | `agent/tools/subagent/spawn/core.py` 派生 | `TokenGuardError` 从 spawn 调用向外传播 | 子 Agent 永不构造 |
| 4 | `server/service/models/config.py::write_models_config()` | 在触碰文件之前抛出 `ValueError` | 保存被拒，`.models` 不变 |

### 1. 服务启动闸门

`server/__main__.py`（闸门从第 72 行开始）在任何 agent-core 工作之前快速失败，因此配置错误的 `.env` 永远不可能服务一个残废的 Agent：

```python
from config.features import LLM_CLIENT_DEFAULTS, assert_max_token_valid

_main_raw = os.getenv("MAIN_LLM_MAX_TOKEN", "").strip()
_aux_raw = os.getenv("AUXILIARY_LLM_MAX_TOKEN", "").strip()

# an unset AUXILIARY_LLM_MAX_TOKEN falls back to
# LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"] = 121072 (< 200K), so leaving
# it unset blocks startup too. Local mode (AUXILIARY_LLM_MODEL_LOCAL=true)
# is NOT exempt.
_main_val = int(_main_raw) if _main_raw else None
_aux_val = int(_aux_raw) if _aux_raw else LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"]

try:
    assert_max_token_valid("MAIN_LLM_MAX_TOKEN", _main_val)
    assert_max_token_valid("AUXILIARY_LLM_MAX_TOKEN", _aux_val)
except Exception as e:
    logger.critical("STARTUP ABORTED: {}", e)
    raise SystemExit(1) from e
```

一个坏值会产出下面这一行，进程不会启动：

```text
CRITICAL  STARTUP ABORTED: MAIN_LLM_MAX_TOKEN = 100000 is below the minimum 200000 (200K); agent startup is blocked
```

### 2. 图构建闸门

`agent/core.py`（闸门在第 117 行）是运行时的第二道防线。即便服务带着合法 `.env` 启动，之后某次改动把任一值降到 200K 以下，仍然会拒绝构建图：

```python
_main_raw = os.getenv("MAIN_LLM_MAX_TOKEN", "").strip()
_aux_raw = os.getenv("AUXILIARY_LLM_MAX_TOKEN", "").strip()
_main_val = int(_main_raw) if _main_raw else None
_aux_val = int(_aux_raw) if _aux_raw else LLM_CLIENT_DEFAULTS["aux_remote_max_tokens"]
assert_max_token_valid("MAIN_LLM_MAX_TOKEN", _main_val)
assert_max_token_valid("AUXILIARY_LLM_MAX_TOKEN", _aux_val)
```

`TokenGuardError` 会传播给调用方；`server/service/stream/messages.py` 将其作为 WebSocket error chunk 呈现给客户端。

### 3. 子 Agent 派生闸门

`agent/tools/subagent/spawn/core.py`（闸门在第 762 行）会校验子 LLM，因为派生绕过了 `built_agent()`，不能隐式继承那条下限：

```python
# Subagent spawn bypasses built_agent(), so child LLM construction validates
# the same 200K MAX_TOKEN floor here instead of inheriting it implicitly.
...
assert_max_token_valid("MAIN_LLM_MAX_TOKEN", _main_val)
assert_max_token_valid("AUXILIARY_LLM_MAX_TOKEN", _aux_val)
```

### 4. 配置写入闸门

`server/service/models/config.py`（`write_models_config()`）让 UI 无法持久化低于 200K 的值。模型键现在住在 `.models`（`PUT /env` 直接拒绝它们），且闸门先于类型转换执行，因此非整数或低于下限的值会在触碰文件之前抛出 `ValueError`，备份与写入都保持干净：

```python
for key, value in changes.items():
    if key not in TOKEN_KEYS:
        continue
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be an integer, got: {value}") from None
    if num < MIN_REQUIRED_MAX_TOKEN:
        raise ValueError(
            f"{key} must be >= {MIN_REQUIRED_MAX_TOKEN} (200K); got {num}. Refusing to save."
        )
```

HTTP 处理器会把它变成 `{"success": False}` 返回客户端，磁盘上的 `.env` 保持逐字节不变。

## 🌐 接口：GET /model-config

`server/trigger/http/model_config.py` 注册了一个只读端点供前端查询。它报告两个解析后的值、阈值，以及判定：

```json
{
  "main_max_token": 200000,
  "aux_max_token": 200000,
  "min_required": 200000,
  "valid": true
}
```

只有三个条件全部成立时 `valid` 才为 `true`：

```python
"valid": (
    main_val is not None
    and main_val >= MIN_REQUIRED_MAX_TOKEN
    and aux_val >= MIN_REQUIRED_MAX_TOKEN
),
```

| 情况 | `main_max_token` | `aux_max_token` | `valid` |
| :-------- | :--------------- | :-------------- | :------ |
| 两者都设为 `200000` | `200000` | `200000` | `true` |
| 主值低于下限 | 例如 `65536` | `200000` | `false` |
| 辅助值未设 | `200000` | `121072`（回退） | `false` |
| 主值未设 | `null` | `200000` | `false` |

该资源没有写端点（环境写入走单独的 `/env` 路由）；`GET /model-config` 从不修改状态。

## 💻 前端行为

客户端只提前告警，绝不阻断用户。真正的执法方始终是后端。

### 带缓存拉取

`client/app/composables/model-config.ts` 负责缓存：

- `fetchModelConfig()` 调用 `GET /model-config`，附带打破缓存的 `_ts` 查询参数，并把空响应体替换为默认无效对象。
- `getModelConfigCached()` 只拉取一次并在模块级缓存结果；拉取失败时缓存一个默认无效对象（`valid: false`），因此发送链路永远不会被后端的抖动打断。
- `invalidateModelConfigCache()` 清空缓存。`ConfigPanel` 在环境保存成功后调用它，于是下一次 `getModelConfigCached()` 会重新拉取。

```ts
function invalidModelConfig(): ModelConfig {
  return { main_max_token: null, aux_max_token: null, min_required: 200000, valid: false };
}
```

### 发送时的非阻断告警

`client/app/composables/use-chat-stream.ts`（`handleSend()`，toast 在第 433 行）读取缓存配置，当 `valid` 为 `false` 时弹出一个 6 秒的告警 toast。它不会中止发送：

```ts
const cfg = await getModelConfigCached();
if (!cfg.valid) {
  toastWarn(t('chat.tokenGuard.title'), t('chat.tokenGuard.detail'), 6000);
}
```

配置有效时，或拉取失败时，toast 保持静默。发送照常进行；若后端拒绝构建，它会返回一个 WebSocket error chunk。

### 环境标签横幅与保存前校验

`client/app/pages/home/components/LlmModelManager.vue` + `ConfigPanel.vue`：

- 当 `LlmModelManager.vue` 的输入键属于 `MAX_TOKEN_GUARD_KEYS` 时，渲染琥珀色横幅显示 `config.env.maxTokenHint`。
- 保存时，`ConfigPanel.vue` 的 `persistEnvChanges()` 会按 `MAX_TOKEN_GUARD_KEYS` / `MIN_REQUIRED_MAX_TOKEN` 预校验这些键。非整数或低于 `200000` 的值会设置 `config.env.maxTokenError` 并返回 `false`，因此 PUT 永远不会发出：

```ts
import { MAX_TOKEN_GUARD_KEYS, MIN_REQUIRED_MAX_TOKEN } from '@/constants/env';

for (const [key, value] of Object.entries(changes)) {
  if (MAX_TOKEN_GUARD_KEYS.includes(key)) {
    const num = parseInt(value, 10);
    if (Number.isNaN(num) || num < MIN_REQUIRED_MAX_TOKEN) {
      envLoadError.value = t('config.env.maxTokenError', { key });
      return false;
    }
  }
}
```

- 写入成功后会调用 `invalidateModelConfigCache()`，让 toast 守卫重新读取最新值。

### i18n 键位

| 键 | 位置 | 用途 |
| :-- | :---- | :------ |
| `chat.tokenGuard.title` | `client/app/i18n/locales/{en,zh,ja,ko}.json` | Toast 标题 |
| `chat.tokenGuard.detail` | 同上语言文件 | Toast 正文（指向 系统配置 → 模型配置） |
| `config.env.maxTokenHint` | `ConfigPanel.vue` 的 `<i18n>` 块 | 琥珀色横幅文案 |
| `config.env.maxTokenError` | `ConfigPanel.vue` 的 `<i18n>` 块 | 保存前拒绝消息；`{key}` 插值出问题变量名 |
