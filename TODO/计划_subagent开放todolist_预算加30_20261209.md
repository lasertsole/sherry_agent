# 计划：subagent 开放 todolist 工具 + 全角色预算 +30

- 建档日期：2026-12-09
- 状态：**待执行**
- 目标 1：所有角色 subagent 可使用 todolist 工具（todowrite），作为抗压缩偏移的结构化暂存
- 目标 2：所有角色 subagent 的 iteration_budget +30（worker 60→90，executor 90→120）
- 目标 3：subagent 只能用 todolist 的基础功能（create/patch/list），不能用 VERIFY todo 自动插入和 taskflow
- 非目标：不给 subagent 开放 taskflow 工具；不给 subagent 开放 VERIFY todo 机制

---

## 0. 现状

### todolist 工具

| 维度 | 现状 |
|---|---|
| 注册位置 | `_MAIN_TOOLS_BUILDERS`（主 agent 工具集） |
| scope | 未显式声明（默认主 agent 可用） |
| subagent 可用？ | ❌ 不在子 agent 工具集中 |
| 存储 | per-session SQLite（`todos.db`），独立于消息历史 |
| 压缩影响 | ❌ 不受影响——SQLite 独立存储 |

### iteration_budget

| 角色 | 当前值 | 改后 |
|---|---|---|
| worker（researcher/reviewer/general） | 60 | **90** |
| executor | 90 | **120** |
| main_agent | 180 | 不变 |

### VERIFY todo 和 taskflow

| 功能 | 机制 | subagent 应该用？ |
|---|---|---|
| VERIFY todo | `service.py::_normalize_verify` 自动插入 + `_VERIFY_BASE_BY_LANG` 文本 | ❌ 不应该——subagent 不做验收编排 |
| taskflow | `taskflow_merged.py` 工具（create/plan/dispatch/finish 等） | ❌ 不应该——subagent 不编排 DAG |

---

## 1. todolist 工具开放给 subagent

### 1.1 工具注入

在 `child_agent_factory._assemble_child_tools` 中，给所有角色的子 agent 工具集追加 todolist 工具：

```python
# agent/tools/subagent/spawn/child_agent_factory.py

def _assemble_child_tools(...):
    # ... 现有工具组装逻辑 ...

    # 所有角色都获得 todolist 工具
    from agent.tools.todolist import build_todolist_tools
    tools.extend(build_todolist_tools())

    return tools
```

### 1.2 subagent 的 todolist 是独立的

subagent 有自己的 `child_session_key`——todolist 本来就是 per-session 的。subagent 的 todolist 自动独立于主 agent 的 todolist，无需额外隔离逻辑。

```
主 agent (session_id="sess_abc")
  todolist: [step-1, step-2, step-3]  ← 主 agent 的

  → spawn subagent (child_session_key="sess_child_123")
    todolist: [read parser.py, fix bug, run test]  ← subagent 自己的，独立
```

### 1.3 subagent todolist 的 scope 限制

subagent 只能用 todolist 的基础功能，不能用 VERIFY todo 和 taskflow：

| 功能 | subagent 可用？ | 限制方式 |
|---|---|---|
| todowrite（create/patch/list） | ✅ | 工具注入——给子 agent 工具集追加 `build_todolist_tools()` |
| VERIFY todo 自动插入 | ❌ | service 层限制——`_normalize_verify` 只对主 agent session 执行 |
| taskflow 工具 | ❌ | 工具不注入——`build_taskflow_tools` 不在子 agent 工具集中 |

VERIFY todo 的限制在 service 层实现：

```python
# agent/tools/todolist/service.py

def _normalize_verify(todos, session_id):
    # 只对主 agent session 自动插入 VERIFY todo
    # subagent session 不插入
    if _is_subagent_session(session_id):
        return todos  # subagent 不自动插入 VERIFY
    # ... 现有 VERIFY 插入逻辑 ...
```

`_is_subagent_session` 可以通过 session_id 前缀或 run registry 判断：

```python
def _is_subagent_session(session_id: str) -> bool:
    """True if this session is a subagent child session."""
    from agent.tools.subagent.registry.queries import get_run_by_child_session_key
    return get_run_by_child_session_key(session_id) is not None
```

### 1.4 todolist 工具的 scope 标记

给 todolist 工具的 metadata 显式标记 scope，使其对子 agent 透明：

