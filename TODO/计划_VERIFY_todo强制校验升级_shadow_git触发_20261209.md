# 计划：VERIFY todo 后置升级——shadow git 有改动时强制轻 fork 校验

- 建档日期：2026-12-09（2026-12-11 修订：改用统一 `fork_agent(mode="light")`，与 Gate C Phase 2 一致）
- 状态：**后续升级**（待 `计划_VERIFY_todo强化四项检查` 和 `计划_GateC_Phase2升级_验证agent` 落地后执行）
- 前置：
  - `计划_VERIFY_todo强化四项检查_20261207.md`（VERIFY todo 四项检查 + Phase 1/Phase 2 结构）
  - `计划_GateC_Phase2升级_验证agent_20261209.md`（轻 fork 验证 agent）✅ 已对齐
  - `计划_fork基础设施统一_20261209.md`（统一 `fork_agent()` 单函数 + mode 参数）✅
- 目标：VERIFY todo 根据是否有文件改动自动决定校验强度——有改动 = 强制轻 fork 验证；无改动 = 回退到 main agent 自行判断

---

## 0. 当前 VERIFY todo 的两个问题

| 问题 | 说明 |
|---|---|
| 纯 prompt 级 | VERIFY todo 是一条文本指令，main agent 可以跳过——不验证就直接标记完成 |
| 不区分场景 | 纯研究任务（无文件改动）和代码修改任务（有文件改动）用同一套校验强度——研究任务不需要 fork 验证，代码修改任务必须强制验证 |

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
  → fork_agent(mode="light", ...)（和 Gate C Phase 2 同款）
  → max_iterations=30 + lane="background_review"
  → fork 用 read_file / web_fetch / terminal 实际核对
  → 解析 verdict=FAIL → 回退相关 todo
  → 解析 verdict=PASS → 标记 VERIFY todo 完成
  → 不给 main agent 选择权——有文件改动必须验证

  ↓ 无（纯研究/分析任务，没改文件）
第二层：main agent 自行判断（prompt 级）
  → VERIFY todo 保持现有 prompt 指令
  → main agent 决定是否验证
  → 可能跳过（合理——研究任务不需要代码验证）
```

### 1.3 为什么这样分

| 场景 | 有文件改动？ | 校验强度 | 理由 |
|---|---|---|---|
| 代码修改任务（fix bug / add feature） | ✅ 有 | 强制轻 fork 验证 | 代码改了必须验证正确性 |
| 纯研究任务（调研 / 分析 / 总结） | ❌ 无 | main agent 自行判断 | 没改代码，不需要代码验证；main agent 可选择语义验证或直接通过 |
| 混合任务（研究 + 少量修改） | ✅ 有 | 强制轻 fork 验证 | 有改动就强制——不管改动多少 |

### 1.4 为什么用轻 fork 而不是 spawn_subagent_direct（reviewer）

| 维度 | spawn_subagent_direct（reviewer） | 轻 fork |
|---|---|---|
| checkpointer | 有（写 checkpoints.db） | 无（不落盘） |
| announcement pipeline | 有（registry / announce / sweeper） | 无（跑完即丢） |
| 角色系统 | 需要 reviewer 角色定义 + 工具集 | 不需要（用调用方 system prompt + 全部工具） |
| output_schema | 支持 structured output | 从 result_text 解析 JSON（文本回退） |
| 前缀缓存 | ❌ 全新 prompt | ✅ 继承调用方 system prompt → cache hit |
| 成本 | 高（checkpoint + announce 开销） | 低（只有 task tokens + cache hit） |
| 清理 | 需要（checkpoint 删除） | 不需要 |
| 适合验证 | 过重——验证不需要持久化 | ✅ 轻量、一次性、跑完即丢 |

**选轻 fork**——和 Gate C Phase 2 同款理由：验证只需要 goal + results + Phase 1 + 工具，不需要 subagent 的持久化、注册、公告机制。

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
# agent/tools/todolist/verify_gate.py（扩展现有文件）

async def maybe_force_verification(
    session_id: str,
    plan_state: dict,
    todos: list[dict],
) -> dict | None:
    """检查 shadow git 是否有改动。有改动则强制轻 fork 验证。

    返回验证结果 dict（verdict + failed + reason），或 None（无改动，回退到 main agent 判断）。
    """
    from agent.tools.pub_base.shadow_git import dirty_paths
    from agent.tools.pub_base.path_utils import session_workspace_root

    project_root = session_workspace_root(session_id)
    if not project_root:
        return None  # 无项目目录 → 无 shadow git → 回退到 main agent

    # 检查是否有文件改动
    dirty = dirty_paths(Path(project_root))
    if not dirty:
        return None  # 无改动 → 回退到 main agent 自行判断

    # 有改动 → Phase 1 预计算（复用四项检查）
    from agent.tools.todolist.verify_gate import compute_verify_checks
    phase1 = await compute_verify_checks(session_id, todos)

    # 如果 Phase 1 有硬性失败 → 不 fork，直接回退相关 todo
    if phase1.get("hard_failures"):
        return {
            "verdict": "FAIL",
            "failed": phase1["hard_failures"],
            "reason": "Phase 1 hard failure",
        }

    # Phase 1 通过 → 轻 fork 验证（和 Gate C Phase 2 同款）
    result = await _fork_verify_todos(session_id, todos, phase1, dirty)

    return result  # {"verdict": "PASS"|"FAIL", "failed": [...], "reason": "..."}
```

