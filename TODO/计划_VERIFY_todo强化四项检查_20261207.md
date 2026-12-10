# 计划：VERIFY todo 强化——四项检查 + 验收判断

- 建档日期：2026-12-07
- 状态：**待执行**
- 前置：
  - ~~`计划_Gate语义化命名_GateD痕迹清理_20261207.md`~~（已完成并删除，提交 `ed60641f`：Gate 语义化命名已落地）
  - `计划_证据门纠正_CompletionJudge四项检查_GateC主动对账_StepJudge删除_20261207.md`（CompletionJudge 吸收四项检查 + 所有 subagent 提交 handoff）
  - `计划_GateC改造_flow级CompletionJudge_20261207.md`（Gate C 两阶段门，四项检查逻辑可复用）
  - `计划_evidence_ledger完全删除_20261207.md`（SubagentCompletionDrainMiddleware 移除验证逻辑后，VERIFY todo 接管 todolist 级验证职责）
- 目标：VERIFY todo 从"纯 prompt 级指令"强化为"系统计算四项检查 + reviewer LLM 验收判断"——成为 todolist 级的 Gate C 等价物

---

## 0. 现状

VERIFY todo 当前是一条自动插入的 prompt 指令：

```
[VERIFY] 用 reviewer 子代理对整套计划跑验收：
spawn sessions_spawn(functional_role="reviewer")，
把返回的 child_session_key 写进本 todo 的 subagent_id，
然后只把报告为失败的 todo 回退重开。
同时对照 Intent Anchor（目标 / 必须 / 禁止）检查。
```

问题：
1. **纯 prompt 级**——agent 可能跳过（没有代码级硬拦截）
2. **无事实核实**——reviewer 只做语义验收（"代码对不对"），不核实声明（"声称改的文件改了没有"）
3. **SubagentCompletionDrainMiddleware 移除验证逻辑后**，todolist 级没有代码级验证门——VERIFY todo 是唯一的验证环节

---

## 1. 强化方案

### 1.1 两阶段结构（和 Gate C 同构）

```
VERIFY todo 触发（全部工作 todo 完成后）
  │
  ├── Phase 1（系统计算，确定性）
  │     聚合全部 executor 的 handoff → 四项检查
  │     │
  │     ├── 检查 1：成功路径证据匹配
  │     │   全部 executor 的 success_steps vs shadow git + trajectory
  │     │
  │     ├── 检查 2：证据链覆盖率
  │     │   全部 executor 的 expected_evidence_chain 聚合（如果有）
  │     │
  │     ├── 检查 3：修改边界
  │     │   全部 executor 的 allowed_paths 聚合 vs shadow git dirty_paths
  │     │
  │     └── 检查 4：预期外影响
  │         全部文件改动差集 + 高危工具调用
  │     │
  │     ↓
  │     硬性失败（检查 1 ❌ / 检查 3 ❌）
  │     → 直接回退相关 todo（不 spawn reviewer，事实已经不对）
  │     │
  │     无硬性失败 → 进入 Phase 2
  │
  ├── Phase 2（reviewer 子 agent，LLM 判断）
  │     spawn sessions_spawn(functional_role="reviewer")
  │     prompt 注入：
  │     - Phase 1 四项检查结果（✅/❌/⚠️）
  │     - 全部 executor 的结果文本
  │     - 验收标准 + Intent Anchor
  │     │
  │     ↓
  │     reviewer LLM 判断：
  │     "给定这些已核实的事实 + 结果，工作是否满足验收标准？"
  │     │
  │     ↓
  │     报告：intent_match + intent_deviations + 四项检查问题
  │     → 失败/deviating 的 todo 回退重开
  │
  └── reviewer 自己过 CompletionJudge（检查 reviewer 的 handoff）
```

### 1.2 Phase 1 实现——系统计算

Phase 1 不 spawn 子 agent——由系统在 VERIFY todo 触发时直接计算（同步，在 todo service 层）：

```python
# agent/tools/todolist/verify_gate.py（新建）
async def compute_verify_checks(
    session_id: str,
    todos: list[dict],
) -> dict:
    """VERIFY todo Phase 1：聚合全部 executor 的 handoff 做四项检查。"""

    # 收集全部 executor 的 child_session_key（有 subagent_id 的 todo）
    executor_keys = [
        str(todo.get("subagent_id") or "").strip()
        for todo in todos
        if todo.get("subagent_id") and todo.get("metadata", {}).get("kind") != "verify"
    ]

    # 聚合 handoff
    all_success_steps = []
    all_expected_evidence_chain = []
    all_allowed_paths = []
    for key in executor_keys:
        run = get_run_by_child_session_key(key)
        if run and run.handoff:
            all_success_steps.extend(run.handoff.get("success_steps", []))
        # 从 todo 关联的 step 获取 expected_evidence_chain / allowed_paths（如果有 TaskFlow 链接）
        # ...

    # 聚合实际数据
    actual_dirty = set(dirty_paths(project_root))
    all_tool_calls = []
    for key in executor_keys:
        all_tool_calls.extend(await _read_tool_calls(key))

    # 四项检查（复用 evidence_collector 的函数）
    check_1 = _verify_success_path_claims(all_success_steps, actual_dirty, all_tool_calls)
    check_2 = _verify_evidence_chain(all_expected_evidence_chain, actual_dirty, all_tool_calls, executor_keys)
    check_3 = _verify_boundary(actual_dirty, all_allowed_paths)
    check_4 = _verify_unexpected_impact(actual_dirty, _chain_targets(all_expected_evidence_chain), all_allowed_paths, all_tool_calls)

    # 硬性失败判定
    hard_failures = []
    for item in check_1:
        if "❌" in item.get("status", ""):
            hard_failures.append(f"检查 1: {item['claim']}")
    for item in check_3:
        if "❌" in item.get("status", ""):
            hard_failures.append(f"检查 3: {item['file']}")

    return {
        "checks": {
            "1_evidence_match": check_1,
            "2_chain_coverage": check_2,
            "3_boundary": check_3,
            "4_unexpected_impact": check_4,
        },
        "hard_failures": hard_failures,
    }
```

