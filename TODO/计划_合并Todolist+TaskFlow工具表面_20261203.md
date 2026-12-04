# 计划：合并 Todolist + TaskFlow 工具表面

- 日期：2026-12-03
- 状态：**待评审**
- 修订：2026-12-04，保留 taskflow_inspect 独立（parallel_safety 约束）

---

## 1. 目标

5 工具 → 3 工具，保留只读工具的并行能力。

```
当前：
  todowrite          （写，不并行）
  todoread           （只读，可并行）
  taskflow_flow      （写，不并行）
  taskflow_step      （写，不并行）
  taskflow_inspect   （只读，可并行）

目标：
  todo(action="add"|"update"|"clear"|"read")       （混合：read 可并行，其余不并行）
  taskflow(action="plan"|"dispatch"|"resume"|...)   （写，不并行）
  taskflow_inspect(action="summary"|"progress"|"list")  （只读，可并行）
```

## 2. 为什么不合成 2 个

之前计划是 5→2（todo + taskflow 全合），但 `parallel_safety.py` 按工具名判断并行安全性：

```python
READ_ONLY_TOOLS = frozenset({
    "todoread",          # 只读 → 可并行
    "taskflow_inspect",  # 只读 → 可并行
})
```

如果把 taskflow_inspect 合进 taskflow，`taskflow(action="summary")` 这种只读操作会被标记为不可并行——因为 `taskflow` 整体是写工具。

同理，如果把 todoread 合进 todo，`todo(action="read")` 也会被迫串行。

### 两个选择

| 方案 | 工具数 | 只读并行？ | 中间件改动 |
|---|---|:---:|---|
| A. 全合（5→2） | todo + taskflow | ❌ read/summary 被迫串行 | 要让 parallel_safety 按 action 判断 |
| **B. 只合写操作（5→3）** | todo + taskflow + taskflow_inspect | ✅ inspect 保持并行 | 零改动 |

**选方案 B**。保留只读工具独立，只合并写操作。

## 3. 工具设计

### todo（合并 todowrite + todoread）

```python
class TodoTool(BaseTool):
    name: str = "todo"
    description: str = (
        "Manage the session todo list.\n"
        "Actions:\n"
        "- add: create todo items (args: items=[{text, status}])\n"
        "- update: mark items done/in_progress/pending (args: items=[{text, status}])\n"
        "- clear: remove all items\n"
        "- read: list current items\n"
        "Use at the start of multi-step work to plan, and keep items updated as you go."
    )
```

**parallel_safety 问题**：`todo` 整体会被标记为不并行（因为有 add/update/clear 写操作）。`todo(action="read")` 被迫串行。但 todoread 并行的场景很少（agent 通常独自读 todo），可接受。

### taskflow（合并 taskflow_flow + taskflow_step）

```python
class TaskFlowTool(BaseTool):
    name: str = "taskflow"
    description: str = (
        "Manage TaskFlow DAGs for parallel/delegated multi-step work.\n"
        "Actions:\n"
        "- plan: create a flow with steps and dependencies (args: flow_id, description, steps)\n"
        "- dispatch: send ready steps to subagents (args: flow_id)\n"
        "- wait_all: block until all running steps finish — call before finish (args: flow_id, timeout?)\n"
        "- resume: verify or retry a finished step (args: flow_id, step_id, feedback?)\n"
        "- finish: close flow with regression gate — requires all steps terminal (args: flow_id)\n"
        "- update_steps: rewrite the step list (args: flow_id, steps)\n"
        "- run_task: create a single step (args: flow_id, task, depends_on?)\n"
        "- fail/cancel/replan/set_waiting/budget: flow lifecycle control\n"
        "Typical flow: plan → dispatch → wait_all → resume (per step) → finish."
    )
```

全部是写操作，标记为不并行，与当前 taskflow_flow + taskflow_step 一致。

### taskflow_inspect（保持独立）

```python
# 不变，保持原样
class TaskFlowInspectTool(BaseTool):
    name: str = "taskflow_inspect"
    description: str = "Read-only TaskFlow reporting. Actions: summary, progress, list."
```

留在 `READ_ONLY_TOOLS` 里，保持可并行。

## 4. 改动

| 文件 | 改动 |
|---|---|
| `agent/tools/todolist/tools/__init__.py` | todowrite + todoread 合并为 `todo`，按 action 分发 |
| `agent/tools/taskflow/tools/taskflow_merged.py` | taskflow_flow + taskflow_step 合并为 `taskflow`，taskflow_inspect 保持独立 |
| `skills/builtin/core/orchestration/SKILL.md` | ~~新建~~ 不再需要 |
| `evals/external_bench.py` + `local_driver.py` | gate key 名：`todowrite`→`todo`、`taskflow_flow`→`taskflow` |
| `agent/tools/parallel_safety.py` | `READ_ONLY_TOOLS`：删除 `todoread`（已合入 todo），保留 `taskflow_inspect` |
| `agent/safe_tool_node.py` | `SEQUENTIAL_TOOLS`：`todowrite`/`taskflow_flow`/`taskflow_step` → `todo`/`taskflow` |
| `agent/tools/__init__.py` | `build_main_tools()` 注册 `todo` + `taskflow` + `taskflow_inspect` 三个工具 |
| `pub/func/message/tool_output_prune.py` | `_TOOL_SUMMARY_TEMPLATES` 补 `todo`/`taskflow` 条目 |
| `config/features/agent_side/summarization.py` | microcompact 白名单更新工具名 |

## 5. HITL

`taskflow` 注册到 `_interrupt_on`。`args_hash` 按参数去重。`taskflow_inspect` 不需要 HITL（只读）。

## 6. 不做

- 不合成 1 个 `orchestrate`（中间件改动面大）
- 不把 taskflow_inspect 合进 taskflow（会破坏只读并行能力）
- 不转 skill scripts（不走中间件）

## 7. 实现顺序

1. 合并 todowrite + todoread → `todo`
2. 合并 taskflow_flow + taskflow_step → `taskflow`
3. taskflow_inspect 保持不变
4. gate / SafeToolNode / parallel_safety key 名适配
5. prune_tool_outputs / microcompact 补模板
6. 删除旧工具注册 + 测试适配

## 8. 验收

- `todo(action="add")` / `todo(action="read")` 正常工作
- `taskflow(action="plan")` / `taskflow(action="finish")` / `taskflow(action="dispatch")` 正常工作
- `taskflow_inspect(action="summary")` 保持独立且可并行
- gate 用 `tool_names.get("todo")` + `tool_names.get("taskflow")` 检测合规
- SafeToolNode 标记 `todo`/`taskflow` 为 sequential，`taskflow_inspect` 为 parallel-safe
- parallel_safety 的 `READ_ONLY_TOOLS` 保留 `taskflow_inspect`
- prune_tool_outputs 有 `todo`/`taskflow` 专属摘要模板
- description 包含关键约束
