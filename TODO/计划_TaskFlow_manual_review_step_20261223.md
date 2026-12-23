# TaskFlow per-step auto/manual dispatch 计划

> **日期**: 2026-12-23
> **问题**: wait_all 等所有 DISPATCHED step 完成后返回，主 Agent 拿到全部结果。但如果需要在某个 step 执行前插入检查点——主 Agent 审查前序结果、调整该 step 的任务再放行——当前没有 per-step 的"不自动 dispatch"标记。
> **方案**: step 加 `auto` flag（默认 True）。`auto=True` 的 step 在依赖满足时自动 dispatch（现有行为）。`auto=False` 的 step 不自动 dispatch，等主 Agent 审查前序结果后手动 dispatch（可调整任务）。per-step 决定，不是 per-plan。
> **依赖**: P2 合并已实现（`completion_coalesce_enabled` + `count_dispatched_steps` + `SubagentCompletionDrainMiddleware`），主 Agent 在所有 DISPATCHED step 完成后被唤醒一次。

## 机制

```
planner 规划:
  step-1 (探索, auto=True)  →  step-2 (实现, auto=False)  →  step-3 (验证, auto=True)

auto-dispatch:
  step-1 auto=True → 自动 dispatch → 子 Agent 探索
  step-1 完成 → step-2 auto=False → 不 dispatch（拦住）→ step-3 BLOCKED

  → 所有 DISPATCHED step settled → wait_all 返回
  → P2 唤醒主 Agent，drain step-1 结果

主 Agent 醒来:
  拿到 step-1 结果（探索发现）
  审查 → 调整 step-2 任务（加边界提示）
  dispatch(step_ids=['step-2']) → step-2 带着调整后的任务执行
  → step-2 完成 → step-3 auto=True → auto-dispatch
  → wait_all → 等 step-3 完成
```

**拦在 auto=False 的 step 执行前**——主 Agent 先看前序结果，调整该 step 任务，再放行。step 带着主 Agent 的指导跑，不是盲目跑。

## 改动

### 1. 新增 step 字段 — `agent/tools/taskflow/tools/_shared.py`

```python
# _OPTIONAL_STEP_FIELDS (line 272) 加:
"auto",  # True (default) = auto-dispatch when deps met; False = wait for manual dispatch
```

### 2. auto-dispatch 跳过 auto=False step — `agent/tools/taskflow/tools/taskflow_dispatch.py`

`auto=False` 的 step 不自动 dispatch。在 auto-dispatch 的 ready step 收集逻辑里过滤：

```python
# taskflow_dispatch.py, auto-dispatch 的 ready step 收集处:
# 旧: ready_steps = [s for s in steps if step_status(s) == StepStatus.READY]
# 新:
ready_steps = [
    s for s in steps
    if step_status(s) == StepStatus.READY
    and s.get("auto", True)  # auto=False 的 step 不自动 dispatch（默认 True）
]
```

> **只影响 auto-dispatch**：主 Agent 手动调 `taskflow(action='dispatch', step_ids=['step-2'])` 不受影响——显式 dispatch 可以 dispatch auto=False step。
>
> **wait_all 自然停下**：auto=False step 是 READY 不是 DISPATCHED → wait_all 不等它 → 在它之前返回。

### 3. planner 提示词 — `agent/tools/taskflow/tools/taskflow_plan.py`

`_SYSTEM_PROMPT` 加 `auto` 说明：

```
* A step may carry ``auto: false`` to prevent auto-dispatch: the step
  is NOT auto-dispatched when its dependencies complete. The main agent must
  review upstream results and explicitly dispatch it (possibly with an adjusted
  task). Use this for checkpoint steps where the main agent should inspect
  previous results before this step runs. Default is ``auto: true``. Do NOT
  overuse: every auto=false step adds one main-agent turn (cost).
```

### 4. merged 工具参数 — `agent/tools/taskflow/tools/taskflow_merged.py`

`TaskflowStepInput` 加 `auto` 参数（`run_task` action 时可传）：

```python
# taskflow_merged.py TaskflowStepInput 加:
auto: bool | None = Field(
    default=None,
    description="run_task: True (default) = auto-dispatch when deps met; False = wait for manual dispatch after review.",
)
```

`run_task` 传到 step 创建时写入 `step["auto"]`（None → 默认 True）。

### 5. wait_all 报告提示 — `agent/tools/taskflow/tools/taskflow_wait_all.py`

wait_all 返回时，如果有 auto=False step 处于 READY 状态，报告里提示主 Agent：

