# 计划：DelegationPressureGate 补 todowrite-but-no-taskflow 升级路径

- 日期：2026-11-24
- 状态：**待评审**
- 来源：大型任务中 agent 用 `todowrite` 创建 10 条 todo 后继续自己读自己改，不升级到 `taskflow` 委托子代理。根因：`DelegationPressureGate` 的 plan nudge(5次读取) 被 `todowrite` 满足后不再触发；warn(7)/escalate(12) 的消息只分支 `has_taskflow_dispatch`，不分支 `has_todowrite && !has_taskflow`——说的是 "call sessions_spawn" 而非"升级到 taskflow"；且触发只看读取调用次数，不看 todo 条目数——10 条 todo 的那一刻就该建议 taskflow，不该等到读完 6 个文件。**深层代价**：PTC（`ptc_compile.py:133` 遍历 TaskFlow step 的 `success_steps`）和 LDW（`ldw/replay.py:97` `plan_knowledge_from_flow` 读 TaskFlow flow DAG）的编译入口都只消费 TaskFlow 结构——todolist-only 的计划不产生 PTC/LDW 脚本，**replay 管线断裂**：每次类似任务都得从零跑完整 LLM 循环，不能随重复执行降级到脚本重放
- 风险等级：**低** —— 改一个文件（`delegation_pressure/core.py`）+ 一个配置文件；加消息分支 + 一个 todo 条目数阈值 + 读取计数阈值；不改计数逻辑框架、不改重置逻辑框架、不改工具调用路径
- 关系：独立于其他 TODO 计划

---

## 0. 问题

`DelegationPressureGate`（`agent/middlewares/delegation_pressure/core.py`）的三级触发：

| 阈值 | 现有条件 | 问题 |
|---|---|---|
| plan_nudge(5) | `!has_todowrite && !has_taskflow` → 点名 todowrite 或 taskflow | agent 选了 todowrite → `has_todowrite=True` → **plan nudge 不再触发** |
| warn(7) | `has_taskflow_dispatch` → "wait_all"；else → "sessions_spawn" | **不分支 `has_todowrite && !has_taskflow`** → 消息说 "sessions_spawn"，不说"升级到 taskflow" |
| escalate(12) | 同上 | 同上 |

结果：agent 有 todo、继续自己读 50 个文件改 30 个文件，压力门说的是"去 spawn 子代理"，agent 觉得自己有计划在走、不需要委托——两边各说各话。

---

## 1. 现状锚点

| 位置 | 现状 |
|---|---|
| `core.py:33-43` | `_PressureState` dataclass：`read_calls` / `warned` / `escalated` / `plan_nudged` / `has_todowrite` / `has_taskflow` / `has_taskflow_dispatch` |
| `core.py:151-170` | `_plan_message(calls)` — 点名 todowrite / taskflow_flow，只触发一次（`plan_nudged` latch） |
| `core.py:172-200` | `_warn_message(calls, has_taskflow_dispatch)` — 两分支：dispatch → "wait_all"；else → "sessions_spawn" |
| `core.py:202-225` | `_escalated_message(calls, has_taskflow_dispatch)` — 两分支：dispatch → "STOP reading"；else → "Delegate NOW: sessions_spawn" |
| `core.py:265-310` | `abefore_model` — 三级检查：plan_nudge → escalate → warn（按优先级倒序） |
| `config/features/agent_side/delegation_pressure.py:29-34` | `plan_nudge_after: 5` / `warn_after: 7` / `block_after: 12` |
| `core.py:248-262` | `_post_tool` — `todowrite` 成功 → `has_todowrite=True`（**不重置计数**）；`taskflow_*` dispatch → 计数归零 |

---

## 2. 设计

### 2.1 新增 latch + 阈值

`_PressureState` 加一个 latch + 一个条目数字段：

```python
@dataclass
class _PressureState:
    read_calls: int = 0
    warned: bool = False
    escalated: bool = False
    plan_nudged: bool = False
    todo_count_escalated: bool = False   # 新增：todo 条目数升级提醒已触发
    todo_count: int = 0                  # 新增：最近一次 todowrite 后的条目数
    has_todowrite: bool = False
    has_taskflow: bool = False
    has_taskflow_dispatch: bool = False
```

配置加一个阈值（`config/features/agent_side/delegation_pressure.py`）：

```python
DELEGATION_PRESSURE: DelegationPressureConfig = {
    "enabled": True,
    "plan_nudge_after": 5,
    "todo_count_escalate_after": 7,   # 新增：todo 条目数 ≥ 7 → 建议 taskflow
    "warn_after": 7,
    "block_after": 12,
    ...
}
```

`DelegationPressureConfig` TypedDict 加 `"todo_count_escalate_after: int"`。

