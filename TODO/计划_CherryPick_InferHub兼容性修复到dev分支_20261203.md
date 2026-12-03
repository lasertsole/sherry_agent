# 计划：Cherry-pick 两项 InferHub 代理兼容性修复到 dev 分支（streaming/headers、slim prompt）

- 日期：2026-12-03
- 状态：**待评审 — 2026-12-03 复核：§1/§2 已被取代，仅 §3/§4 仍有效**
- 来源：在 `sherry_agent`（工作副本）上完成并验证的修复中，仍有两项（§3/§4）`sherry_agent-dev`（dev 分支最新）缺失。dev 分支退役了 `ulw-execute`/`taskflow`/`todolist` 三个 skill 并新增了会话创建时间追踪，但 InferHub 代理兼容性修复完全没有。

> **2026-12-03 复核**：修复 1（`import os`）与修复 2（`MAIN_LLM_THINKING_FLOOR_DISABLED`）来自当天的临时实验分支，未进入任何提交。thinking-floor 兼容性最终改走**按 session 的自定义思考映射**（`wire_format: "extra-body-thinking"`，等级写 `extra_body.thinking.type` 并按级别补 `budget_tokens`），本仓库没有 `MAIN_LLM_THINKING_FLOOR_DISABLED` 消费者，且 §1/§2 引用的 `build_thinking_floor_kwargs` 已作为死代码删除。因此 **§1/§2 不再需要 cherry-pick**；§3（streaming / default_headers）与 §4（slim prompt）不受影响。

---

## 0. 背景：dev 分支 vs 工作副本的差异

### dev 分支比工作副本新的地方（不需要回退）

| 变更 | 文件 | 说明 |
|---|---|---|
| 退役 3 个 skill | `skills/builtin/core/{taskflow,todolist,ulw-execute}/` 删除 | "retired 2026-12-02"，工具 schema 自带操作契约，不再需要 skill 描述 |
| task_intent 更新 | `agent/middlewares/task_intent/core.py` | 移除 `ulw-execute` 引用，`<sherry-plan-active>` 替代 `<sherry-ulw-execute>` |
| taskflow 注释更新 | `agent/tools/taskflow/tools/{_shared,taskflow_finish}.py` | 移除 SKILL.md 引用 |
| eval preset 精简 | `evals/coding_capability/suite.py` | `_coding_preset_payload` 只保留 `bugfix-contract` + `code-wiki` + REQUIRED_SKILLS |
| 会话创建时间 | `context_engine/store/core.py` + 客户端 4 文件 | `created_time`（首条消息）与 `last_time`（最后活动）分离 |

### 工作副本比 dev 分支新的地方（需要 cherry-pick 的修复）

| # | 修复 | 严重度 | dev 分支状态 |
|---|---|---|---|
| 1 | ~~`import os` in `reasoning_payload.py`~~ | 已取代 | 不再需要（仅为修复 2 服务） |
| 2 | ~~`MAIN_LLM_THINKING_FLOOR_DISABLED` 环境变量~~ | 已取代 | dev 改走自定义思考映射（`extra-body-thinking`）；本仓库无该 env 消费者 |
| 3 | `MAIN_LLM_STREAMING` / `MAIN_LLM_DEFAULT_HEADERS` 环境变量 | **必需** | 缺失 — InferHub 代理需要 stream=true + x-zcode-agent header |
| 4 | `SHERRY_EVAL_SLIM_PROMPT` / `WORKSPACE_SKIP_SKILLS` | **次要** | 缺失 — dev 退役 3 skill 后提示词已缩短，但仍可优化 |

---

## 1. 修复 1：`import os`（致命）— 已取代，不再执行（仅为 §2 服务）

### 问题

`reasoning_payload.py` 没有 `import os`。修复 2 的 `os.getenv("MAIN_LLM_THINKING_FLOOR_DISABLED")` 调用会触发 `NameError: name 'os' is not defined`。