```python
# agent/tools/todolist/tools/todowrite.py

class TodoWriteTool(SandboxGuardMixin, BaseTool):
    name = "todo"
    # ...
    metadata = {
        "scope": "both",           # 主 agent 和子 agent 都可用
        "concurrent_safe": False,  # 写操作，不可并行
        "destructive": False,
        "side_effect_scope": "session",  # 只影响当前 session 的 todolist
        # ...
    }
```

### 1.5 subagent 清理时销毁 todolist

**关键**：subagent lifecycle 清理**故意不调 `clear_session`**（会清掉整个 session bucket，clobber 其他中间件 state）。所以 `delete_todos_by_session` 不会被自动调用——需要显式清理。

在 `lifecycle.py` 的 subagent run 终态化时，和 `release_child_session_state(run)` 同级调用：

```python
# agent/tools/subagent/spawn/lifecycle.py

async def _finalize_run(run: SubagentRunRecord, ...):
    # ... 现有清理逻辑 ...

    # Release repetition guard state (现有)
    release_child_session_state(run)

    # 清理 subagent 的 todolist（新增）
    try:
        from agent.tools.todolist.registry import store_sqlite as todo_store
        cleared = await todo_store.delete_todos_by_session(run.child_session_key)
        if cleared:
            logger.debug("Cleared {} todo row(s) for subagent {}", cleared, run.run_id)
    except Exception:
        logger.warning("Failed to clear todolist for subagent {}", run.run_id, exc_info=True)

    # 清理 subagent 的 plan knowledge（新增）
    try:
        from agent.tools.todolist.knowledge import clear_session_plan_knowledge
        clear_session_plan_knowledge(run.child_session_key)
    except Exception:
        logger.warning("Failed to clear plan knowledge for subagent {}", run.run_id, exc_info=True)

    remove_task(run.run_id)
```

**fail-open**：todolist 清理失败不阻塞 run 终态化（和现有的 `release_child_session_state` 同样 try/except）。

**兜底**：`orphan_session_sweep` 清理孤儿 subagent session 时也需要调 `delete_todos_by_session`：

```python
# server/service/orphan_session_sweep.py 或 session/cleanup.py

async def purge_orphan_subagent(child_session_key: str):
    # ... 现有清理 ...

    # 清理 todolist
    from agent.tools.todolist.registry import store_sqlite as todo_store
    await todo_store.delete_todos_by_session(child_session_key)

    # 清理 plan knowledge
    from agent.tools.todolist.knowledge import clear_session_plan_knowledge
    clear_session_plan_knowledge(child_session_key)
```

**为什么不能用 `clear_session`**：`clear_session`（`server/service/stream/messages.py:1046`）会清掉整个 session bucket——包括 heartbeat、summarization、tool guardrails、iteration budget 等中间件的 state。subagent 的清理是**精准清理**——只删自己的 todolist + plan knowledge + repetition guard state，不碰其他中间件 state。

---

## 2. iteration_budget +30

### 2.1 配置修改

```python
# config/features/agent_side/iteration_budget.py

ITERATION_BUDGET: IterationBudgetConfig = {
    "default_max_iterations": 50,
    "main_agent_max_iterations": 180,
    "worker_max_iterations": 90,       # 改前 60 → +30
    "executor_max_iterations": 120,    # 改前 90 → +30
}
```

### 2.2 为什么 +30

| 角色 | 改前 | 改后 | 理由 |
|---|---|---|---|
| worker | 60 | 90 | +30 轮给 todolist 操作（create ~3 轮 + patch ~10 轮 + read ~5 轮）+ 压缩后恢复上下文 |
| executor | 90 | 120 | 同上——executor 任务更复杂，+30 给 todolist + 压缩恢复 |
| main_agent | 180 | 不变 | 主 agent 预算已足够 |

### 2.3 影响分析

- **成本**：+30 iteration = 最多多 30 次 LLM 调用/轮。但 todolist 操作不触发 LLM 调用（是工具调用，不消耗 iteration budget）——实际上 iteration budget 只计 LLM 调用，工具调用不计。+30 是给 subagent 更多"思考+调工具"的轮次空间。
- **安全性**：wall-clock timeout 仍然限制总时间。iteration budget 只是轮次上限，不是时间上限。
- **子 agent 上限**：`effective_extraction_config` 的 `iteration_budget_sub` 仍然作为 cap（`min(role_limit, ceiling)`）。如果用户配了 `iteration_budget_sub=80`，worker 的 90 会被 cap 到 80。

---

## 3. subagent 的 todolist 和主 agent 的关系

### 3.1 完全独立

