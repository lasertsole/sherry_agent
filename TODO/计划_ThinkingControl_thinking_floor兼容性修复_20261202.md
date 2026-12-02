# 计划：ThinkingControl thinking floor 兼容性修复

- 日期：2026-12-02
- 状态：**待评审**
- 来源：ThinkingControl 中间件对 GLM-5 系列模型强制加 thinking floor `{'type': 'low'}`，InferHub 代理（InferHub）不接受此格式，返回 400 "request param is invalid"。同一模型通过 ZCode provider（不加 thinking floor）正常工作。

---

## 0. ThinkingControl 是什么

ThinkingControl 是 Sherry 的**每 session 模型/思维控制中间件**（`agent/middlewares/thinking_control/core.py`），位于 `MIDDLEWARE_SPECS` 主链 position 3。

**核心功能**：
1. **模型切换**：读 `StateKey.LLM_MAIN_MODEL`（`PUT /sessions/model`），把 session 的模型换成用户选择的环境配置 profile（不同 provider/model/api_key）
2. **思维控制**：读 `StateKey.LLM_THINKING_ENABLED`（`PUT /sessions/thinking`），控制 reasoning/thinking 开关和级别
3. **前缀缓存刷新**：模型或 thinking 切换后，删除 `StateKey.SYSTEM_PROMPT` + 重新 `load_from_store()`，让下一个 model call 看到新 system prompt

**为什么有 thinking floor**：
- 某些模型（GLM-5 系列）是 "always-think" 模型——不支持完全关闭 thinking
- 当用户设 thinking=False 时，ThinkingControl 不发 `off`，而是 clamp UP 到最低支持的级别
- 对 GLM-5：`off: None`（不支持 off）→ clamp 到 `low` → 发 `{'thinking': {'type': 'low'}}`
- 这个 floor 防止 always-think 模型收到 `off` 请求后报 400

**问题**：InferHub 代理（InferHub）不接受 `{'type': 'low'}` 格式。它只接受：
- `{'type': 'enabled', 'budget_tokens': N}`
- 或不传 thinking 参数

`{'type': 'low'}` 是 bigmodel.cn 的 ZAI 格式，InferHub 代理的 InferHub 不认这个格式。

## 1. 问题

```
用户设 thinking=False
  → ThinkingControl 检测到 GLM-5 是 always-think 模型
  → apply thinking floor → {'thinking': {'type': 'low'}}
  → InferHub 代理返回 400 "request param is invalid"
  → LLMRetry 重试 10 次都带同样的 {'type': 'low'} → 全部 400
  → Agent 无法工作
```

**验证**：
| thinking 参数 | InferHub 代理结果 |
|---|---|
| `{'type': 'low'}` | ❌ 400 |
| `{'type': 'enabled', 'budget_tokens': 8000}` | ✅ |
| 不传 thinking | ✅ |

## 2. 修复方案

在 `reasoning_payload.py` 增加一个 **thinking 格式适配器**：当 provider 是InferHub 代理（通过 `MAIN_LLM_API_BASE` 检测）时，不发送 thinking floor，或映射到代理接受的格式。

### 方案 A：配置标志禁用 thinking floor（推荐）

在 `.models` 或 `sherry.jsonc` 中加一个标志，禁用 thinking floor：

```jsonc
// .models 或 sherry.jsonc
"MAIN_LLM_THINKING_FLOOR_DISABLED": true
```

在 `reasoning_payload.py` 的 `build_thinking_floor_kwargs` 里检查这个标志：

```python
def build_thinking_floor_kwargs(provider: str | None, model_name: str | None) -> dict[str, Any]:
    # 如果用户显式禁用 thinking floor（InferHub 代理不兼容 ZAI 格式）
    if os.getenv("MAIN_LLM_THINKING_FLOOR_DISABLED", "").strip().lower() in ("true", "1", "yes"):
        return {}
    if not provider or not model_name:
        return {}
    return build_thinking_kwargs(provider, model_name, "minimal")
```

**优点**：简单、用户可控、不改默认行为（其他 provider 不受影响）

### 方案 B：检测代理 endpoint 自动跳过

在 `build_thinking_floor_kwargs` 里检测 `MAIN_LLM_API_BASE` 是否是InferHub 代理：

```python
def build_thinking_floor_kwargs(provider: str | None, model_name: str | None) -> dict[str, Any]:
    if not provider or not model_name:
        return {}
    # InferHub 代理 InferHub 不接受 ZAI 格式的 thinking 参数
    api_base = os.getenv("MAIN_LLM_API_BASE", "").lower()
    if "/codemate/v1" in api_base:
        return {}
    return build_thinking_kwargs(provider, model_name, "minimal")
```

**优点**：自动检测，用户不需要额外配置
**缺点**：耦合到 endpoint 路径检测，不够通用

### 方案 C：映射 `low` → `enabled`（不推荐）

把 ZAI 格式的 `{'type': 'low'}` 映射成代理接受的 `{'type': 'enabled', 'budget_tokens': N}`。

**缺点**：`low` 和 `enabled` 的语义不同（low 是最小 thinking，enabled 是完整 thinking），映射会改变模型行为。

## 3. 推荐：方案 A

| # | 文件 | 改动 | 说明 |
|---|------|------|------|
| 1 | `agent/middlewares/thinking_control/core.py` | `build_thinking_floor_kwargs` 检查 `MAIN_LLM_THINKING_FLOOR_DISABLED` 环境变量 | 禁用 floor |
| 2 | `config/features/agent_side/token_estimation.py` 或相关配置 | 注册 `MAIN_LLM_THINKING_FLOOR_DISABLED` env | 配置入口 |
| 3 | `.models` | 加 `"MAIN_LLM_THINKING_FLOOR_DISABLED": true` | InferHub 代理用户设置 |

## 4. 验收

- 设 `MAIN_LLM_THINKING_FLOOR_DISABLED=true` → GLM-5.1 不发 thinking extra_body
- 不设 → 行为不变（其他 provider 的 GLM-5 仍加 floor）
- Agent 能正常跑（不再 400）
- GLM-5.1 能调 write_file/patch_file（不再卡死在第 11 次调用）
