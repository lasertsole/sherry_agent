# 计划：Gate C 改造——吸收 Gate E，从 evidence ledger 检查改为 flow 级两阶段门

- 建档日期：2026-12-07
- 状态：**待执行**
- 前置：
  - ~~`计划_Gate语义化命名_GateD痕迹清理_20261207.md`~~（已完成并删除，提交 `ed60641f`：语义化名称 `evidence_reconciliation` / `goal_satisfaction` 等已落地；符号 `_evidence_gate`→`_evidence_reconciliation_gate`、`_goal_gate`→`_goal_satisfaction_gate`、`_EvidenceGateOutcome`→`_EvidenceReconciliationOutcome`，本计划引用新符号名；Gate E 的 `goal_satisfaction` 保留，待本计划吸收）
  - `计划_证据门纠正_CompletionJudge四项检查_GateC主动对账_StepJudge删除_20261207.md`（CompletionJudge 吸收四项检查 + StepJudge 删除 + 所有 subagent 提交 handoff 必须先完成——本计划的四项检查逻辑和 handoff 提取机制依赖该计划落地）
- 目标：Gate C（evidence_reconciliation）从"检查 evidence ledger 有无 FAIL/stale/broken"改为**两阶段门**——Phase 1 确定性四项检查 + 回归重放；Phase 2 LLM 目标判断（吸收 Gate E）。Gate E（goal_satisfaction）合并进 Gate C 后删除
- 非目标：不改 CompletionJudge（spawn 级，前置计划已覆盖）；不改 Gate A / Gate B（DAG 完整性 / 未解决步骤，不变）

---

## 0. 改造前后的 Gate C

| 维度 | 改造前 | 改造后 |
|---|---|---|
| 数据源 | evidence ledger（`collect_evidence_summary(flow_id)`） | 全部 step 的 handoff 聚合 + shadow git + trajectory |
| 检查内容 | evidence 有无 FAIL/stale/broken | Phase 1：四项检查（flow 级聚合）+ 回归重放；Phase 2：LLM 目标判断（吸收 Gate E） |
| 判定方式 | 字符串匹配（"FAIL"/"[stale]"/"[broken]"） | Phase 1 确定性 + Phase 2 LLM（opt-in） |
| evidence ledger 依赖 | ✅ 读 `read_for_flow` + `collect_evidence_summary` + `reverify_flow_evidence` | ❌ 不再读 evidence ledger |
| Gate E | 独立门，Gate C 之后运行 | **合并进 Gate C Phase 2，Gate E 删除** |
| 问题 | 混杂失败分支（曾经失败但已修复的也判 FAIL）；不看 handoff；Gate C 和 Gate E 分离导致 LLM 看不到事实核实结果 | — |

---

## 1. flow 级四项检查

### 1.1 数据聚合

Gate C 在 `taskflow_finish` 时，从全部 step 聚合 handoff 和验证数据：

```python
async def _evidence_reconciliation_gate(flow, steps) -> _EvidenceReconciliationOutcome:
    """flow 级 CompletionJudge——聚合全部 step 的 handoff 做四项检查 + 回归重放。"""

    # ── 聚合全部 step 的 handoff ──
    all_success_steps = []
    all_expected_evidence_chain = []
    all_allowed_paths = []
    all_child_session_keys = []

    for step in steps:
        child_key = str(step.get("child_session_key") or "")
        all_child_session_keys.append(child_key)

        run = get_run_by_child_session_key(child_key)
        if run and run.handoff:
            all_success_steps.extend(run.handoff.get("success_steps", []))

        chain = step.get("expected_evidence_chain") or []
        all_expected_evidence_chain.extend(chain)

        paths = step.get("allowed_paths") or []
        all_allowed_paths.extend(paths)

    # ── 聚合实际数据 ──
    actual_dirty = set(dirty_paths(project_root))
    all_tool_calls = []
    for child_key in all_child_session_keys:
        all_tool_calls.extend(await _read_tool_calls(child_key))

    # ── 四项检查（flow 级）──
    check_1 = _verify_success_path_claims(all_success_steps, actual_dirty, all_tool_calls)
    check_2 = _verify_evidence_chain(all_expected_evidence_chain, actual_dirty, all_tool_calls, all_child_session_keys)
    check_3 = _verify_boundary(actual_dirty, all_allowed_paths)
    check_4 = _verify_unexpected_impact(actual_dirty, _chain_targets(all_expected_evidence_chain), all_allowed_paths, all_tool_calls)

    # ── 回归重放 ──
    regression = await _replay_verification_commands(all_success_steps, all_child_session_keys, project_root)

    # ── 判定 ──
    ...
```