### 2.3 新增 `_fork_verify_todos` 函数

```python
async def _fork_verify_todos(
    session_id: str,
    todos: list[dict],
    phase1: dict,
    dirty_paths: list[str],
) -> dict:
    """轻 fork 验证 todolist 的全部工作 todo。

    复用 Gate C Phase 2 的 fork_agent(mode="light") 机制。
    fail-open：fork 异常或预算耗尽 → PASS（不阻塞 todolist）。
    """
    from pub.fork import fork_agent
    from agent.tools.taskflow.evidence_collector import format_verification_for_prompt
    from runtime.data_provider import get_prompt_data
    from models import build_taskflow_llm
    import json

    # 聚合全部工作 todo 的 executor handoff
    all_claims = []
    for todo in todos:
        if todo.get("metadata", {}).get("kind") == "verify":
            continue
        subagent_id = todo.get("subagent_id", "")
        if subagent_id:
            run = get_run_by_child_session_key(subagent_id)
            if run and run.completion.handoff:
                all_claims.extend(run.completion.handoff.get("success_steps", []))

    task = f"""## Verification Task

You are a FORK of the agent that executed this todolist. Your job is to
verify whether the collected work is correct — using your tools, not
just reading text.

Todos completed:
{json.dumps([{k: todo[k] for k in ("id", "task", "status") if k in todo} for todo in todos if todo.get("metadata", {}).get("kind") != "verify"], indent=2)}

Executor handoffs (success steps):
{json.dumps(all_claims, indent=2)[:8000]}

Phase 1 Fact-Check Results (system-computed):
{format_verification_for_prompt(phase1)}

Changed files (shadow git):
{chr(10).join(dirty_paths)}

## Verification Steps
1. Run the project's tests: `terminal(commands="pytest -q")` or equivalent
2. Read the changed files: `read_file(path="...")` for each file above
3. Verify the todo claims match what was actually done
4. Check edge cases

## Output
Return a JSON object:
{{"verdict": "PASS" | "FAIL", "reason": "<one sentence>", "failed_todos": ["todo-id-1", ...]}}
"""

    try:
        system_prompt = await get_prompt_data(session_id)

        result = await fork_agent(
            mode="light",
            session_id=session_id,              # inherit state_register
            system_prompt=system_prompt,        # cache hit
            task=task,
            model=build_taskflow_llm(),
            max_iterations=30,                  # VERIFY todo 预算 30（比 Gate C 的 10 大——todo 更多）
            lane="background_review",
        )

        result_text = result.result_text
        if not result_text.strip():
            logger.warning("VERIFY todo fork: no result, failing open")
            return {"verdict": "PASS", "failed": [], "reason": "no result (fail-open)"}

        try:
            verdict_data = json.loads(result_text)
        except (json.JSONDecodeError, ValueError):
            if "PASS" in result_text.upper():
                return {"verdict": "PASS", "failed": [], "reason": "parsed from text"}
            if "FAIL" in result_text.upper():
                return {"verdict": "FAIL", "failed": [], "reason": result_text[:300]}
            return {"verdict": "PASS", "failed": [], "reason": "unparseable (fail-open)"}

        verdict = str(verdict_data.get("verdict", "")).upper()
        reason = str(verdict_data.get("reason", ""))
        failed = verdict_data.get("failed_todos", [])

        return {"verdict": verdict, "failed": failed, "reason": reason}

    except Exception as exc:
        logger.warning("VERIFY todo fork failed (fail-open): {}", exc)
        return {"verdict": "PASS", "failed": [], "reason": f"fork error (fail-open): {exc}"}
```

### 2.4 VERIFY todo 触发流程改造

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
                if any(f in str(todo.get("id", "")) for f in failed_todos):
                    reopen_todo(todo)
            return "FAIL", result.get("reason", "")
        else:
            return "PASS", result.get("reason", "")

    # 第二层：无改动 → 回退到 main agent 自行判断（现有 prompt 级行为）
    return None, None  # None = 不干预，让 main agent 处理