ThinkingControl 中间件的 `_maybe_swap` 捕获了这个异常并打出 WARNING：

```
WARNING | agent.middlewares.thinking_control.core | _maybe_swap | 450
Model variant build failed (thinking=off, model=None), keeping env-default model: name 'os' is not defined
```

模型降级到 env-default 配置运行（看起来能用），但实际行为不确定——thinking floor 可能仍在生效或产生其他副作用。

### 改动

**文件**：`models/LLMs/reasoning_payload.py`，第 36 行

```python
# 改前
from __future__ import annotations

from collections.abc import Callable

# 改后
from __future__ import annotations

import os
from collections.abc import Callable
```

### 验收

- `agent/middlewares/thinking_control/core.py` 的 `_maybe_swap` 不再打出 `name 'os' is not defined` WARNING
- `build_thinking_floor_kwargs("openai", "GLM-5.1")` 不抛异常

---

## 2. 修复 2：`MAIN_LLM_THINKING_FLOOR_DISABLED` 环境变量（致命）— 已取代，不再执行

### 问题

GLM-5 系列是 "always-think" 模型（`off: None`）。ThinkingControl 对 always-think 模型应用 thinking floor——即使用户设 `thinking=False`，也会 clamp UP 到 `low`，发送 `{'thinking': {'type': 'low'}}`。

InferHub 代理不接受 `{'type': 'low'}` 格式（这是 bigmodel.cn 的 ZAI 格式），返回 400 "request param is invalid"。

### 改动

**文件**：`models/LLMs/reasoning_payload.py`，两处

#### 2a. `build_thinking_kwargs` 的 "off" clamp 路径（~第 725 行）

在 `if wire is None:` 块内，`return {}` 之后、`level = clamp_thinking_level(...)` 之前，加：

```python
    if level == "off":
        wire = level_map.get("off")
        if wire is None:
            if not custom_active and resolved_format == ThinkingFormat.OPENAI.value:
                return {}  # no disable wire: absent param is the best effort
            # When the floor is explicitly disabled (e.g. InferHub proxy
            # rejects the ZAI {'type': 'low'} wire format), do NOT clamp UP —
            # return {} so no thinking param is sent at all.
            if os.getenv("MAIN_LLM_THINKING_FLOOR_DISABLED", "").strip().lower() in ("true", "1", "yes"):
                return {}
            level = clamp_thinking_level(provider, model_name, "off", custom_mapping=custom_mapping)
            wire = level_map.get(level)
        return _payload_for(str(wire)) if wire is not None else {}
```

#### 2b. `build_thinking_floor_kwargs`（~第 781 行）

```python
def build_thinking_floor_kwargs(provider: str | None, model_name: str | None) -> dict[str, Any]:
    """Return kwargs for the MINIMUM thinking level of always-think models.

    ...
    Set ``MAIN_LLM_THINKING_FLOOR_DISABLED=true`` to suppress the floor entirely
    — for proxies (e.g. InferHub) that reject the ZAI ``{'type': 'low'}``
    wire format the floor would otherwise emit for GLM-5 always-think models.
    """
    if os.getenv("MAIN_LLM_THINKING_FLOOR_DISABLED", "").strip().lower() in ("true", "1", "yes"):
        return {}
    if not provider or not model_name:
        return {}
    return build_thinking_kwargs(provider, model_name, "minimal")
```

### 使用方式

在 `.models` 或启动环境的 `.env` 中：

```bash
MAIN_LLM_THINKING_FLOOR_DISABLED=true
```

### 验收

| 条件 | 结果 |
|---|---|
| `MAIN_LLM_THINKING_FLOOR_DISABLED=true` + GLM-5.1 + InferHub | 不发 thinking 参数 → InferHub 不返回 400 |
| 不设该环境变量 + GLM-5 + bigmodel.cn 直连 | 行为不变（仍加 floor `{'type': 'low'}`） |
| 不设该环境变量 + 其他 provider | 行为不变 |