### 1.2 检查 1：成功路径证据匹配（flow 级聚合）

聚合全部 step 的 `success_steps`，逐条在 shadow git + trajectory 中核实：

```
全部 step 的 success_steps 聚合
  ↓
每条声明：
  文件 → shadow git dirty_paths 核实
  验证命令 → trajectory store 工具调用记录核实
  数据来源 → trajectory store web_fetch/web_search 核实
  ↓
逐条标注：✅ 匹配 / ❌ 未找到 / ⚠️ 无法判定
```

和 CompletionJudge 的检查 1 相同，但范围是全部 step 的 success_steps 聚合。

### 1.3 检查 2：证据链覆盖率（flow 级聚合）

聚合全部 step 的 `expected_evidence_chain`，做覆盖率评估：

```
全部 step 的 expected_evidence_chain 聚合
  ↓
每个节点的 target 在 handoff/shadow git/trajectory 中模糊匹配
  ↓
报告覆盖率 X/Y + gap 列表（宽松匹配，LLM 参考材料）
```

### 1.4 检查 3：修改边界（flow 级聚合）

聚合全部 step 的 `allowed_paths`，检查整个 flow 的文件改动是否越界：

```
全部 step 的 allowed_paths 聚合
  ↓
shadow git dirty_paths 中的每个文件是否在聚合 allowed_paths 内
  ↓
越界 → ❌（如 step B 改了不在任何 step allowed_paths 中的文件）
```

flow 级边界检查能发现 **step 之间的越界**——step B 改了只有 step A 被允许改的文件。

### 1.5 检查 4：预期外影响（flow 级）

对比整个 flow 的全部文件改动 vs 全部预期改动 + 全部允许范围：

```
全部实际改动（shadow git dirty_paths）
  − 全部预期改动（全部 step 的 expected_evidence_chain 中 file_modification 类型的 target）
  − 全部允许范围（全部 step 的 allowed_paths 聚合）
  = 预期外改动
  ↓
+ trajectory 中的高危工具调用（rm/reset/install）
  ↓
⚠️ 注入结果，Gate C 判定
```

flow 级检查 4 能发现 **step 间的交叉影响**——step B 改了文件，导致 step A 的验证结果不再有效（这个文件在 A 的 expected_evidence 中但被 B 修改了）。

---

## 2. 回归重放

### 2.1 为什么保留回归重放

四项检查是**声明核实**——检查子 agent 声称的文件改动和工具调用是否真实存在。但它们无法回答"**现在**验证是否仍然通过"——step A 跑了 pytest 并通过，但 step B 后来改了被测文件，A 的测试可能现在失败了。

回归重放在 flow finish 时**重新执行**验证命令，确认当前工作区状态下验证仍然通过。

### 2.2 命令来源改为 handoff / trajectory

当前回归重放从 evidence ledger 提取验证命令。改为从两个来源提取：

| 来源 | 提取方式 | 内容 |
|---|---|---|
| handoff success_steps | `extract_verification_claims(success_steps)` | 子 agent 声称跑的验证命令 |
| trajectory store | 筛选 tool_name 含 terminal/python_repl 且 args 匹配验证模式的调用 | 实际跑的验证命令 |

两个来源取并集——handoff 声称的 + trajectory 实际记录的，避免遗漏。

### 2.3 重放逻辑

