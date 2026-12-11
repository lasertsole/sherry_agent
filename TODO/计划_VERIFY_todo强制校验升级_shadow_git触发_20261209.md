# 计划：VERIFY todo 后置升级——shadow git 有改动时强制校验

- 建档日期：2026-12-09
- 状态：**后续升级**（待 `计划_VERIFY_todo强化四项检查` 和 `计划_GateC_Phase2升级_验证agent` 落地后执行）
- 前置：
  - ~~`计划_VERIFY_todo强化四项检查_20261207.md`~~（已完成并删除：VERIFY todo Phase 1 handoff↔evidence ledger 对账 + Phase 2 reviewer 结构）
  - `计划_GateC_Phase2升级_验证agent_20261209.md`（验证 agent spawn + structured output + 强制收尾轮）
- 目标：VERIFY todo 根据是否有文件改动自动决定校验强度——有改动 = 强制 spawn 验证 agent；无改动 = 回退到 main agent 自行判断

---

## 0. 当前 VERIFY todo 的两个问题

| 问题 | 说明 |
|---|---|
| 纯 prompt 级 | VERIFY todo 是一条文本指令，main agent 可以跳过——不 spawn reviewer 就直接标记完成 |
| 不区分场景 | 纯研究任务（无文件改动）和代码修改任务（有文件改动）用同一套校验强度——研究任务不需要 spawn 验证 agent，代码修改任务必须强制验证 |

---

## 1. 判断条件

### 1.1 shadow git 改动检测

todolist plan 开始时记录 shadow git 基线；VERIFY todo 触发时检查是否有新改动：

```python
# todolist plan 开始时
from agent.tools.pub_base.shadow_git import shadow_head
baseline_tip = shadow_head(session_id, project_root=project_root)

# VERIFY todo 触发时（全部工作 todo 完成）
current_tip = shadow_head(session_id, project_root=project_root)
has_file_changes = current_tip != baseline_tip

# 或更精确：检查 dirty_paths
from agent.tools.pub_base.shadow_git import dirty_paths
dirty = dirty_paths(project_root)
has_file_changes = len(dirty) > 0
```

### 1.2 两层决策

```
全部工作 todo 完成 → VERIFY todo 触发
  ↓
检查 shadow git：有文件改动？
  ↓ 有
第一层：强制校验（code-enforced）
  → spawn 验证 agent（和 Gate C Phase 2 升级同款）
  → 30 轮预算 + structured output + 强制收尾轮
  → agent 用 read_file / web_fetch / terminal 实际核对
  → verdict=FAIL → 回退相关 todo
  → verdict=PASS → 标记 VERIFY todo 完成
  → 不给 main agent 选择权——有文件改动必须验证

  ↓ 无（纯研究/分析任务，没改文件）
第二层：main agent 自行判断（prompt 级）
  → VERIFY todo 保持现有 prompt 指令
  → main agent 决定是否 spawn reviewer
  → 可能跳过（合理——研究任务不需要代码验证）
```

### 1.3 为什么这样分

| 场景 | 有文件改动？ | 校验强度 | 理由 |
|---|---|---|---|
| 代码修改任务（fix bug / add feature） | ✅ 有 | 强制 spawn 验证 agent | 代码改了必须验证正确性 |
| 纯研究任务（调研 / 分析 / 总结） | ❌ 无 | main agent 自行判断 | 没改代码，不需要代码验证；main agent 可选择语义验证或直接通过 |
| 混合任务（研究 + 少量修改） | ✅ 有 | 强制 spawn 验证 agent | 有改动就强制——不管改动多少 |

---

## 2. 实现

### 2.1 shadow git 基线记录

todolist plan 创建时记录基线：

```python
# agent/tools/todolist/service.py

def create_plan(session_id, todos):
    # ... 现有逻辑 ...

    # 记录 shadow git 基线
    from agent.tools.pub_base.shadow_git import shadow_head
    project_root = session_workspace_root(session_id)
    if project_root:
        baseline_tip = shadow_head(session_id, project_root=Path(project_root))
        # 存入 plan state
        plan_state["shadow_git_baseline"] = baseline_tip
```

