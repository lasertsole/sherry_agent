# 问题：GLM-5.1 通过 agent 中间件链 streaming 报错

- 日期：2026-12-02
- 模型：GLM-5.1（InferHub 代理 http://7.183.252.114:3005/codemate/v1，stream=true + x-zcode-agent header）
- 症状：直接调 bind_tools + astream 正常，通过 agent 中间件链报 "An error occurred during streaming"

---

## 1. 已验证的测试矩阵

| 测试 | 工具 | 中间件 | streaming | 结果 |
|------|------|--------|:---------:|:----:|
| astream 无工具 | 0 | 无 | True | ✅ |
| astream + bind_tools | 34 | 无 | True | ✅ tool_calls 正确 |
| ainvoke + bind_tools + streaming=True | 34 | 无 | True (内部) | ✅ tool_calls 正确 |
| Agent (create_agent) | 34 | 全部 | True | ❌ "An error occurred during streaming" |

## 2. 关键差异

直接调用和 agent 调用的区别：
1. Agent 经过 ~30 个中间件的 wrap_model_call
2. Agent 的系统提示词更长（persona + memory + skills + reminders）
3. Agent 可能修改请求参数（thinking payload, tool_choice 等）

## 3. 根因（已定位）

**ThinkingControl 中间件发送了代理不接受的 thinking 格式。**

ThinkingControl 对 GLM-5 系列模型应用 thinking floor（`{'type': 'low'}`），即使 `LLM_THINKING_ENABLED=False`。InferHub 代理（InferHub）不接受 `{'type': 'low'}` 格式，返回 400。

验证：
| thinking 参数 | 结果 |
|---|---|
| `{'type': 'low'}` | ❌ 400 "request param is invalid" |
| `{'type': 'enabled', 'budget_tokens': 8000}` | ✅ |
| 不传 thinking | ✅ |

API 请求体（从 agent 捕获）：
```
extra_body: {'thinking': {'type': 'low'}}
```

## 4. 修法

在 ThinkingControl 或 reasoning_payload.py 中，对InferHub 代理的 GLM-5.1：
- 不发 `{'type': 'low'}` 格式
- 改为不发 thinking（`extra_body` 不含 thinking），或发 `{'type': 'enabled', 'budget_tokens': N}`

具体修法待定——可能是：
1. 配置层面：在 `.models` 里设一个标志禁用 thinking floor
2. 代码层面：在 `reasoning_payload.py` 的 thinkingLevelMap 里对 GLM-5.1 通过InferHub 代理时不加 floor
3. 最简单：在 model_config 里清空 `frequency_penalty`/`presence_penalty` 并不传 thinking extra_body

> 2026-12-03 定案：以上都不是最终方案。落地的是**按 session 的自定义思考映射**（`wire_format: "extra-body-thinking"`：等级写 `extra_body.thinking.type`，按级别补 `budget_tokens`），不经任何环境变量、也不按 provider 字符串嗅探。