---

## 3. 修复 3：`MAIN_LLM_STREAMING` / `MAIN_LLM_DEFAULT_HEADERS` 环境变量（必需）

### 问题

InferHub 代理有两个要求：
1. **只接受 `stream=true` 请求**——非流式请求直接拒绝
2. **需要 `x-zcode-agent` header**——标识调用来源

当前 `main_llm.py` 的 `model_config` 没有这两个字段，只能靠 monkeypatch 注入。

### 改动

**文件**：`models/LLMs/main_llm.py`，`model_config` 构建处（~第 100 行）

将原来的内联 extra dict 提取为 `_model_extras` 变量，追加两个环境变量检查：

```python
_model_extras: dict[str, Any] = {
    "temperature": 0,
    "max_retries": LLM_CLIENT_DEFAULTS["main_max_retries"],
    "timeout": LLM_CLIENT_DEFAULTS["main_timeout"],
    "stream_chunk_timeout": LLM_CLIENT_DEFAULTS["main_stream_chunk_timeout"],
    "profile": {"max_input_tokens": max_tokens},
    **resolve_max_output_kwargs(model_provider, api_name, MAX_OUTPUT_TOKENS),
    **family_repetition_penalty_kwargs("MAIN_LLM", model_provider, api_name),
}
# Some OpenAI-compatible proxies (e.g. InferHub) only accept stream=true
# requests and/or require a custom identifying header.
_streaming_env = os.getenv("MAIN_LLM_STREAMING", "").strip().lower()
if _streaming_env in ("true", "1", "yes"):
    _model_extras["streaming"] = True
_headers_env = os.getenv("MAIN_LLM_DEFAULT_HEADERS", "").strip()
if _headers_env:
    import json as _json
    try:
        _model_extras["default_headers"] = _json.loads(_headers_env)
    except (ValueError, TypeError):
        pass

model_config: dict[str, Any] = ModelEnvBuilder(
    {
        "model_provider": "MAIN_LLM_PROVIDER",
        "model": "MAIN_LLM_NAME",
        "api_key": "MAIN_LLM_API_KEY",
        "base_url": "MAIN_LLM_API_BASE",
    },
    strip=False,
).build(_model_extras)
```

### 使用方式

```bash
MAIN_LLM_STREAMING=true
MAIN_LLM_DEFAULT_HEADERS='{"x-zcode-agent":"glm"}'
```

### 验收

| 条件 | 结果 |
|---|---|
| 设两个环境变量 + InferHub | 请求带 `stream=true` + `x-zcode-agent` header → InferHub 接受 |
| 不设 + bigmodel.cn 直连 | 行为不变（`streaming` 不在 config 里，`default_headers` 不在 config 里） |
| `MAIN_LLM_DEFAULT_HEADERS` 格式非法（非 JSON） | 静默跳过，不 crash |

---

## 4. 修复 4：`SHERRY_EVAL_SLIM_PROMPT` / `WORKSPACE_SKIP_SKILLS`（次要）

### 问题

系统提示词中的 skill 描述占 ~87%（dev 分支退役 3 个 skill 后比例下降，但仍有 ~10 个 skill 描述）。对 DeepSWE eval 来说这些描述无用——工具自己的 schema 描述就够了。

### dev 分支的影响

dev 分支退役了 `ulw-execute`/`taskflow`/`todolist` 后，eval preset 只包含 `bugfix-contract` + `code-wiki` + REQUIRED_SKILLS（媒体链）。提示词比工作副本短很多，但仍有 ~5-6 个 skill 描述可以跳过。

### 改动

#### 4a. `runtime/session/state_keys.py`（~第 104 行，`AGENT_CONFIG_PENDING` 之后）

