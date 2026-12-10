# 计划：subagent todolist 提示词引导 + 压缩 schema 清理冗余

- 建档日期：2026-12-09
- 状态：**待执行**
- 前置：`计划_subagent开放todolist_预算加30_20261209.md`（todolist 工具注入 + 预算 +30）
- 目标 1：subagent system prompt 引导复杂任务用 todolist
- 目标 2：引入 todolist 配套设施后，压缩器 schema 删除冗余字段

---

## 1. subagent system prompt 引导 todolist

### 1.1 在 build_subagent_system_prompt_from_context 中追加 todolist 引导

```python
# agent/tools/subagent/spawn/system_prompt.py

def _render_todolist_guidance() -> str:
    """Guide the subagent to use todolist for complex multi-step tasks."""
    return (
        "## Task Tracking\n"
        "If this task has multiple steps (2+), use the `todo` tool to create a checklist "
        "before starting work. Mark each item as `done` when completed. "
        "This checklist survives context compression — if your context is summarized, "
        "read your todo list to recover what remains.\n"
        "For simple single-step tasks (read one file, answer a question), skip the todo list.\n"
    )
```

### 1.2 注入位置

在 `build_subagent_system_prompt_from_context` 的 section 组装中，所有角色都追加：

```python
def build_subagent_system_prompt_from_context(ctx: SubagentPromptContext) -> str:
    sections = [
        _render_role_section(ctx),
        _render_task_section(ctx),
        _render_environment_section(ctx.environment),
        # ... 其他现有 sections ...
        _render_todolist_guidance(),   # 新增：所有角色都获得引导
        _render_handoff_requirement(),  # handoff 要求（已有）
    ]
    return "\n\n".join(s for s in sections if s)
```

### 1.3 引导文本（英文）

```
## Task Tracking

If this task has multiple steps (2+), use the `todo` tool to create a checklist
before starting work. Mark each item as `done` when completed.
This checklist survives context compression — if your context is summarized,
read your todo list to recover what remains.

For simple single-step tasks (read one file, answer a question), skip the todo list.
```

### 1.4 不强制

引导文本说"If this task has multiple steps"——subagent 自己判断。简单任务（read one file）不创建 todolist；复杂任务（fix bug + add test + run test）创建。不强制所有任务都用 todolist。

---

## 2. 压缩 schema 清理冗余

### 2.1 问题

引入 todolist 后，subagent 的任务进度和状态可以通过 todolist（SQLite 独立存储）恢复。压缩器的 digest/summary 中原本保留的一些冗余字段可以清理——它们的信息已经被 todolist 覆盖。

### 2.2 当前压缩保留的字段

压缩后保留的消息 digest + tail 中包含：

| 字段 | 来源 | todolist 覆盖？ | 可清理？ |
|---|---|---|---|
| tool_call + tool_result 摘要 | digest 行 | ✅ todolist done 项记录了做了什么 | ⚠️ digest 仍保留工具调用序列，不能全删 |
| system-reminder todo block | `<system-reminder>` 注入 | ✅ todolist 本身就是数据源 | ✅ 可清理——压缩后从 todolist 读 |
| Intent Anchor（goal/must/must-NOT） | plan_mode 注入 | ❌ todolist 不含 intent anchor | ❌ 保留 |
| workspace notice（project_dir/git HEAD） | workspace_notice 注入 | ❌ todolist 不含 | ❌ 保留 |
| task_intent steering | task_intent 中间件注入 | ❌ todolist 不含 | ❌ 保留 |
| handoff JSON block | 子 agent 回答末尾 | ✅ todolist done 项可以替代 | ⚠️ 部分可清理 |
| execution_advisor directive | advisor 中间件注入 | ❌ todolist 不含 | ❌ 保留 |
| dynamic reminders（boulder/todo live view） | reminder_catalog 注入 | ✅ todolist 是数据源 | ✅ 可清理 |

### 2.3 可清理的冗余

**清理 1：压缩后不重新注入 todo system-reminder block**

当前压缩后，`todo_continuation` 中间件会重新注入 `<system-reminder>` todo block。引入 todolist 工具后，subagent 可以直接用 `todo` 工具读自己的 todolist——不需要 system-reminder 注入。

```python
# agent/middlewares/todo_continuation/core.py

# 压缩后注入 todo reminder
if was_compacted:
    # 如果 subagent 有 todolist 工具 → 不注入 system-reminder
    # subagent 自己会读 todolist
    if _has_todolist_tool(state):
        # 不注入——todolist 在 SQLite 里，压缩不影响
        pass
    else:
        # 主 agent 或无 todolist 工具的 agent → 保持现有注入
        _inject_todo_reminder(state)
```