### 2.2 VERIFY todo 触发时的判断

```python
# agent/tools/todolist/verify_gate.py（新建或扩展现有文件）

async def maybe_force_verification(
    session_id: str,
    plan_state: dict,
    todos: list[dict],
) -> dict | None:
    """检查 shadow git 是否有改动。有改动则强制 spawn 验证 agent。

    返回验证结果 dict（verdict + failed + reason），或 None（无改动，回退到 main agent 判断）。
    """
    from agent.tools.pub_base.shadow_git import dirty_paths, shadow_head
    from agent.tools.pub_base.path_utils import session_workspace_root

    project_root = session_workspace_root(session_id)
    if not project_root:
        return None  # 无项目目录 → 无 shadow git → 回退到 main agent

    # 检查是否有文件改动
    dirty = dirty_paths(Path(project_root))
    if not dirty:
        return None  # 无改动 → 回退到 main agent 自行判断

    # 有改动 → 强制 spawn 验证 agent
    # 复用 Gate C Phase 2 升级的验证 agent spawn 逻辑
    from agent.tools.taskflow.evidence_collector import format_phase1_results
    from agent.tools.subagent import spawn_subagent_direct

    # 聚合全部工作 todo 的 executor handoff
    all_claims = []
    for todo in todos:
        if todo.get("metadata", {}).get("kind") == "verify":
            continue  # 跳过 VERIFY todo 本身
        subagent_id = todo.get("subagent_id", "")
        if subagent_id:
            run = get_run_by_child_session_key(subagent_id)
            if run and run.handoff:
                all_claims.extend(run.handoff.get("success_steps", []))

    # Phase 1 预计算（复用四项检查）
    phase1 = await compute_verify_checks(session_id, todos)

    # 如果 Phase 1 有硬性失败 → 不 spawn agent，直接回退相关 todo
    if phase1.get("hard_failures"):
        for todo in todos:
            # 回退声称了未找到文件的 todo
            ...
        return {"verdict": "FAIL", "failed": phase1["hard_failures"], "reason": "Phase 1 hard failure"}

    # Phase 1 通过 → spawn 验证 agent（30 轮 + structured output + 强制收尾）
    result = await spawn_subagent_direct(
        task=_build_verification_task(all_claims, phase1),
        functional_role_hint="reviewer",
        requester_session_key=session_id,
        goal_max_turns=30,
        output_schema=VERIFICATION_OUTPUT_SCHEMA,
    )

    # 解析结果
    structured = getattr(result, "structured_result", None)
    if structured:
        return structured
    report = parse_verification_report(result.result_text)
    return report  # None if unparseable → fail-open
```

### 2.3 VERIFY todo 触发流程改造

```python
# todolist service 或 verify_gate 中

async def on_verify_todo_triggered(session_id, plan_state, todos):
    """VERIFY todo 触发时的入口。"""
    # 第一层：shadow git 有改动 → 强制验证
    result = await maybe_force_verification(session_id, plan_state, todos)

    if result is not None:
        # 强制验证有结果
        if result.get("verdict") == "FAIL":
            # 回退失败的 todo
            failed_todos = result.get("failed", [])
            for todo in todos:
                if any(f in str(todo.get("task", "")) for f in failed_todos):
                    reopen_todo(todo)
            return "FAIL", result.get("reason", "")
        else:
            return "PASS", result.get("reason", "")

    # 第二层：无改动 → 回退到 main agent 自行判断（现有 prompt 级行为）
    # VERIFY todo 保持现有文本指令，main agent 决定是否 spawn reviewer
    return None, None  # None = 不干预，让 main agent 处理
```

### 2.4 验证 agent 复用 Gate C Phase 2 升级的全部机制

