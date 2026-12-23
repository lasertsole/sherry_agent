# sessions_yield 硬上限 + skip_heartbeat 计划

> **日期**: 2026-12-22
> **问题**: `sessions_yield` 的 `timeout_seconds` 默认 300s 但无硬上限——模型可传 `timeout_seconds=99999` 把 turn 挂 27 小时。且等待超过 20 分钟会被心跳 kill（stale 累加）。
> **方案**: (1) 加硬上限 clamp 到**当前深度的子 Agent 最大超时**（depth ladder 计算，不是固定值）。主 Agent 的子 Agent 是 depth 1，超时 = `run_timeout_seconds × 3^(max_spawn_depth - 1)` = `1800 × 3 = 5400s`（90分钟）。(2) 加 `skip_heartbeat: True`（5400s >> 20 分钟心跳阈值）。

## sessions_yield 作用

主 Agent 直接 spawn 子 Agent（不走 TaskFlow）后，调 `sessions_yield` 阻塞等所有子 Agent 完成。相当于子 Agent 的 join 操作。与 `taskflow_wait_all` 区别：yield 等的是所有 spawned 子 Agent（无 DAG），wait_all 等的是 TaskFlow flow 的 dispatched step（有 DAG/chain/retry）。

## 现状

```python
# runtime_tools.py:206-209
async def sessions_yield_runtime_tool(
    session_id: SessionId = "",
    reason: str | None = None,
    timeout_seconds: float = 300.0,  # 默认 300s，无 clamp
) -> str:
```

- 默认 300s（5分钟）
- 无硬上限——模型可传任意值
- 无 `skip_heartbeat`——等待超 20 分钟会被心跳 kill
- 超时返回 `"Yield timed out after {timeout_seconds}s. Some subagents may still be running. Use subagents_list to check."`——不 kill，模型可再调

## 改动

### 1. 硬上限 clamp — `agent/tools/subagent/tools/runtime_tools.py`

```python
# runtime_tools.py 新增:
from agent.tools.subagent.config import get_config
from agent.tools.subagent.spawn.plan import resolve_run_timeout_for_requester

# sessions_yield 函数入口加 clamp:
async def sessions_yield_runtime_tool(
    session_id: SessionId = "",
    reason: str | None = None,
    timeout_seconds: float = 300.0,
) -> str:
    # Clamp to max child timeout at current depth (depth ladder)
    # 主 Agent(depth 0)的子 Agent 是 depth 1:
    #   resolve_run_timeout_for_requester 返回 1800 × 3^(2-1) = 5400s
    max_child_timeout = resolve_run_timeout_for_requester(_session_key(session_id))
    timeout_seconds = min(float(timeout_seconds), max_child_timeout)
    # ... 现有逻辑 ...
```

> **clamp 到 depth ladder 计算的最大子 Agent 超时**：`resolve_run_timeout_for_requester`（`plan.py:59-86`）按深度阶梯算：depth 1 = `1800 × 3^1 = 5400s`（90分钟），depth 2 = `1800 × 3^0 = 1800s`（30分钟）。sessions_yield 的子 Agent 不可能超过这个值（`asyncio.wait_for` 硬取消），所以 yield 不需要等更久。
>
> **5400s（90分钟）>> 20 分钟心跳阈值**，所以 `skip_heartbeat` 是必须的。

### 2. skip_heartbeat — `agent/tools/subagent/tools/runtime_tools.py`

```python
# runtime_tools.py:417, 现有 metadata 改为:
sessions_yield_runtime_tool.metadata = {
    "scope": "both",
    "concurrent_safe": False,
    "idempotent": False,
    "side_effect_scope": "session",
    "skip_heartbeat": True,  # 新增: yield 等待子 Agent，可达 5400s > 20min 心跳阈值
}
```

> 有了 `skip_heartbeat`，yield 等待期间心跳完全跳过。depth ladder 计算的超时（depth 1 = 5400s）内子 Agent 的 `asyncio.wait_for` 硬超时确保子 Agent 一定会结束 → yield 检测到完成或超时返回。

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/tools/subagent/tools/runtime_tools.py` | `timeout_seconds` clamp + `skip_heartbeat: True` | ~3行改 |

**总计**: ~3行

## 验证

```bash
# clamp 生效
uv run pytest tests/agent/tools/subagent/ -q -k "yield and timeout"

# skip_heartbeat 生效
uv run pytest tests/agent/tools/subagent/ -q -k "yield and heartbeat"

# 全量回归
uv run pytest tests/agent/tools/subagent/ -q -k "not llm_e2e"
```

## 风险

- **5400s 内子 Agent 不完成？** 不可能——子 Agent 的 `_RunWallClock`（`asyncio.wait_for`）在 depth ladder 计算的超时（depth 1 = 5400s）硬取消。取消后 run terminalized → yield 的 event 检测到 → 返回。
- **clamp 太松（5400s = 90分钟）？** 如果所有子 Agent 都在 60s 内完成，yield 在 60s 返回（event-driven，不等满 timeout）。clamp 只防止模型传 absurd 值（如 99999s）。正常场景不受影响。
- **depth ladder 变化？** `resolve_run_timeout_for_requester` 动态读取当前 config（`max_spawn_depth`、`run_timeout_seconds`、`_DEPTH_BUDGET_MULTIPLIER=3`）。如果配置改了，clamp 自动跟随。不需要硬编码。
- **skip_heartbeat 期间不监控？** 子 Agent 的 step_timeout 是独立 asyncio.wait_for，不依赖心跳。心跳只管主 Agent 的 stale 检测——skip 后主 Agent 在 yield 期间不被误杀。