### 1.3 Phase 1 硬性失败时的行为

硬性失败（检查 1 ❌ / 检查 3 ❌）→ **不 spawn reviewer**，直接回退相关 todo：

```python
if verify_results["hard_failures"]:
    # 事实已经不对——不需要 reviewer 做语义判断
    # 回退声称了未找到文件的 todo
    for todo in todos:
        if todo.get("subagent_id"):
            run = get_run_by_child_session_key(todo["subagent_id"])
            if run and run.handoff:
                claimed = extract_file_claims(run.handoff.get("success_steps", []))
                for f in claimed:
                    if not _path_matches(f, actual_dirty):
                        reopen_todo(todo)  # 回退重开
                        break
    return  # 不进入 Phase 2
```

### 1.4 Phase 2 reviewer prompt 改造

VERIFY todo 的 reviewer 子 agent prompt 增加四项检查结果：

```
## Task
你是一个验收审查员。验证整套计划的工作是否满足验收标准。

## Acceptance Criteria
{acceptance_clauses}

## Intent Anchor
目标：{goal}
必须：{must_have}
禁止：{must_not_have}

## Executor Results
[step-1] {result_text_1}
[step-2] {result_text_2}
...

## Fact-Check Results (Phase 1, 系统计算)
检查 1 — 成功路径证据匹配:
  ✅ "modified parser.py" → shadow git 确认
  ❌ "fetched data from API" → trajectory 无记录

检查 2 — 证据链覆盖率: 3/4（1 个 gap）
检查 3 — 修改边界: 全部在 allowed_paths 内
检查 4 — 预期外影响: ⚠️ src/utils.py 未声明改动

## Your Report
回答 JSON：
{
  "intent_match": true/false,
  "intent_deviations": ["偏离1", "偏离2"],
  "failed_todos": ["step-1", "step-3"],
  "overall": "PASS" / "FAIL",
  "reason": "..."
}
```

reviewer 看到的是**已核实的事实 + 结果 + 验收标准**——和 Gate C Phase 2 的 LLM 上下文结构一致。

### 1.5 VERIFY todo 内容改造

当前 VERIFY todo 的 `_VERIFY_BASE_BY_LANG` 指令文本更新——告知 agent Phase 1 会自动运行：

```python
# 改造后 VERIFY todo 内容（以 en 为例）
_VERIFY_BASE_BY_LANG = {
    "en": (
        "[VERIFY] Phase 1 (auto): system verifies executor handoffs against "
        "file changes and tool calls. Phase 2 (you): spawn a reviewer subagent "
        '(sessions_spawn(functional_role="reviewer")) to judge whether the '
        "verified work satisfies the acceptance criteria and Intent Anchor. "
        "Re-open only the todos the reviewer reports as failed or deviating."
    ),
    # zh/ja/ko 同步更新
}
```

---

## 2. 与 Gate C 的关系

| 维度 | Gate C（TaskFlow） | VERIFY todo（todolist） |
|---|---|---|
| 触发 | `taskflow(action="finish")` | 全部工作 todo 完成后 |
| Phase 1 | 系统计算四项检查（flow 级聚合） | 系统计算四项检查（todo 级聚合） |
| Phase 1 硬性失败 | 拒绝 finish | 回退相关 todo |
| Phase 2 | LLM goal_satisfaction | reviewer 子 agent 验收判断 |
| 覆盖 | TaskFlow flow | todolist plan |
| 回归重放 | ✅ 有 | ❌ 无（todolist 不是 DAG，无 flow 级回归） |

**共用函数**：Phase 1 的四项检查函数（`_verify_success_path_claims` / `_verify_evidence_chain` / `_verify_boundary` / `_verify_unexpected_impact`）复用 `evidence_collector.py` 中已实现的函数——同一套逻辑，不同聚合范围。

**如果 todolist plan 链接了 TaskFlow**（todo 有 `flow_id` / `step_id`）：
- Gate C 在 flow finish 时已经做了四项检查
- VERIFY todo 的 Phase 1 可以跳过（避免重复），只做 Phase 2（reviewer 验收）
- 或者 Phase 1 仍然运行但结果和 Gate C 一致（幂等，不冲突）