```python
async def _replay_verification_commands(
    all_success_steps: list[str],
    child_session_keys: list[str],
    project_root: Path,
) -> dict:
    """从 handoff + trajectory 提取验证命令，重放确认当前仍然通过。"""

    # 从 handoff 提取验证声明
    claimed_verifies = extract_verification_claims(all_success_steps)

    # 从 trajectory 提取实际验证命令
    actual_verifies = []
    for key in child_session_keys:
        calls = await _read_tool_calls(key)
        for c in calls:
            if _matches_verify_pattern(c):
                actual_verifies.append(c["args"])

    # 并集去重
    all_verifies = list(dict.fromkeys(claimed_verifies + actual_verifies))

    # 重放（复用现有 regression_gate 的安全执行逻辑）
    from agent.tools.pub_base.regression_gate import _safe_replay
    results = []
    for cmd in all_verifies:
        result = await _safe_replay(cmd, project_root)
        results.append({"command": cmd, "passed": result.passed, "output": result.output[:200]})

    return {
        "replayed": len(all_verifies),
        "passed": sum(1 for r in results if r["passed"]),
        "failed": [r for r in results if not r["passed"]],
    }
```

### 2.4 与现有 regression_gate.py 的关系

现有 `regression_gate.py::reverify_flow_evidence()` 从 evidence ledger 提取命令并重放。改造后：
- 命令来源从 evidence ledger 改为 handoff + trajectory
- 重放的安全执行逻辑（白名单执行器、无 shell、超时）保留——`_safe_replay` 函数复用
- 重放结果不再写回 evidence ledger（broken/unmark 行）——改为直接作为 Gate C 的判定依据

---

## 3. 两阶段判定

### Phase 1（始终运行，确定性）

| 检查结果 | 含义 | 判定 |
|---|---|---|
| 检查 1 有 ❌（声明未找到） | handoff 声称的文件/工具调用不存在 | ❌ 拒绝（不调 LLM） |
| 检查 3 有 ❌（越界） | 文件改动超出 allowed_paths | ❌ 拒绝（不调 LLM） |
| 回归重放有 failed | 验证命令重放失败——当前工作区状态下验证不通过 | ❌ 拒绝（不调 LLM） |
| 检查 2 覆盖率低 | handoff 未覆盖预期证据链 | ⚠️ 软性警告，记录结果 |
| 检查 4 有 ⚠️ | 有预期外改动 | ⚠️ 软性警告，记录结果 |
| 全部通过 + 无硬性失败 | 事实核实通过 | → 进入 Phase 2（如果有 goal）或直接通过 |

**Phase 1 fail-open 语义**：shadow git / trajectory 读不了 → **拒绝**（事实不可核实 = 不可信完成，不能放行）。回归重放执行错误 → **fail-open 放行**（基础设施错误不阻塞流程）。

### Phase 2（opt-in，当 flow 有 description 且 steps >= min_steps）

Phase 1 无硬性失败后，如果 flow 有 `description`（goal）且 step 数 >= `GOAL_GATE["min_steps"]`（默认 3），运行 LLM 目标判断：

```python
async def _phase2_goal_judgment(
    flow: dict,
    phase1_results: dict,
) -> str | None:
    """Phase 2: LLM 判断结果集是否满足目标。吸收原 Gate E。"""
    goal = str((flow.get("state") or {}).get("description") or "")
    if not goal:
        return None  # 无 goal，跳过 Phase 2

    results = [...]  # step results
    prompt = f"""
Goal:
{goal}

Step results:
{joined_results}

Fact-Check Results (Phase 1):
{format_phase1_results(phase1_results)}

Does the collected work satisfy the goal, given the verified facts above?
Answer: 'GOAL_MET: <reason>' or 'GOAL_NOT_MET: <what is missing>'.
"""
    # LLM 调用（fail-open）
    response = await llm.ainvoke(...)
    if "GOAL_NOT_MET" in response:
        return f"Error: goal not met: {reason}"
    return None  # 通过
```

