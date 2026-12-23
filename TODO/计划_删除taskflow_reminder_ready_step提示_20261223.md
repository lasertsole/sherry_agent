# 删除 taskflow reminder 的 ready-step 提示计划

> **日期**: 2026-12-23
> **原因**: per-step `auto` flag + wait_all 报告 + P2 drain 已经精确通知主 Agent "哪些 auto=False step 待 dispatch"。reminder 的 `_ATTENTION_AUTO_PENDING`（ready step 提示）变成重复信息——事件驱动（wait_all/P2）比轮询驱动（reminder）更精确、更即时。去掉无影响。
> **额外清理**: per-step `auto` flag（默认 True）替代了全局 `auto_dispatch_initial_ready` / `auto_dispatch_all_ready_on_resume` config flag。全局开关是更粗粒度的旧机制（全开或全关），per-step `auto` 是更细粒度的替代（每个 step 独立决定）。`auto_dispatch_waves_enabled()` 检查这两个全局 flag，永远返回 True（都默认 True），`_ATTENTION_AUTO_PENDING + not auto_dispatch_waves_enabled()` 是死代码。删除全局 flag + `auto_dispatch_waves_enabled()` + 死代码路径。
> **保留**: `_ATTENTION_BLOCKED`（step 需要决策 replan/cancel）和 `_ATTENTION_FAILED_SPAWN`（auto-dispatch 失败需 retry）的 reminder 保留——这些不是"待 dispatch"而是"需要模型决策/重试"，wait_all/P2 不覆盖。

## 现有机制

`workspace/prompt_builder.py` + `agent/middlewares/reminder_catalog/sources.py`：

| attention 级别 | 含义 | cooldown | 删除？ |
|---|---|---|---|
| `_ATTENTION_NONE` | 无待处理 | 5（默认） | 保留 |
| `_ATTENTION_AUTO_PENDING` | READY step，auto-dispatch 会处理 | 5（开着）/ 缩短（关着） | **删除** |
| `_ATTENTION_FAILED_SPAWN` | auto-dispatch 失败，需 retry | 缩短 | 保留 |
| `_ATTENTION_BLOCKED` | step 需要决策 | 缩短 | 保留 |

`_taskflow_cooldown()`（`sources.py:430-448`）的逻辑：
```python
attention = taskflow_attention(session_id)
if attention in (_ATTENTION_BLOCKED, _ATTENTION_FAILED_SPAWN):
    return shortened_cooldown  # 保留
if attention == _ATTENTION_AUTO_PENDING and not auto_dispatch_waves_enabled():
    return shortened_cooldown  # 删除：per-step auto 替代全局开关
return _TASKFLOW_IDLE_COOLDOWN  # 保留
```

## 改动

### 1. 删除 `_ATTENTION_AUTO_PENDING` — `workspace/prompt_builder.py`

```python
# 删除常量:
_ATTENTION_AUTO_PENDING = "auto_pending"  # 删除

# taskflow_attention() 里删除 auto_pending 分支:
# 旧:
for step in _taskflow_ready_steps(steps, provider.step_status):
    if _spawn_failed(step):
        strongest = _ATTENTION_FAILED_SPAWN
    elif strongest == _ATTENTION_NONE:
        strongest = _ATTENTION_AUTO_PENDING  # 删除
# 新:
for step in _taskflow_ready_steps(steps, provider.step_status):
    if _spawn_failed(step):
        strongest = _ATTENTION_FAILED_SPAWN
    # auto=True ready step: auto-dispatch 会处理，不算 attention
    # auto=False ready step: wait_all/P2 drain 通知，不算 attention

# has_undispatched_ready_steps() 删除 auto_pending:
# 旧:
return taskflow_attention(session_id) in (
    _ATTENTION_AUTO_PENDING,  # 删除
    _ATTENTION_FAILED_SPAWN,
)
# 新:
return taskflow_attention(session_id) == _ATTENTION_FAILED_SPAWN
```

### 2. 删除 auto_pending cooldown 路径 — `agent/middlewares/reminder_catalog/sources.py`

```python
# _taskflow_cooldown() 删除 auto_pending 分支:
# 旧:
if attention in (_ATTENTION_BLOCKED, _ATTENTION_FAILED_SPAWN):
    return shortened_cooldown
if attention == _ATTENTION_AUTO_PENDING and not auto_dispatch_waves_enabled():
    return shortened_cooldown  # 删除
return _TASKFLOW_IDLE_COOLDOWN
# 新:
if attention in (_ATTENTION_BLOCKED, _ATTENTION_FAILED_SPAWN):
    return shortened_cooldown
return _TASKFLOW_IDLE_COOLDOWN
```

### 3. 删除 auto_pending import + 死代码清理 — `agent/middlewares/reminder_catalog/sources.py`

