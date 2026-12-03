# 计划：合并 Todolist + TaskFlow 工具表面

- 日期：2026-12-03
- 状态：**待评审**

---

## 1. 目标

5 工具 → 2 工具，关键用法约束保留在 description 里，不依赖 agent 主动读 SKILL.md。

## 2. 工具设计

### todo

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

### taskflow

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
        "- board: view all flows and step statuses\n"
        "- flows: list flow ids\n"
        "Typical flow: plan → dispatch → wait_all → resume (per step) → finish."
    )
```

### 为什么关键约束写在 description 里

- agent 不会主动调 `skill_view` 读用法——除非 description 引导
- DynamicReminderMiddleware 注入的是 live state（看板状态），不是使用指南
- action 名自解释，但依赖关系不直观（`finish` 前必须 `wait_all`、`resume` 在 `dispatch` 之后）
- description 常驻每个 model call，~5 行，比当前 5 个工具描述总和短

## 3. 改动

| 文件 | 改动 |
|---|---|
| `agent/tools/todolist/` | todowrite + todoread 合并为 `todo`，按 action 分发到原逻辑 |
| `agent/tools/taskflow/` | taskflow_flow + taskflow_step + taskflow_status 合并为 `taskflow`，按 action 分发到原 service 方法 |
| `evals/external_bench.py` + `local_driver.py` | gate key 名：`todowrite`→`todo`、`taskflow_flow`→`taskflow` |
| `agent/safe_tool_node.py` | `SEQUENTIAL_TOOLS`：`todowrite`/`taskflow_flow`/`taskflow_step` → `todo`/`taskflow` |
| `agent/tools/__init__.py` | `build_main_tools()` 注册 `todo` + `taskflow` 两个工具 |
| `pub/func/message/tool_output_prune.py` | `_TOOL_SUMMARY_TEMPLATES` 补 `todo`/`taskflow` 条目 |

## 4. HITL

`taskflow` 注册到 `_interrupt_on`。`args_hash` 按参数去重——用户审批一次 `finish` 后相同参数不再问。无需改 HITL 代码。

## 5. 不做

- 不合成 1 个 `orchestrate` 工具（中间件改动面大）
- 不转 skill scripts（不走中间件）
- 不把基础用法移到 SKILL.md（agent 不会主动读）
- 不在 description 里写"查看 SKILL.md"（eval 模式下 skill 索引被移除，引用无效）

## 6. 实现顺序

1. 合并 todowrite + todoread → `todo`
2. 合并三个 taskflow 工具 → `taskflow`
3. gate / SafeToolNode key 名适配
4. prune_tool_outputs 补模板
5. 删除旧工具注册 + 测试适配

## 7. 验收

- `todo(action="add")` / `todo(action="read")` 正常工作
- `taskflow(action="plan")` / `taskflow(action="finish")` / `taskflow(action="dispatch")` 正常工作
- gate 用 `tool_names.get("todo")` + `tool_names.get("taskflow")` 检测合规
- SafeToolNode 标记 `todo`/`taskflow` 为 sequential
- prune_tool_outputs 有 `todo`/`taskflow` 专属摘要模板
- description 包含关键约束（wait_all before finish、resume after dispatch）