**Phase 2 的 LLM 上下文比原 Gate E 更丰富**：
- 原 Gate E 只看 `step results + goal`
- 合并后 Phase 2 看 `step results + goal + Phase 1 四项检查结果 + 回归重放结果`
- LLM 能看到"检查 2 覆盖率低""检查 4 有预期外改动"等软性警告，做更准确的目标判断

**Phase 2 fail-open 语义**：LLM 调用失败 / 不可解析 → **fail-open 放行**（判断器坏了不阻塞流程，和原 Gate E 一致）。

**Phase 2 opt-in 条件**（保留原 Gate E 的配置）：
- `GOAL_GATE["enabled"]`（默认 True）—— Phase 2 总开关
- flow 有 `description` 字段 —— 没有目标就跳过
- `len(steps) >= GOAL_GATE["min_steps"]`（默认 3）—— 小 flow 已由 CompletionJudge 覆盖

### 两阶段合并后的完整判定流

```
Gate C（evidence_reconciliation）
  │
  ├── Phase 1（确定性，始终运行）
  │     检查 1（成功路径证据匹配）
  │     检查 2（证据链覆盖率）
  │     检查 3（修改边界）
  │     检查 4（预期外影响）
  │     回归重放
  │     ↓
  │     硬性失败 → ❌ 拒绝（不调 LLM）
  │     无硬性失败 → 继续
  │
  ├── Phase 2（LLM，opt-in）
  │     条件：GOAL_GATE["enabled"] + flow 有 description + steps >= min_steps
  │     ↓
  │     LLM 判断：step results + goal + Phase 1 检查结果
  │     ↓
  │     GOAL_NOT_MET → ❌ 拒绝
  │     GOAL_MET 或 LLM 失败（fail-open）→ ✅ 通过
  │
  └── 无 goal 或 steps < min_steps → Phase 2 跳过 → ✅ 通过
```

### 与原 Gate E 的对比

| 维度 | 原 Gate E（独立） | 合并后 Phase 2 |
|---|---|---|
| 时机 | Gate C 之后单独运行 | Gate C Phase 1 之后，同一门内 |
| LLM 输入 | step results + goal | step results + goal + **Phase 1 四项检查结果 + 回归重放** |
| opt-in 条件 | `GOAL_GATE["enabled"]` + description + min_steps | 相同（配置迁移） |
| fail-open | LLM 失败 → 放行 | 相同 |
| 配置 | `config/features/agent_side/goal_gate.py` | 合并到 Gate C 配置 |

---

## 4. Gate C 和 Gate E 的分工 → 合并后的单门

| 原 Gate | 合并后 | 职责 |
|---|---|---|
| Gate C（evidence_reconciliation） | Gate C Phase 1 | 确定性事实核实 + 回归重放 |
| Gate E（goal_satisfaction） | Gate C Phase 2 | LLM 目标判断（吸收 Phase 1 结果） |
| ~~Gate E~~ | — | **删除，合并进 Gate C** |

---

## 5. evidence ledger 在 Gate C 移除后的状态

Gate C 不再读 evidence ledger 后，evidence ledger 的消费者变为：

| 消费者 | 用途 | 改造后是否保留 |
|---|---|---|
| CompletionJudge（spawn 级） | ~~`collect_evidence_summary`~~ | ❌ 前置计划已移除（改为 handoff 事实核实） |
| Gate C（flow 级） | ~~`collect_evidence_summary` + `reverify_flow_evidence`~~ | ❌ 本计划移除 |
| SubagentCompletionDrainMiddleware | `collect_evidence_summary(session_key)` 检查 FAIL/stale/broken | ⚠️ **待评估**——是否也改为 handoff 核实 |
| _rollback.py | `read_flow_evidence(flow_id)` 读改过的文件 | ⚠️ 可改为从 handoff/trajectory 提取 |
| orphan_session_sweep / session_cleanup | `purge_orphans` / `purge_session` 清理 | 保留（清理逻辑，不影响验证） |