```python
# 旧:
from workspace.prompt_builder import (
    _ATTENTION_AUTO_PENDING,  # 删除
    _ATTENTION_BLOCKED,
    _ATTENTION_FAILED_SPAWN,
    ...
    auto_dispatch_waves_enabled,  # 删除（死代码：两个 config flag 都 True，永远返回 True）
    taskflow_attention,
)
```

### 4. 删除全局 auto-dispatch config flag + `auto_dispatch_waves_enabled()` — `workspace/prompt_builder.py` + `config/features/agent_side/taskflow_infra.py`

per-step `auto` flag（默认 True）替代了全局开关。删除：

**`workspace/prompt_builder.py`**：
```python
# 删除函数（被 per-step auto 替代）:
def auto_dispatch_waves_enabled() -> bool:
    return bool(TASKFLOW_INFRA["auto_dispatch_initial_ready"]) and bool(
        TASKFLOW_INFRA["auto_dispatch_all_ready_on_resume"]
    )
```

**`config/features/agent_side/taskflow_infra.py`**：
```python
# 删除 TypedDict 字段:
auto_dispatch_initial_ready: bool       # line 57
auto_dispatch_all_ready_on_resume: bool # line 62

# 删除配置值:
"auto_dispatch_initial_ready": True,       # line 132
"auto_dispatch_all_ready_on_resume": True, # line 135
```

> **per-step `auto` 替代全局开关**：`auto=True`（默认）= 该 step 依赖满足时自动 dispatch。`auto=False` = 等手动 dispatch。全局开关是"全开或全关"的粗粒度控制，per-step 是"每个 step 独立决定"的细粒度替代。全局开关不再需要。
>
> **per-call `auto_dispatch` 参数保留**：`plan`/`resume`/`update_steps` 的 `auto_dispatch=False` 参数（per-call）仍然有用——"这次调用不 dispatch 任何 step"。这是 per-call 控制，不是 per-step，与 per-step `auto` flag 不冲突。

### 5. `_build_taskflow_block` 不再提示 ready step 待 dispatch

`_build_taskflow_block()`（`prompt_builder.py:472`）渲染 board 时，ready step 仍显示状态但不提示"awaiting dispatch"——因为 wait_all/P2 drain 已经通知了。

```python
# _build_taskflow_block 里 ready step 的描述:
# 旧: "ready (awaiting dispatch)" 或 "ready (auto-dispatch will start)"
# 新: 只显示 "ready"（状态信息，不含 dispatch 建议）
```

### 5. 删除测试 — `tests/agent/middlewares/test_taskflow_reminder_ready.py`

删除 `test_taskflow_reminder_ready.py`（测试 auto_pending reminder 的 ready-step 提示）。保留 blocked/failed_spawn 的 reminder 测试。

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `workspace/prompt_builder.py` | 删除 `_ATTENTION_AUTO_PENDING` + `auto_dispatch_waves_enabled()` + `taskflow_attention()` 的 auto_pending 分支 + `has_undispatched_ready_steps()` 的 auto_pending | ~12行删 |
| `agent/middlewares/reminder_catalog/sources.py` | 删除 `_taskflow_cooldown()` 的 auto_pending 分支 + 删除 import（`_ATTENTION_AUTO_PENDING`, `auto_dispatch_waves_enabled`） | ~7行删 |
| `config/features/agent_side/taskflow_infra.py` | 删除 `auto_dispatch_initial_ready` / `auto_dispatch_all_ready_on_resume` TypedDict 字段 + 配置值 | ~4行删 |
| `tests/agent/middlewares/test_taskflow_reminder_ready.py` | 删除（或改为只测 blocked/failed_spawn） | ~文件删 |

**总计**: ~23行删

## 验证

```bash
# blocked/failed_spawn reminder 不退化
uv run pytest tests/agent/middlewares/reminder_catalog/ -q -k "blocked or failed"

# auto_pending 不再被引用
grep -rn "_ATTENTION_AUTO_PENDING\|auto_pending" --include="*.py" agent/ workspace/ tests/
# 期望: 无输出

# 全量回归
uv run pytest tests/agent/middlewares/reminder_catalog/ -q
uv run pytest tests/agent/tools/taskflow/ -q -k "not llm_e2e"
```

## 风险

- **auto_dispatch 全局关闭时**：原来 `_ATTENTION_AUTO_PENDING + not auto_dispatch_waves_enabled()` 会缩短 cooldown 提醒主 Agent 手动 dispatch。删除后，全局关闭 auto-dispatch 时 ready step 不再被 reminder 提示。但 per-step `auto` flag 替代了全局开关——主 Agent 用 `auto=False` per-step 控制，wait_all/P2 drain 通知。全局开关退化为兼容配置，不再依赖 reminder。
- **blocked/failed_spawn 仍保留**：这些不是"待 dispatch"而是"需模型决策"，wait_all/P2 不覆盖。reminder 仍提示。安全。
- **`_build_taskflow_block` 仍显示 ready step 状态**：只是不提示"awaiting dispatch"。主 Agent 看到 board 里的 "ready" 状态仍然知道有 step 在等——只是不被催。