**清理 2：digest 中 tool_result 摘要保留但可简化**

digest 行保留工具调用序列（tool_name + 结果摘要），但不需要保留完整结果——todolist 的 done 项已经记录了"做了什么"。

当前 digest 保留每个工具调用的摘要（~200 字符）。引入 todolist 后可以进一步截断到 ~50 字符（只保留 tool_name + 一行结果），因为详细进度在 todolist 里。

```python
# agent/middlewares/summarization/digest.py

# 当前：每个工具调用保留 ~200 字符摘要
digest_line = f"[{tool_name}] {result[:200]}"

# 改后（subagent 有 todolist 时）：保留 tool_name + 一行
digest_line = f"[{tool_name}] {result[:80]}"
```

**清理 3：handoff JSON 在压缩后可简化保留**

handoff JSON（5 字段）在消息历史中。压缩后如果 subagent 有 todolist，`success_steps` 可以从 todolist done 项恢复——不需要在 digest 中保留完整 handoff JSON。

但 `failed_branches`、`locked_decisions`、`discovered_hard_constraints`、`task_understanding` 不在 todolist 中——这些仍需在 digest/handoff 中保留。

所以 handoff JSON 不全删，但 `success_steps` 在压缩后可以从 todolist 读——digest 中可以省略 `success_steps` 的完整内容。

### 2.4 不清理的

| 字段 | 理由 |
|---|---|
| Intent Anchor（goal/must/must-NOT） | todolist 不含——必须保留 |
| workspace notice | todolist 不含——必须保留 |
| task_intent steering | todolist 不含——必须保留 |
| execution_advisor directive | todolist 不含——必须保留 |
| handoff 的 failed_branches / locked_decisions / discovered_hard_constraints / task_understanding | todolist 不含——必须保留 |
| tool_call 序列（tool_name + 简短摘要） | 工具调用顺序是调试信息——保留但可缩短 |

---

## 3. 文件改动

### subagent system prompt

| 文件 | 改动 |
|---|---|
| `agent/tools/subagent/spawn/system_prompt.py` | 新增 `_render_todolist_guidance()`；所有角色的 prompt 追加此 section |

### 压缩 schema 清理

| 文件 | 改动 |
|---|---|
| `agent/middlewares/todo_continuation/core.py` | 压缩后注入 todo reminder 前检查 subagent 是否有 todolist 工具——有则跳过注入 |
| `agent/middlewares/summarization/digest.py` | subagent 有 todolist 时，tool_result 摘要从 ~200 字符缩短到 ~80 字符 |

### 不改

| 文件 | 理由 |
|---|---|
| Intent Anchor / workspace notice / task_intent / execution_advisor | todolist 不覆盖这些——保留 |
| handoff JSON | `failed_branches` 等字段不在 todolist 中——保留 |
| 主 agent 的 todo_continuation | 主 agent 保持现有行为——只在 subagent 有 todolist 时清理 |

---

## 4. 验证

```bash
# 1. subagent prompt 引导
# a. spawn executor subagent → system prompt 包含 "## Task Tracking" section
# b. spawn researcher subagent → 同上
# c. subagent 对复杂任务创建 todolist → 压缩后读 todolist 恢复

# 2. 压缩 schema 清理
# a. subagent 压缩后 → 不注入 todo system-reminder（因为有 todolist 工具）
# b. 主 agent 压缩后 → 仍注入 todo system-reminder（现有行为不变）
# c. subagent digest 行 → tool_result 摘要缩短到 ~80 字符
# d. Intent Anchor / workspace notice / handoff 在压缩后仍保留

# 3. 抗压缩验证
# a. subagent 创建 todolist（5 项）
# b. 触发压缩
# c. 压缩后 subagent 用 todo 工具读 todolist → 5 项仍在
# d. subagent 根据 todolist 继续未完成的工作
```

---

## 5. 风险

| 风险 | 缓解 |
|---|---|
| subagent 不创建 todolist（忽略引导） | 引导是建议不是强制——简单任务不需要；复杂任务 LLM 通常会遵循 |
| 压缩后不注入 todo reminder 但 subagent 不主动读 todolist | system prompt 引导说"read your todo list to recover what remains"——压缩后 subagent 会读 |
| digest 缩短导致调试信息不足 | 只缩短 subagent 的（有 todolist 兜底）；主 agent 的 digest 不变 |
| 主 agent 和 subagent 的清理逻辑不同 | 通过 `_has_todolist_tool(state)` 区分——主 agent 无 todolist 工具时走现有逻辑 |