```python
# wait_all 的报告里，检查是否有 auto=False + READY 的 step:
manual_dispatch_ready = [
    s for s in steps
    if step_status(s) == StepStatus.READY
    and not s.get("auto", True)  # auto=False, 等待手动 dispatch
]
if manual_dispatch_ready:
    lines.append(
        f"  Manual dispatch checkpoint: step(s) {[s.get('step_id') for s in manual_dispatch_ready]} "
        "are READY but require manual dispatch. Review upstream results, then "
        "call taskflow(action='dispatch', step_ids=[...])."
    )
```

### 6. P2 drain 注入 auto 提示 — `agent/middlewares/subagent_completion_drain/core.py`

主 Agent 可能调了 `wait_all`（wait_all 报告有提示，见 §5），也可能没调——靠 P2 auto-turn 醒来。后者没有 wait_all 报告，主 Agent 不知道有 auto=False step 待 dispatch。

在 `SubagentCompletionDrainMiddleware` 注入消息时检查 auto=False READY step：

```python
# subagent_completion_drain/core.py, 注入消息构建处:
from agent.tools.taskflow.registry import store_sqlite as taskflow_store
from agent.tools.taskflow.tools._shared import step_status
from agent.tools.taskflow.config import StepStatus

# 在注入消息末尾追加 auto 提示
for flow_id in relevant_flow_ids:
    try:
        flow = await taskflow_store.get_flow(flow_id, session_id)
        steps = ((flow or {}).get("state") or {}).get("steps") or []
        manual_dispatch_ready = [
            s for s in steps
            if isinstance(s, dict)
            and step_status(s) == StepStatus.READY.value
            and not s.get("auto", True)  # auto=False, 等待手动 dispatch
        ]
        if manual_dispatch_ready:
            ids = [str(s.get("step_id")) for s in manual_dispatch_ready]
            injection += (
                f"\nManual dispatch checkpoint: step(s) {ids} "
                "are READY but require manual dispatch. Review upstream results, then "
                "call taskflow(action='dispatch', step_ids=[...])."
            )
    except Exception:
        pass  # fail-open: 提示是建议性的，不影响 drain 本身
```

> **两条路径都提示**：
> - 调了 `wait_all`：wait_all 报告提示（§5）
> - 没调 `wait_all`：P2 drain 注入提示（§6）
>
> 不管主 Agent 怎么醒来，都知道有 auto step 待 dispatch。

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/tools/taskflow/tools/_shared.py` | `_OPTIONAL_STEP_FIELDS` 加 `"auto"` | ~1行 |
| `agent/tools/taskflow/tools/taskflow_dispatch.py` | auto-dispatch 过滤 `auto` step | ~3行 |
| `agent/tools/taskflow/tools/taskflow_plan.py` | `_SYSTEM_PROMPT` 加 auto 说明 | ~4行 |
| `agent/tools/taskflow/tools/taskflow_merged.py` | `TaskflowStepInput` 加 `auto` 参数 | ~3行 |
| `agent/tools/taskflow/tools/taskflow_wait_all.py` | 报告提示 auto READY step | ~6行 |
| `agent/middlewares/subagent_completion_drain/core.py` | P2 drain 注入 auto 提示（没调 wait_all 时） | ~12行 |

**总计**: ~29行

## 验证

```bash
# auto=False step 不被 auto-dispatch
uv run pytest tests/agent/tools/taskflow/ -q -k "auto"

# 显式 dispatch 仍能 dispatch auto step
uv run pytest tests/agent/tools/taskflow/ -q -k "dispatch and auto"

# wait_all 报告提示
uv run pytest tests/agent/tools/taskflow/ -q -k "wait_all and auto"

# 全量回归
uv run pytest tests/agent/tools/taskflow -q -k "not llm_e2e"
```

## 风险

- **主 Agent 不 dispatch**：如果主 Agent 醒来后忘记 dispatch auto=False step，flow 卡在 READY。缓解：wait_all 报告 + P2 drain 提示 + reminder_catalog 缩短 cooldown。sweeper 最终清理无进展的 flow。
- **成本增加**：每个 auto=False step 增加一轮主 Agent model call（审查 + dispatch）。planner 提示词强调"Do NOT overuse"。
- **与 P2 合并的交互**：auto=False step 不是 DISPATCHED → 不计入 `count_dispatched_steps` → 所有 DISPATCHED step 完成后 count=0 → P2 唤醒主 Agent。正确行为。
- **与 wait_all 的交互**：wait_all 等 DISPATCHED step。auto=False step 是 READY 不是 DISPATCHED → wait_all 不等它 → 在它之前自然停下。正确行为。
- **链复用**：auto=False step 不 dispatch → 链在此暂停。主 Agent dispatch 后链继续。这是期望行为——检查点暂停链。