---

## 3. 文件改动

### 新增

| 文件 | 说明 |
|---|---|
| `agent/tools/todolist/verify_gate.py` | **新建**：`compute_verify_checks()` Phase 1 计算逻辑 |

### 修改

| 文件 | 改动 |
|---|---|
| `agent/tools/todolist/service.py` | VERIFY todo 触发时调 `compute_verify_checks()`；Phase 1 硬性失败时回退 todo；Phase 2 spawn reviewer 时注入四项检查结果到 prompt |
| `agent/tools/todolist/service.py` | `_VERIFY_BASE_BY_LANG` 四语言更新（告知 Phase 1 自动运行） |
| `agent/tools/todolist/tools/todowrite.py` | todo 标记 done 时触发 VERIFY 检查（如果该 todo 是最后一个工作 todo） |

### 不修改

| 文件 | 理由 |
|---|---|
| `agent/tools/taskflow/evidence_collector.py` | 四项检查函数复用（已在前置计划中实现） |
| `agent/tools/pub_base/shadow_git.py` | `dirty_paths()` 不变 |
| `server/service/trajectory_store.py` | `read()` API 不变 |
| `agent/middlewares/subagent_completion_drain/core.py` | 已在前置计划中移除验证逻辑 |

### 测试

| 文件 | 改动 |
|---|---|
| `tests/agent/tools/todolist/test_verify_gate.py` | **新建**：Phase 1 四项检查 + 硬性失败回退 + Phase 2 reviewer prompt |
| `tests/agent/tools/todolist/test_service.py` | VERIFY todo 触发逻辑测试 |

---

## 4. 验证

```bash
# 1. 单元测试
uv run --no-sync pytest tests/agent/tools/todolist/ -q

# 2. 类型检查
uv run --no-sync basedpyright agent/tools/todolist/verify_gate.py agent/tools/todolist/service.py

# 3. 手动验证
# a. 创建 3 个工作 todo + 1 个 VERIFY todo
# b. 全部工作 todo 完成后 VERIFY 触发
# c. Phase 1 自动运行：四项检查结果在日志中可见
# d. Phase 1 硬性失败（executor 声称改了 X.py 但 shadow git 没有）→ 相关 todo 回退，不 spawn reviewer
# e. Phase 1 通过 → spawn reviewer，reviewer prompt 包含四项检查结果
# f. reviewer 报告 intent_match + failed_todos → 回退失败 todo
```

---

## 5. 风险

| 风险 | 缓解 |
|---|---|
| executor 没有提交 handoff（子 agent 没写 JSON 块） | 前置计划要求所有 subagent 在 system prompt 中被要求提交 handoff；缺失时 Phase 1 跳过该 executor 的检查 |
| todolist plan 没有 expected_evidence_chain / allowed_paths | 检查 2/3 跳过（和 CompletionJudge 对非 TaskFlow 子 agent 的处理一致） |
| Phase 1 计算延迟 | 四项检查是 shadow git + trajectory 查询，<100ms；不 spawn 子 agent，同步计算 |
| reviewer 子 agent 的 prompt 过长（全部 executor 结果 + 四项检查） | `max_result_chars` 截断每个 executor 结果；四项检查结果精简为 ✅/❌/⚠️ + 文件名 |
| todolist plan 链接了 TaskFlow（有 flow_id） | Phase 1 可跳过（Gate C 已做），只做 Phase 2；或运行但幂等 |

---

## 6. 实施偏移修正（2026-12-09 实施后补录）

### 实施状态：verify_gate.py 已建，service.py 集成待做

| 范围 | 状态 | 说明 |
|---|---|---|
| `verify_gate.py` 新建 | ✅ 已完成 | `compute_verify_checks(todos, session_id)` — 聚合 executor handoffs + 四项检查 |
| `service.py` VERIFY 触发集成 | ❌ 待做 | VERIFY todo 触发时调 `compute_verify_checks()`，注入结果到 reviewer prompt |
| `_VERIFY_BASE_BY_LANG` 文案更新 | ❌ 待做 | 告知 agent Phase 1 会自动运行 |
| 测试 | ❌ 待做 | |

### 偏移 1：复用 evidence_collector 的四项检查函数

`compute_verify_checks` 直接 import 并复用 `evidence_collector.py` 中的：
- `_normalize_success_steps` / `extract_file_claims`
- `_verify_success_path_claims` / `_verify_evidence_chain` / `_verify_boundary` / `_verify_unexpected_impact`
- `_read_tool_calls` / `format_verification_for_prompt`

与 Gate C（Plan 3）和 CompletionJudge（Plan 2）共用同一套检查函数——三个层级（spawn / flow / todolist）的 fact-check 逻辑完全一致。

### 偏移 2：handoff 访问路径 `run.completion.handoff`

与 Plan 2 偏移 2 一致：handoff 在 `CompletionState` 上，不在 `SubagentRunRecord` 上。访问路径 `run.completion.handoff`。

### 偏移 3：success_steps 格式 `list[dict]`

与 Plan 2 偏移 1 一致：`_normalize_success_steps` 归一化 dict/str 两种格式。