| 维度 | 主 agent todolist | subagent todolist |
|---|---|---|
| session | 主 session_id | child_session_key |
| 存储 | 同一个 `todos.db`，不同 session_id | 同一个 `todos.db`，不同 session_id |
| VERIFY todo | ✅ 自动插入 | ❌ 不插入 |
| taskflow 链接 | ✅ 可链接 flow_id/step_id | ❌ 无 taskflow 工具 |
| 主 agent 可见？ | ✅ 自己的 | ❌ 看不到 subagent 的 |
| subagent 可见？ | ❌ 看不到主 agent 的 | ✅ 自己的 |

### 3.2 subagent 完成后 todolist 的去向

subagent 的 `success_steps`（handoff）可以从它的 todolist done 项提取：

```python
# 可选：在 completion 阶段从 todolist 提取 success_steps
async def _extract_success_from_todos(session_id):
    todos = await store.get_todos(session_id)
    done_items = [t["content"] for t in todos if t.get("status") == "done"]
    return done_items
```

这让 handoff 的 `success_steps` 更结构化——从 todolist 的 done 项提取，而不是 LLM 自由生成。

### 3.3 清理

subagent run 终态化时清理 todolist（§1.5）。如果 subagent 被 kill/timeout，清理由 orphan_session_sweep 兜底。

---

## 4. 文件改动

### 修改

| 文件 | 改动 |
|---|---|
| `agent/tools/subagent/spawn/child_agent_factory.py` | `_assemble_child_tools` 追加 `build_todolist_tools()` 给所有角色 |
| `agent/tools/todolist/service.py` | `_normalize_verify` 增加 subagent session 检查——subagent 不自动插入 VERIFY todo |
| `agent/tools/todolist/tools/todowrite.py` | metadata scope 改为 `"both"` |
| `config/features/agent_side/iteration_budget.py` | `worker_max_iterations` 60→90，`executor_max_iterations` 90→120 |
| `agent/tools/subagent/spawn/lifecycle.py` | run 终态化时调 `delete_todos_by_session(child_session_key)` + `clear_session_plan_knowledge(child_session_key)`（精准清理，不用 `clear_session`） |
| `server/service/orphan_session_sweep.py` 或 `session/cleanup.py` | 孤儿 subagent session 清理时调 `delete_todos_by_session` + `clear_session_plan_knowledge`（兜底） |

### 不改

| 文件 | 理由 |
|---|---|
| `agent/tools/taskflow/` | taskflow 工具不注入子 agent——现有行为不变 |
| `agent/tools/todolist/service.py` 的 `_VERIFY_BASE_BY_LANG` | VERIFY 文本不变——只是不对 subagent 插入 |

---

## 5. 验证

```bash
# 1. subagent 有 todolist 工具
# a. spawn executor subagent → 工具列表包含 "todo"
# b. spawn researcher subagent → 工具列表包含 "todo"
# c. spawn reviewer subagent → 工具列表包含 "todo"

# 2. subagent 的 todolist 独立
# a. 主 agent 创建 todolist → subagent 看不到
# b. subagent 创建 todolist → 主 agent 看不到

# 3. VERIFY todo 不插入
# a. subagent 创建 plan → 不自动插入 [VERIFY] todo
# b. 主 agent 创建 plan → 自动插入 [VERIFY] todo（现有行为不变）

# 4. taskflow 不可用
# a. subagent 工具列表不包含 taskflow 工具

# 5. 预算
# a. worker subagent iteration_limit = 90
# b. executor subagent iteration_limit = 120
# c. 主 agent iteration_limit = 180（不变）

# 6. 清理
# a. subagent 完成 → 它的 todolist 被清理
# b. subagent timeout → orphan_session_sweep 清理

# 7. 抗压缩
# a. subagent 创建 todolist（3 项）
# b. 触发压缩（microcompact）
# c. 压缩后 subagent 读 todolist → 3 项仍在
# d. subagent 根据 todolist 继续
```

---

## 6. 风险

| 风险 | 缓解 |
|---|---|
| subagent 创建 todolist 浪费轮次 | 不强制——system prompt 不要求创建；subagent 自己判断任务复杂度决定是否用 todolist |
| todolist 残留（subagent 异常退出） | orphan_session_sweep 兜底清理 + run 终态化时清理 |
| subagent 误用 taskflow | taskflow 工具不在子 agent 工具集中——物理隔离 |
| +30 预算增加成本 | iteration budget 只计 LLM 调用；todolist 操作是工具调用不计；wall-clock timeout 限制总时间 |
| `iteration_budget_sub` cap 限制 | 如果用户配了 `iteration_budget_sub=80`，worker 的 90 被 cap 到 80——这是设计（用户可控上限） |