### 2.2 todo 条目数触发（todowrite 返回时即时判断）

**触发时机**：`_post_tool` 里 `todowrite` 成功时，同步查 todo service 拿条目数，≥ 7 且 `!has_taskflow` → 置 latch。`abefore_model` 检查 latch → 注入升级提醒。

**为什么不靠读取计数**：agent 创建 10 条 todo 的那一刻就知道是大任务——不该等到读完 6 个文件才提醒。todo 条目数是任务复杂度的直接信号，读取次数是间接信号。

`_post_tool` 的 `todowrite` 分支追加（L248-262 附近）：

```python
if name == "todowrite":
    if not state.has_todowrite:
        state.has_todowrite = True
    # 新增：查当前 todo 条目数，≥ 阈值且没用 taskflow → 置升级 latch
    if not state.has_taskflow and not state.todo_count_escalated:
        try:
            from agent.tools.todolist.registry.store_sqlite import get_todos_sync
            todos = get_todos_sync(session_id)
            state.todo_count = len(todos)
            if state.todo_count >= int(DELEGATION_PRESSURE["todo_count_escalate_after"]):
                state.todo_count_escalated = True
        except Exception:  # noqa: BLE001 — best-effort
            logger.debug("DelegationPressureGate: todo count query failed")
    self._save(session_id, state)
```

`get_todos_sync`（`agent/tools/todolist/registry/store_sqlite.py:585`）是同步函数，返回 `list[dict]`，`len()` 即条目数。不 parse 工具结果——直接查 store 更可靠（结果文本格式可能变）。

`abefore_model` 里，plan_nudge 之后、escalate 之前，加一级：

```python
# 1.5. Todo-count escalation: the agent created a todo list with many items
#     (≥ todo_count_escalate_after) but hasn't used taskflow — nudge once to
#     convert the todo into a subagent DAG. Fires at todowrite return time,
#     not at a read-count threshold.
if (
    not gate.has_taskflow
    and gate.todo_count_escalated
):
    gate.todo_count_escalated = False  # 消费 latch，只注入一次
    self._save(session_id, gate)
    msg = self._todo_count_escalate_message(gate.todo_count)
    if msg:
        return {"messages": [self._directive(msg)]}
```

消息文案：

```python
def _todo_count_escalate_message(self, todo_count: int) -> str:
    _, has_taskflow = self._planning_tools()
    if not has_taskflow:
        return ""  # taskflow 未注册，fail-open 不注入
    return (
        f"You created a todo list with {todo_count} items.\n"
        f"A task this large benefits from parallel delegation: "
        '`taskflow_flow(action="plan")` converts your todos into a DAG that '
        "auto-dispatches each step to a subagent — you coordinate via "
        '`wait_all` / `resume`, the subagents do the reading and editing.\n'
        "This is advisory — continue with todowrite if the steps are quick "
        "and sequential."
    )
```

**latch 消费语义**：`todo_count_escalated` 在 `abefore_model` 里被消费（置回 False），保证只注入一次。如果 agent 后续追加 todo 到更高条目数，`_post_tool` 会再次置 True → 再注入一次（合理的：从 7 条涨到 15 条是更复杂的信号）。如果 agent 不动 taskflow 但继续读取，后续的 warn(7)/escalate(12) 第三分支兜底。

### 2.3 warn / escalate 消息加第三分支

改 `_warn_message` / `_escalated_message` 签名，传入 `gate: _PressureState`（或加 `has_todowrite: bool` / `has_taskflow: bool` 参数）。`abefore_model` 调用处已有 `gate` 在手。

```python
def _warn_message(self, calls: int, gate: _PressureState) -> str:
    if gate.has_taskflow_dispatch:
        # 现有：TaskFlow 已 dispatch → "wait_all / dispatch"
        return (
            f"You have made {calls} read calls while your TaskFlow subagents are working.\n"
            "Instead of reading extensively yourself, consider:\n"
            '- `taskflow_step(action="wait_all")` to wait for dispatched steps.\n'
            '- `taskflow_step(action="dispatch")` to dispatch more ready steps.\n'
            "Let your subagents do the reading — you focus on coordination."
        )
    # 新增分支：有 todo 但没用 taskflow → "升级到 taskflow"
    if gate.has_todowrite and not gate.has_taskflow:
        return (
            f"You have made {calls} read calls with a todo list but no task delegation.\n"
            "Your todo list tracks steps but does not parallelize them — you are "
            "executing every step yourself.\n"
            '`taskflow_flow(action="plan")` converts your todos into a subagent DAG: '
            "each step runs in a child agent, you collect results via `wait_all`.\n"
            "Alternatively, `sessions_spawn` for a single delegation."
        )
    # 现有：无 todo 无 taskflow → "sessions_spawn"
    return (
        f"You have made {calls} read/exploration calls this turn.\n"
        "Consider delegating: `sessions_spawn` with functional_role='researcher' "
        "or 'executor'. Tools remain available."
    )
```