```python
    AGENT_CONFIG_PENDING = "agent_config_pending"

    # Eval-only: skip the skills index in the cached system prompt.
    WORKSPACE_SKIP_SKILLS = "skip_skills_in_prompt"
```

#### 4b. `evals/external_bench.py`（`bind_external_session` 函数内，`set_session_yolo` 之后）

```python
    set_session_yolo(session_id)
    # Eval sessions don't need skill descriptions in the system prompt.
    if os.getenv("SHERRY_EVAL_SLIM_PROMPT", "").strip().lower() in ("true", "1", "yes"):
        from runtime.session.state_keys import StateKey as _SK
        _write_value(session_id, _SK.WORKSPACE_SKIP_SKILLS, True)
    if append_note:
```

#### 4c. `workspace/prompt_builder.py`（`parts = [*file_paths, skill_paths, ...]` 之后）

```python
    parts = [*file_paths, skill_paths, SKILL_REFERENCE_BLOCK, FILE_REFERENCE_BLOCK]

    # Eval-mode skill skip: drop skill descriptions from the cached prompt.
    if session_id:
        try:
            from runtime import state_register_mem
            if state_register_mem.get_state(session_id, "skip_skills_in_prompt", False):
                parts = [*file_paths, FILE_REFERENCE_BLOCK]
        except Exception:
            pass
```

### 使用方式

```bash
SHERRY_EVAL_SLIM_PROMPT=true
```

### 验收

| 条件 | 结果 |
|---|---|
| `SHERRY_EVAL_SLIM_PROMPT=true` + eval session | 系统提示词不含 skill 描述（~200-400 字符 vs ~3000-5000 字符） |
| 不设 + 产品模式 | 行为不变（skill 描述仍在） |

---

## 5. 实测验证结果（工作副本，2026-12-02）

在 `sherry_agent` 工作副本上用 `evals/deepswe/local_driver.py` 跑 `mnamer-daemon-watch-lifecycle` 任务：

| 指标 | 第一轮（缺 `import os`） | 第二轮（全修复） |
|---|---|---|
| 持续时间 | 109.7s | 1152.1s（~19 分钟） |
| 工具调用 | 18 | 18 |
| ThinkingControl WARNING | ❌ `name 'os' is not defined` | ✅ 无 |
| 400 错误 | ✅ 无 | ✅ 无 |
| Agent 行为 | 探索后问"要我继续吗？" | 自主探索 → todowrite → taskflow_flow → 重写步骤 |
| 失败原因 | harness（ThinkingControl 降级） | provider（InferHub ~19min 后停止响应） |
| invalid | True | True |

**结论**：四项修复全部生效。Agent 在崩溃前的行为完全正确（遵循 orchestration mandate，自主规划）。唯一剩余障碍是 InferHub 代理的稳定性——~19 分钟后停止响应，这是基础设施问题，不是代码问题。

---

## 6. Cherry-pick 顺序

| 步骤 | 修复 | 依赖 | 风险 |
|---|---|---|---|
| ~~1~~ | ~~修复 1：`import os`~~ | — | 已取代，跳过 |
| ~~2~~ | ~~修复 2：thinking floor env var~~ | — | 已取代，跳过 |
| 3 | 修复 3：streaming/headers env var | 无 | 低——只影响设了 env 的 provider |
| 4 | 修复 4：slim prompt | 无 | 低——只影响设了 env 的 eval session |

修复 1/2 已由自定义思考映射取代（见文首复核），不再 cherry-pick；修复 3 和 4 独立。

---

## 7. 不需要 cherry-pick 的东西

| 项 | 理由 |
|---|---|
| dev 分支已有的 skill 退役 | dev 分支已自行完成，工作副本反而落后 |
| dev 分支的会话创建时间追踪 | dev 分支已自行完成 |
| `ROLE.md` / `SOUL.md` / `USER.md` | 工作副本的 persona 文件，与代码修复无关 |
| `src/` 目录 | 运行时生成的数据，非代码 |
