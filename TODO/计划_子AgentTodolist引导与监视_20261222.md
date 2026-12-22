# 子 Agent Todolist 使用引导与监视指标计划

> **日期**: 2026-12-22
> **现状**: 子 Agent 系统提示词已有 todolist 引导（`system_prompt.py:82-97`），但引导较弱（"If this task has multiple steps (2+)"）。eval 的 `runtime_trace` 已按 agent 追踪 `tool_frequency`（含 `todo` 工具调用次数），但没有专门的子 Agent todolist 使用汇总指标——需要从 per-agent tool_frequency 里提取并聚合。
> **目标**: (1) 加强子 Agent 提示词引导，多步骤任务尽量用 todolist。(2) DeepSWE 补出固定监视指标，观察子 Agent todolist 使用情况。

## 改动

### 1. 加强系统提示词引导 — `agent/tools/subagent/spawn/system_prompt.py`

现有引导（`_render_todolist_guidance`, line 82-97）：

```
## Task Tracking
If this task has multiple steps (2+), use the `todo` tool to create a checklist
before starting work. Mark each item as `done` when completed.
This checklist survives context compression — if your context is summarized,
read your todo list to recover what remains.
For simple single-step tasks (read one file, answer a question), skip the todo list.
```

改为更强的引导：

```python
def _render_todolist_guidance(has_todo_tool: bool) -> str:
    if not has_todo_tool:
        return ""
    return (
        "## Task Tracking\n"
        "For any task with multiple steps (2+), ALWAYS use the `todo` tool to create "
        "a checklist BEFORE starting work. This is not optional for multi-step tasks.\n\n"
        "- Create todos for each logical step (explore, implement, verify, etc.)\n"
        "- Mark each item as `done` immediately when completed\n"
        "- If your context is compressed, read your todo list to recover what remains\n"
        "- The checklist survives compression — it is your reliable progress tracker\n\n"
        "For simple single-step tasks (read one file, answer a question), skip the todo list.\n"
        "In EXPLORE mode, use todos to track which files/symbols you have examined "
        "and which remain to explore."
    )
```

> **变化**: "If this task has" → "ALWAYS use"（从建议变要求）；新增 EXPLORE 模式专属引导（用 todo 追踪已探索/待探索）；强调"not optional for multi-step tasks"。

### 2. DeepSWE 子 Agent Todolist 监视指标 — `evals/shared/runtime_trace.py`

现有 `cost_summary()` 聚合 run-wide 数据。新增 `subagent_todo_usage` 字段，从 per-agent `tool_frequency` 提取：

```python
# 在 cost_summary() 的子 Agent 循环里（line 265 附近）新增:

subagent_todo_calls = 0
subagent_todo_agents = 0
subagent_total_agents = 0

for child in children:
    subagent_total_agents += 1
    freq = child.get("tool_frequency") or {}
    todo_calls = sum(count for name, count in freq.items() if name == "todo")
    if todo_calls > 0:
        subagent_todo_agents += 1
        subagent_todo_calls += todo_calls

# 在 return dict 里新增:
"subagent_todo_usage": {
    "total_subagents": subagent_total_agents,
    "subagents_using_todo": subagent_todo_agents,
    "todo_adoption_rate": (
        round(subagent_todo_agents / subagent_total_agents, 4)
        if subagent_total_agents else 0
    ),
    "total_todo_calls": subagent_todo_calls,
    "avg_todo_calls_per_agent": (
        round(subagent_todo_calls / subagent_total_agents, 2)
        if subagent_total_agents else 0
    ),
},
```

> **数据来源**: 每个子 Agent 的 `tool_frequency` dict 里 `todo` key 的调用次数。`todo` 是 todolist 工具名（`_MAIN_TOOLS_BUILDERS` 里的 `build_todolist_tools`）。主 Agent 的 todo 调用不计入——只看子 Agent。

### 3. 报告输出 — `evals/deepswe/suite.py`

`cost_summary` 返回的 `subagent_todo_usage` 自动出现在报告的 `cost_summary` 字段里（`suite.py:924`）。

per-task 控制台行可选新增 todo 摘要：

```python
# suite.py per-task console line (~line 849 附近), 如果有 runtime_trace:
todo_info = ""
trace = result.get("runtime_trace") or {}
children = trace.get("subagents") or []
if children:
    todo_agents = sum(1 for c in children if "todo" in (c.get("tool_frequency") or {}))
    todo_info = f" todo={todo_agents}/{len(children)}"
```

输出示例：`todo=3/4` 表示 4 个子 Agent 中 3 个用了 todolist。

### 4. 指标结构

```json
"subagent_todo_usage": {
    "total_subagents": 4,
    "subagents_using_todo": 3,
    "todo_adoption_rate": 0.75,
    "total_todo_calls": 18,
    "avg_todo_calls_per_agent": 4.5
}
```

| 指标 | 含义 | 期望趋势 |
|---|---|---|
| `todo_adoption_rate` | 多少比例的子 Agent 用了 todolist | 引导加强后应上升 |
| `total_todo_calls` | 子 Agent 的 todo 工具总调用数 | 与 adoption_rate 一起看 |
| `avg_todo_calls_per_agent` | 平均每个子 Agent 调几次 todo | 过低=没用，过高=可能过度管理 |

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/tools/subagent/spawn/system_prompt.py` | `_render_todolist_guidance` 加强引导 | ~5行改 |
| `evals/shared/runtime_trace.py` | `cost_summary()` 加 `subagent_todo_usage` 聚合 | ~15行增 |
| `evals/deepswe/suite.py` | per-task 控制台行加 todo 摘要（可选） | ~5行增 |

**总计**: ~25行

## 验证

```bash
# 系统提示词
uv run pytest tests/agent/tools/subagent/test_system_prompt.py -q -k "todo"

# 指标聚合
uv run pytest tests/evals/ -q -k "todo_usage or cost_summary"

# 实际 eval run
uv run python -m evals.deepswe.suite --instances 1 --report-dir temp/eval-todo-test
# 检查报告 cost_summary.subagent_todo_usage 字段
```

## 风险

- **todo 工具名确认**: `tool_frequency` 里的 key 是工具名。需确认 todolist 工具注册名是 `todo` 还是 `todolist` 或 `todowrite`。从 `build_todolist_tools` 的实现看，工具名可能是 `todo`（action 合并模式）或 `todowrite`。需在实现时验证实际工具名。
- **子 Agent 可能不用 todolist**: 即使提示词说"ALWAYS"，模型可能仍然跳过。todo_adoption_rate 就是用来衡量这个——如果持续低，说明提示词引导不够，需要更强的 nudge（比如中间件级别检测到多步任务未创建 todo 时提示）。
- **taskflow 工具在子 Agent 的可用性**: 子 Agent 继承了 `build_main_tools()`，其中包含 `build_taskflow_tools`。子 Agent 理论上能调 taskflow。但 taskflow 需要 main session_id 来创建 flow，子 Agent 用自己的 session_id 会在子 session 下创建 flow——语义不对。建议后续在 `DEFAULT_SUBAGENT_BLOCKED_TOOLS` 里加 `taskflow` 和 `taskflow_inspect`，但这是独立改动，不在本计划范围。