| 机制 | 来源 | 复用 |
|---|---|---|
| `output_schema=VERIFICATION_OUTPUT_SCHEMA` | Gate C Phase 2 升级 | ✅ 同一个 schema |
| `goal_max_turns=30` | Gate C Phase 2 升级 | ✅ 同一个预算 |
| 强制收尾轮（工具拦截） | Gate C Phase 2 升级 | ✅ 同一个 `_forced_conclusion_turn()` |
| `functional_role="reviewer"` | 现有 reviewer 角色 | ✅ 同一个角色 |
| Phase 1 四项检查 | VERIFY todo 强化计划 | ✅ 同一套检查函数 |
| structured output 降级梯队 | `child_agent_factory` | ✅ 现有机制 |

---

## 3. 与 Gate C Phase 2 升级的关系

| 维度 | Gate C Phase 2 升级 | VERIFY todo 强制校验 |
|---|---|---|
| 触发条件 | TaskFlow flow finish + Phase 1 通过 | todolist VERIFY todo 触发 + shadow git 有改动 |
| 适用场景 | TaskFlow DAG 编排 | todolist 计划 |
| 验证 agent spawn | 同一套 | 同一套 |
| structured output | 同一个 schema | 同一个 schema |
| 30 轮 + 强制收尾 | 同一套 | 同一套 |
| Phase 1 | flow 级四项检查 | todo 级四项检查 |

两者共享验证 agent 的 spawn 机制、structured output schema、强制收尾轮逻辑——只是触发条件和适用场景不同。

---

## 4. 文件改动

| 文件 | 改动 |
|---|---|
| `agent/tools/todolist/service.py` | plan 创建时记录 `shadow_git_baseline`；VERIFY todo 触发时调 `maybe_force_verification()` |
| `agent/tools/todolist/verify_gate.py` | 新增 `maybe_force_verification()` + `on_verify_todo_triggered()` |

### 不改

| 文件 | 理由 |
|---|---|
| `shadow_git.py` | `dirty_paths()` / `shadow_head()` 已有 |
| `child_agent_factory.py` | structured output 降级梯队不变 |
| `lifecycle.py` | 强制收尾轮逻辑不变（Gate C Phase 2 升级已实现） |
| `safe_tool_node.py` | 工具拦截逻辑不变（Gate C Phase 2 升级已实现） |
| VERIFY todo 文本 | 无改动时保持现有 prompt 指令（第二层） |

---

## 5. 验证

```bash
# 1. 有文件改动的场景
# a. 创建 todolist plan + 执行修改文件的 todo
# b. shadow git 有 dirty_paths → VERIFY todo 触发 → 强制 spawn 验证 agent
# c. 验证 agent 30 轮 + structured output → verdict=PASS/FAIL
# d. verdict=FAIL → 回退 todo

# 2. 无文件改动的场景
# a. 创建 todolist plan + 执行纯研究 todo（不写文件）
# b. shadow git dirty_paths 为空 → VERIFY todo 保持 prompt 级
# c. main agent 自行决定是否 spawn reviewer

# 3. Phase 1 硬性失败
# a. executor 声称改了 X.py 但 shadow git 没有
# b. Phase 1 检测到 → 不 spawn agent → 直接回退 todo

# 4. 验证 agent 预算耗尽
# a. 30 轮耗尽 → 强制收尾轮 → structured output（含 unverified）
# b. 按 verdict 判定
```

---

## 6. 风险

| 风险 | 缓解 |
|---|---|
| shadow git 基线丢失（进程重启） | `dirty_paths()` 检查当前状态——不需要基线也能判断"有没有改动"（dirty = 有改动） |
| 研究任务也写了临时文件 | `dirty_paths` 的 `.gitignore` 排除规则已过滤临时文件；只追踪项目源文件改动 |
| 验证 agent 成本（todolist 也 spawn） | 只在有文件改动时 spawn——研究任务不 spawn；代码修改任务确实需要验证 |
| 无改动但 main agent 跳过验证 | 第二层是 prompt 级，main agent 可以跳过——这是设计选择（无文件改动 = 无需代码验证） |
| todolist 和 TaskFlow 混用 | 如果 todo 链接了 TaskFlow（有 flow_id），Gate C 在 flow finish 时已经验证——VERIFY todo 可以检查 flow 是否已经过 Gate C，如果是则跳过强制验证 |