`_escalated_message` 同理：

```python
def _escalated_message(self, calls: int, gate: _PressureState) -> str:
    if gate.has_taskflow_dispatch:
        # 现有：不变
        ...
    # 新增分支
    if gate.has_todowrite and not gate.has_taskflow:
        return (
            "[DELEGATION PRESSURE — ESCALATED]\n\n"
            f"You have made {calls} read calls while executing a todo list yourself.\n"
            "STOP doing all the work alone.\n"
            '`taskflow_flow(action="plan")` dispatches each todo step to a subagent — '
            "you collect results, not read every file.\n"
            "If the task is genuinely sequential, at least `sessions_spawn` a "
            "researcher/executor for the remaining steps."
        )
    # 现有：不变
    ...
```

`abefore_model` 调用处改签名：

```python
# 现有：
self._escalated_message(gate.read_calls, gate.has_taskflow_dispatch)
self._warn_message(gate.read_calls, gate.has_taskflow_dispatch)
# 改为：
self._escalated_message(gate.read_calls, gate)
self._warn_message(gate.read_calls, gate)
```

### 2.4 latch 重置

`todo_count_escalated` 与 `plan_nudged` 同生命周期：
- `after_agent`（轮次结束）→ `_PressureState()` 全部重置 ✅（已覆盖）
- `taskflow_dispatch` 成功 → 计数归零 + `warned`/`escalated` 清除 → `todo_count_escalated` 也清除（agent 升级成功了，下一轮如果又只用 todowrite 应该再提醒）

`_post_tool` 的 taskflow dispatch 重置块追加：

```python
if dispatched:
    state.read_calls = 0
    state.warned = False
    state.escalated = False
    state.todo_count_escalated = False    # 新增
    self._save(session_id, state)
```

`sessions_spawn` 成功重置 → `_PressureState()` 全新 → 已覆盖 ✅。

### 2.5 触发时序（改后）

一个典型大型任务（10 步骤）的轮次内：

| 事件 | 状态 | 触发 |
|---|---|---|
| 读 5 次 | 无 todo 无 taskflow | plan nudge："考虑 todowrite 或 taskflow_flow" |
| agent 调 todowrite 建 10 条 | `has_todowrite=True`, `todo_count=10 ≥ 7` | **新增：条目数升级提醒**："10 items — convert to taskflow DAG"（下一次 `abefore_model` 注入） |
| agent 继续读到 7 次 | has_todowrite, !has_taskflow | warn（第三分支）："todo tracks steps but does not parallelize" |
| agent 调 taskflow_flow + dispatch | has_taskflow_dispatch=True | 计数归零、latches 清除 ✅ |
| 后续读 7 次 | has_taskflow_dispatch | warn（第一分支）："wait_all / dispatch" |

如果 agent 创建的 todo < 7 条（简单任务），条目数升级不触发——继续走 plan nudge + warn/escalate 的现有路径。

如果 agent 在条目数提醒后不调 taskflow、继续读到 7/12，warn/escalate 的第三分支兜底，且始终指向 taskflow（不是 sessions_spawn）。

---

## 3. 实施步骤

| # | 内容 | 文件 | 改动量 |
|---|---|---|---|
| 1 | `DelegationPressureConfig` TypedDict + 默认值加 `todo_count_escalate_after: 7` | `config/features/agent_side/delegation_pressure.py` | +2 行 |
| 2 | `_PressureState` 加 `todo_count_escalated: bool = False` + `todo_count: int = 0` | `agent/middlewares/delegation_pressure/core.py:33-43` | +2 行 |
| 3 | `_todo_count_escalate_message(todo_count)` 新方法 | `core.py`（`_plan_message` 之后） | +15 行 |
| 4 | `_warn_message` / `_escalated_message` 签名改 `(calls, gate)` + 加第三分支 | `core.py:172-225` | +20 行 / 改 10 行 |
| 5 | `_post_tool` 的 `todowrite` 分支加 `get_todos_sync` 条目数查询 + latch 置位 | `core.py:248-262` | +10 行 |
| 6 | `abefore_model` 加 `todo_count_escalated` 检查 + 调用处改签名 | `core.py:265-310` | +8 行 / 改 2 行 |
| 7 | `_post_tool` taskflow dispatch 重置块加 `todo_count_escalated = False` | `core.py:248-262` | +1 行 |
| 8 | 测试 | `tests/agent/middlewares/test_delegation_pressure.py`（新建或已有追加） | +90 行 |