evidence ledger 的**写入方**（terminal/python_repl/wasm/文件编辑/stale 事件）仍保留——它们记录的是工具调用的事实日志，有审计价值。但**验证门不再依赖它做判定**——验证改为用 handoff + shadow git + trajectory + 回归重放。

---

## 6. 文件改动

### 修改

| 文件 | 改动 |
|---|---|
| `agent/tools/taskflow/tools/taskflow_finish.py` | `_evidence_reconciliation_gate` 重写为两阶段：Phase 1 确定性四项检查 + 回归重放；Phase 2 LLM 目标判断（吸收 Gate E 的 `_goal_satisfaction_gate` 逻辑）；移除 `collect_evidence_summary` 和 `reverify_flow_evidence` 调用；移除独立的 `_goal_satisfaction_gate` 函数 |
| `agent/tools/taskflow/evidence_collector.py` | 新增 flow 级聚合函数：`aggregate_flow_handoff(steps)` + `replay_verification_commands(success_steps, session_keys, project_root)` + `format_phase1_results()`（Phase 1 结果格式化为 Phase 2 LLM prompt 文本） |
| `agent/tools/pub_base/regression_gate.py` | `_safe_replay` 提取为可复用函数（命令来源改为 handoff/trajectory）；移除从 evidence ledger 读命令的逻辑；重放结果不再写回 evidence ledger |
| `config/features/agent_side/goal_gate.py` | **删除**——配置合并到 Gate C 配置（`GOAL_GATE["enabled"]` / `["min_steps"]` / `["max_result_chars"]` 迁移到 evidence_reconciliation 配置） |
| `config/features/agent_side/evidence_reconciliation.py`（或现有配置） | 吸收 `GOAL_GATE` 配置字段 |

### 删除

| 文件 | 理由 |
|---|---|
| `config/features/agent_side/goal_gate.py` | 配置合并到 Gate C |
| `agent/tools/taskflow/tools/taskflow_finish.py::_goal_satisfaction_gate` 函数 | 逻辑合并进 `_evidence_reconciliation_gate` Phase 2 |
| Gate E（goal_satisfaction）全部引用 | 代码、文档、wiki 中 Gate E 的引用更新为"Gate C Phase 2" |

### 不修改

| 文件 | 理由 |
|---|---|
| `evidence_ledger.py` | 仍被写入（工具调用记录）和清理服务使用；只是验证门不再读它 |
| `evidence_recorder.py` | 写入逻辑不变 |
| `spawn/handoff.py` | handoff 提取不变（前置计划已统一注入） |
| `shadow_git.py` | `dirty_paths()` 不变 |
| `server/service/trajectory_store.py` | `read()` API 不变 |
| `completion_judge.py` | 前置计划已覆盖（spawn 级四项检查） |

### 测试

| 文件 | 改动 |
|---|---|
| `tests/agent/tools/taskflow/test_taskflow_finish.py` | 重写 evidence_reconciliation_gate 测试：flow 级四项检查 + 回归重放 |
| `tests/agent/tools/taskflow/test_evidence_collector.py` | 新增 flow 级聚合 + 回归重放测试 |

---

## 7. 验证

```bash
# 1. 单元测试
uv run --no-sync pytest tests/agent/tools/taskflow/test_taskflow_finish.py -q -k "evidence_reconciliation"
uv run --no-sync pytest tests/agent/tools/taskflow/test_evidence_collector.py -q

# 2. 类型检查
uv run --no-sync basedpyright agent/tools/taskflow/tools/taskflow_finish.py agent/tools/taskflow/evidence_collector.py agent/tools/pub_base/regression_gate.py

# 3. evidence ledger 不再被 Gate C 读取
grep -n "collect_evidence_summary\|read_for_flow\|reverify_flow_evidence" agent/tools/taskflow/tools/taskflow_finish.py
# 预期：零结果

# 4. 手动验证
# a. flow 有 3 个 step，每个 step 的 handoff 声称改了不同文件 → 检查 1 聚合核实
# b. step B 改了 step A allowed_paths 中的文件 → 检查 3 标记越界
# c. 回归重放：step A 的 pytest 命令在当前工作区重跑 → 通过/失败
# d. handoff 声称改了 X.py 但 shadow git 没有 → 检查 1 ❌ 拒绝
```