```

### 2.5 fail-open 语义

| 场景 | 行为 |
|---|---|
| fork 成功返回 PASS | VERIFY todo 完成 |
| fork 成功返回 FAIL | 回退相关 todo |
| fork 异常/crash | **fail-open**：PASS |
| fork 预算耗尽（30 轮没给结论） | **fail-open**：PASS + warning 日志 |
| JSON 解析失败 | 文本回退解析（含 PASS → 通过，含 FAIL → 拒绝，否则 fail-open） |

**fail-open 理由**：fork 是升级层，不是安全门。Phase 1 的确定性检查（hard_failures）才是安全门——它不 fail-open。

---

## 3. 与 Gate C Phase 2 的关系

| 维度 | Gate C Phase 2 | VERIFY todo 强制校验 |
|---|---|---|
| 触发条件 | TaskFlow flow finish + Phase 1 通过 | todolist VERIFY todo 触发 + shadow git 有改动 |
| 适用场景 | TaskFlow DAG 编排 | todolist 计划 |
| 验证机制 | `fork_agent(mode="light")` | `fork_agent(mode="light")` — **同一入口** |
| 预算 | max_iterations=10 | max_iterations=30（todo 更多） |
| Phase 1 | flow 级四项检查 | todo 级四项检查 |
| fail-open | ✅ | ✅ |
| 前缀缓存 | ✅ 继承调用方 system prompt | ✅ 同 |
| 工具 | 全部工具 | 全部工具 |

两者共享 `fork_agent(mode="light")` 入口和 Phase 1 四项检查函数——只是触发条件、预算、适用场景不同。

### 3.1 删掉的（从之前的方案）

| 项 | 理由 |
|---|---|
| `spawn_subagent_direct` 调用 | 改用 `fork_agent(mode="light")` |
| `functional_role_hint="reviewer"` | 轻 fork 用调用方 system prompt，不需要角色 |
| `output_schema=VERIFICATION_OUTPUT_SCHEMA` | 轻 fork 不支持 structured output——从 result_text 解析 |
| 强制收尾轮（`_forced_conclusion_turn()`） | 轻 fork 只用 max_iterations 预算约束 + fail-open |
| reviewer 角色 | 不需要——fork 继承全部工具 |
| structured output 降级梯队 | 不需要——文本解析 + JSON 回退 |

---

## 4. 文件改动

| 文件 | 改动 |
|---|---|
| `agent/tools/todolist/service.py` | plan 创建时记录 `shadow_git_baseline`；VERIFY todo 触发时调 `maybe_force_verification()` |
| `agent/tools/todolist/verify_gate.py` | 新增 `maybe_force_verification()` + `on_verify_todo_triggered()` + `_fork_verify_todos()` |

### 不改

| 文件 | 理由 |
|---|---|
| `shadow_git.py` | `dirty_paths()` / `shadow_head()` 已有 |
| `pub/fork.py` | 前置依赖（`计划_fork基础设施统一` 已建） |
| VERIFY todo 文本 | 无改动时保持现有 prompt 指令（第二层） |

---

## 5. 验证

```bash
# 1. 有文件改动的场景
# a. 创建 todolist plan + 执行修改文件的 todo
# b. shadow git 有 dirty_paths → VERIFY todo 触发 → 强制轻 fork 验证
# c. fork 30 轮 → 解析 verdict=PASS/FAIL
# d. verdict=FAIL → 回退 todo

# 2. 无文件改动的场景
# a. 创建 todolist plan + 执行纯研究 todo（不写文件）
# b. shadow git dirty_paths 为空 → VERIFY todo 保持 prompt 级
# c. main agent 自行决定是否验证

# 3. Phase 1 硬性失败
# a. executor 声称改了 X.py 但 shadow git 没有
# b. Phase 1 检测到 → 不 fork → 直接回退 todo

# 4. fork 预算耗尽
# a. 30 轮耗尽 → fail-open → PASS + warning

# 代码验证
grep -n "fork_agent\|maybe_force_verification" agent/tools/todolist/verify_gate.py
python -c "from pub.fork import fork_agent; print('fork_agent importable')"
```

---

## 6. 风险

| 风险 | 缓解 |
|---|---|
| shadow git 基线丢失（进程重启） | `dirty_paths()` 检查当前状态——不需要基线也能判断"有没有改动"（dirty = 有改动） |
| 研究任务也写了临时文件 | `dirty_paths` 的 `.gitignore` 排除规则已过滤临时文件；只追踪项目源文件改动 |
| fork 成本（todolist 也 fork） | 只在有文件改动时 fork——研究任务不 fork；代码修改任务确实需要验证 |
| 无改动但 main agent 跳过验证 | 第二层是 prompt 级，main agent 可以跳过——这是设计选择（无文件改动 = 无需代码验证） |
| todolist 和 TaskFlow 混用 | 如果 todo 链接了 TaskFlow（有 flow_id），Gate C 在 flow finish 时已经验证——VERIFY todo 可以检查 flow 是否已经过 Gate C，如果是则跳过强制验证 |
| fork 30 轮成本 | 前缀缓存命中（继承调用方 system prompt）→ 比全新 spawn 便宜；Phase 1 hard_failures 短路避免不必要的 fork |