**不改**：计数逻辑（`_pre_tool`）、重置逻辑的框架（`after_agent` / `sessions_spawn`）、工具排除规则、`_active()` 判断、middleware 注册位置。

---

## 4. 验收

### 4.1 测试用例

1. agent 读 5 次无 todo 无 taskflow → plan nudge 触发（现有行为不变）
2. agent 调 todowrite 建 **7 条** todo、无 taskflow → `todo_count_escalated=True` → 下一次 `abefore_model` 注入"7 items — convert to taskflow DAG"，文案含 `taskflow_flow(action="plan")`
3. agent 调 todowrite 建 **6 条** todo（< 阈值 7）→ `todo_count_escalated` 不置位 → 不注入条目数提醒
4. agent 调 todowrite 建 7 条后又追加到 10 条 → 第二次 `_post_tool` 再置 `todo_count_escalated=True` → 第二次注入（条目数从 7 涨到 10 是更复杂的信号）
5. 条目数提醒后 agent 继续读到 7 次 → warn 触发（第三分支），文案含 "todo list tracks steps but does not parallelize"，**不含** "sessions_spawn"
6. 同上读到 12 次 → escalate（第三分支），文案含 "STOP doing all the work alone" + `taskflow_flow`
7. 条目数提醒后 agent 调 `taskflow_flow(action="plan")` + dispatch 成功 → 计数归零 + `todo_count_escalated`/`warned`/`escalated` 全清除
8. agent 调 todowrite 后直接调 `taskflow_flow`（未 dispatch）→ `has_taskflow=True` → `_post_tool` 的 todo 条目数查询条件 `!has_taskflow` 不满足 → 不置 latch
9. 轮次结束 `after_agent` → `_PressureState()` 全新，`todo_count_escalated=False`、`todo_count=0`
10. taskflow 未注册（mock `build_main_tools` 返回不含 taskflow 的列表）→ `_todo_count_escalate_message` 返回空字符串 → `abefore_model` 不注入
11. `get_todos_sync` 抛异常（mock）→ `_post_tool` 异常捕获、debug 日志、不置 latch、不阻断工具调用

### 4.2 手测

- 发起一个 10+ 步骤的代码任务 → agent 在 5 次读取后调 todowrite 建 10 条 → **下一次 model call 看到"10 items — convert to taskflow DAG"** → agent 调 taskflow_flow → 计数归零 → 后续 warn 说 "wait_all"（第一分支）
- agent 建了 5 条 todo（< 7）→ 不触发条目数提醒 → 继续读到 7 次 → warn 第三分支兜底
- agent 忽略条目数提醒继续读到 12 次 → escalate 第三分支："STOP doing all the work alone" + taskflow_flow

---

## 5. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 消息太多（plan nudge + 条目数升级 + warn + escalate 四条） | 四个 latch 各自一次性（`plan_nudged` / `todo_count_escalated` / `warned` / `escalated`），且触发时机不同（5 次读取 / todowrite 返回 / 7 次读取 / 12 次读取），不会同时出现 |
| agent 还是选 sessions_spawn 不选 taskflow | sessions_spawn 也能委托，不是错误路径；条目数提醒 + warn/escalate 第三分支始终把 taskflow 放在第一个建议、sessions_spawn 作为 "Alternatively"，优先级明确 |
| taskflow 未注册时 `_todo_count_escalate_message` 返回空 | `abefore_model` 加 `if not msg: return None` 守卫 |
| `get_todos_sync` 在 `_post_tool` 里同步调 store 拖慢工具返回 | `get_todos_sync` 是单表 SELECT by session_id，< 0.1ms；只在 `todowrite` 成功时调，不在每次工具调用时调 |
| todo 条目数含已完成的（agent 边做边标记完成，条目数不降） | `get_todos_sync` 返回全部 todo 行（含 completed）；如果只要 active 条目数，改查 `_work_todos(todos)` 的 len（`service.py:257`）—— MVP 用全量，因为"7 条里有 3 条完成"仍然是复杂任务的信号 |
| 阈值 7 对某些场景太高/太低 | `todo_count_escalate_after` 是配置项，UI 可调（和其他 `DELEGATION_PRESSURE` 字段同路径） |

### Kill criteria

- 若实测 agent 在条目数升级提醒后仍不调 taskflow（提醒被忽略率 > 70%），降级方案：在 `todowrite` 工具结果里追加一行 hint（"Tip: for multi-step tasks, `taskflow_flow(action='plan')` can delegate these steps to subagents."）——工具结果比 system-reminder 更难忽略
- 若条目数提醒与 warn(7) 几乎同时出现（todowrite 后立即读 2 次到 7），合并：删 `todo_count_escalate_after`，直接在 warn(7) 的第三分支里带上条目数信息
