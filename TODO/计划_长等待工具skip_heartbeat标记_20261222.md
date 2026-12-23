# 长等待工具 skip_heartbeat 标记计划

> **日期**: 2026-12-22
> **问题**: `taskflow_wait_all` 和 `sessions_yield` 是长等待工具，阻塞期间心跳 stale 持续累加（tool 名不变、iter 不变），20 分钟后设 `HEARTBEAT_KILLED=True`。虽然 kill flag 不中断当前 tool，但 tool 返回后 agent 被强制终止，浪费了等待期间的工作。
> **方案**: 给这两个工具的 metadata 加 `skip_heartbeat: True`。心跳已有检查逻辑（`heartbeat_staleness/core.py:286-294`），设了就完全跳过 stale 检查。不需要改任何心跳代码。

## 现有机制

`heartbeat_staleness/core.py:284-294`：
```python
tool = getattr(request, "tool", None)
metadata = getattr(tool, "metadata", None)
if isinstance(metadata, dict) and metadata.get("skip_heartbeat", False):
    state_register_mem.set_state(session_id, _STATE_KEY_SKIP, True)
    # 不设 HEARTBEAT_TOOL，心跳 tick 看到 _STATE_KEY_SKIP=True 直接返回
    return None
```

心跳 tick（`core.py:110-118`）：
```python
if state_register_mem.get_state(session_id, _STATE_KEY_SKIP, False):
    # skip_heartbeat tool 等待中，不算 stall
    return  # 直接返回，不检查 stale
```

tool 返回后（`core.py:300-303`）：
```python
def _after_tool_call_impl(self, request):
    state_register_mem.set_state(session_id, _STATE_KEY_TOOL, None)
    state_register_mem.set_state(session_id, _STATE_KEY_SKIP, False)  # 清除 skip
```

**已使用 `skip_heartbeat` 的工具**：
- `question`（`question.py:181`）— 等人类输入
- `exit_plan_mode`（`exit_plan_mode.py:111`）— 等人类审批

## 工具分析

| 工具 | 阻塞？ | 自身超时 | 默认值 | 需要 skip_heartbeat？ |
|---|---|---|---|---|
| `taskflow_wait_all` | ✅ | 动态计算（最长链 × step_timeout） | 300s → 动态（可达 70+ 分钟） | **✅ 必须** |
| `sessions_yield` | ✅ | `timeout_seconds` 参数 | 300s（可被设更高） | **✅ 建议** |
| `sessions_send` | ❌ | — | — | ❌ 不需要（`wait_for_reply=False`，立即返回） |
| `terminal` | ❌ | 120s | 120s | ❌ 不需要（< 20 分钟） |
| `python_repl` | ❌ | 120s | 120s | ❌ 不需要（< 20 分钟） |
| `browser` | ❌ | per-call `timeout_s` | 5s | ❌ 不需要 |
| `web_fetch/search` | ❌ | 15-30s | — | ❌ 不需要 |
| `taskflow` 其他 action | ❌ | — | — | ❌ 不需要（create/plan/dispatch/resume 都快） |

## 改动

### 1. `taskflow_wait_all` 加 `skip_heartbeat`

`taskflow_wait_all` 是通过 `@tool("taskflow_wait_all")` 装饰器注册的（`taskflow_wait_all.py:465`）。metadata 在 merged 工具层设置。

**方式 A**（直接在函数装饰器后设）：
```python
# taskflow_wait_all.py, line 465 后:
@tool("taskflow_wait_all")
async def taskflow_wait_all(...):
    ...

taskflow_wait_all.metadata = {
    "skip_heartbeat": True,
}
```

**方式 B**（在 merged 工具层设）：

`taskflow_merged.py` 的 `_MergedTaskflowTool` 在构建时为每个 action 子工具设 metadata。`wait_all` action 的底层工具是 `taskflow_wait_all`，需要在 `_STEP_TOOLS` dict 构建 时或 `tool_spec` 函数里加 metadata。

实际最简单的是方式 A——直接在 `taskflow_wait_all.py` 的函数定义后设 `.metadata`。

### 2. `sessions_yield` 加 `skip_heartbeat`

`sessions_yield` 在 `runtime_tools.py:206` 通过 `@tool` 装饰器注册。已有 metadata（`runtime_tools.py:417`）：

```python
# runtime_tools.py, line 417 现有:
sessions_yield_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "session",
}

# 改为:
sessions_yield_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "session",
    "skip_heartbeat": True,  # 新增: yield 等待子 Agent，可能超过心跳 20 分钟阈值
}
```

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/tools/taskflow/tools/taskflow_wait_all.py` | 函数后加 `.metadata = {"skip_heartbeat": True}` | ~2行增 |
| `agent/tools/subagent/tools/runtime_tools.py` | `sessions_yield` metadata 加 `"skip_heartbeat": True` | ~1行改 |

**总计**: ~3行

## 验证

```bash
# wait_all skip_heartbeat 生效
uv run pytest tests/agent/tools/taskflow/ -q -k "wait_all"

# sessions_yield skip_heartbeat 生效
uv run pytest tests/agent/tools/subagent/ -q -k "yield"

# 心跳 skip 逻辑不退化
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q

# 全量回归
uv run pytest tests/agent/tools/taskflow tests/agent/tools/subagent tests/agent/middlewares/heartbeat_staleness -q -k "not llm_e2e"
```

## 风险

- **skip_heartbeat 期间心跳完全不监控**: wait_all/yield 等待期间，如果 agent 进程 hang（死锁、网络断开），心跳不会检测到。但子 Agent 的 `step_timeout`（asyncio.wait_for 硬超时）仍然生效——子 Agent 超时后 settled，wait_all 检测到并返回。agent 进程级 hang 是更外层的进程管理问题（supervisor/cgroup），不是心跳的职责。
- **sessions_yield 默认 300s 安全**: 即使不加 skip_heartbeat，300s < 20 分钟也不会触发心跳。加它是防御性的——防止用户/模型传 `timeout_seconds=1500` 等。
- **taskflow_wait_all 动态超时**: 加了 skip_heartbeat 后，之前计划的"心跳动态覆盖"（`HEARTBEAT_STALE_OVERRIDE`）不再需要。wait_all 超时由层 1（动态计算）+ 层 3（step_timeout）管，心跳完全跳过。简化了 wait_all 超时计划。