---

## 8. 风险

| 风险 | 缓解 |
|---|---|
| handoff 缺失（子 agent 没写 JSON 块） | 前置计划要求所有 subagent 提交 handoff（system prompt 统一注入）；缺失时检查 1/2 跳过，只做检查 3/4 + 回归重放 |
| 回归重放命令来源遗漏（handoff 和 trajectory 都没记录某验证命令） | 取并集——handoff 声称的 + trajectory 实际记录的，双来源降低遗漏概率 |
| evidence ledger 的跨会话 stale 能力丢失 | 检查 4（flow 级预期外影响）部分覆盖——step B 改了 step A 的文件会被检测为预期外影响；回归重放提供最终确认（重跑 A 的验证） |
| SubagentCompletionDrainMiddleware 仍读 evidence ledger | 标记为"待评估"——后续可统一改为 handoff 核实，本计划不覆盖 |

---

## 9. 实施偏移修正（2026-12-09 实施后补录）

以下 3 处偏移在实施中发现，原始计划文本未覆盖。

### 偏移 7：Gate C 实际用 handoff + shadow git + trajectory，不读 evidence ledger

**计划原文**（§1.1 伪代码）：`collect_evidence_summary(flow_id=flow_id)` + `EvidenceLedger.read_for_flow(flow_id)`

**实际实施**：与 Plan 2 的方向一致——Gate C Phase 1 聚合全部 step 的 handoff + shadow git `dirty_paths` + trajectory store `_read_tool_calls`，运行四项检查函数（复用 `evidence_collector.py` 中的 `_verify_success_path_claims` / `_verify_evidence_chain` / `_verify_boundary` / `_verify_unexpected_impact`）。**不读 evidence ledger**。

**修正**：§1.1 的伪代码中 `collect_evidence_summary` / `EvidenceLedger.read_for_flow` / `reverify_flow_evidence` 调用全部删除，改为 handoff 聚合 + 四项检查。回归重放（§2）暂未实现——Phase 1 只做四项检查，Phase 2 做 LLM 目标判断。

### 偏移 8：`_EvidenceReconciliationOutcome.unavailable` 字段保留

**计划原文**：未提及此字段的去留

**实际实施**：`_EvidenceReconciliationOutcome` 的 `unavailable: str | None = None` 字段保留。caller（`taskflow_finish.py` L478-481）检查 `evidence_outcome.unavailable` 来决定是否记录 `state["evidence_unavailable"]`。删了会断 caller。在两阶段设计中该字段始终为 `None`（不读 evidence ledger，无"不可用"状态），但字段本身保留以兼容 caller。

**修正**：§3 的 `_EvidenceReconciliationOutcome` 定义保留 `unavailable` 字段。

### 偏移 9：`_goal_satisfaction_gate` 完全删除，`_GOAL_GATE_SYSTEM_PROMPT` 更新

**计划原文**（§4）：Gate E 删除，合并进 Gate C Phase 2

**实际实施**：
- `_goal_satisfaction_gate` 函数**完全删除**（不是保留为独立函数）
- `_goal_satisfaction_gate` 的调用点（`taskflow_finish.py` L488-490）**删除**
- `_GOAL_GATE_SYSTEM_PROMPT` 更新——增加 "You also see Phase 1 fact-check results — use them to ground your judgment."
- Phase 2 的 LLM prompt 注入 `format_verification_for_prompt(phase1_results)` 作为 "Fact-Check Results (Phase 1)" 区块

**修正**：§4 的描述正确，但需补充 `_GOAL_GATE_SYSTEM_PROMPT` 的更新内容和 Phase 2 prompt 中注入 Phase 1 结果的具体格式。
