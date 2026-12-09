# 计划：Gate 语义化命名 + Gate D 痕迹清理

- 建档日期：2026-12-07
- 状态：**待执行**
- 前置关系：本计划是以下三个计划的**前置计划**：
  - `计划_证据门纠正_主动对账_20261207.md`——引用 `evidence_reconciliation`（原 Gate C）等语义化名称
  - `计划_GateC改造_flow级CompletionJudge_20261207.md`——引用 `evidence_reconciliation` 并吸收 `goal_satisfaction`（原 Gate E）
  - 本计划中 Gate E 的命名 `goal_satisfaction` 保留但标注"将被 Gate C 吸收"
- 目标 1：将 Gate A-E 的无语义字母命名改为语义化名称
- 目标 2：Gate D（SisyphusVerifier）已删除，清除全部残留痕迹

---

## 0. 现状

### Gate 命名

当前 Gate 用字母 A-E 命名，无语义：

| 当前名 | 功能 | 问题 |
|---|---|---|
| Gate A | DAG 完整性检查 | "A" 不表达"完整性" |
| Gate B | 未解决步骤检查 | "B" 不表达"未解决" |
| Gate C | 证据检查 | "C" 不表达"证据" |
| Gate D | **已删除**（SisyphusVerifier） | 残留注释和文档引用 |
| Gate E | 目标满足判断 | "E" 不表达"目标" |

### Gate D 残留痕迹

| 位置 | 内容 | 类型 |
|---|---|---|
| `taskflow_finish.py:18` | "The old Gate D — SisyphusVerifier..." 注释 | 代码墓碑 |
| `taskflow_finish.py:492` | "Gates A-C" 引用（跳过 D） | 文档 |
| `wiki/long-running-tasks/gates/README.{md,zh,ko,ja}` | "A–E" 引用 | 文档 |
| `AGENTS/taskflow.md:5,8,92,105` | "gates A–E" / "Gate C" / "Gate E" | 文档 |
| `agent/middlewares/todo_continuation/core.py:152` | "Sisyphus contract" | prompt 注入 |
| `agent/tools/todolist/tools/__init__.py:46` | "Sisyphus" | prompt 注入 |
| `tests/workspace/test_prompt_builder_todos.py:213` | `assert "Sisyphus contract" in prompt` | 测试 |
| `wiki/long-running-tasks/todolist/enforcement/README.{md,zh,ko,ja}` | "E5: Sisyphus Completion Contract" | 文档 |
| `wiki/long-running-tasks/todolist/README.{md,ko}` | "E5: Sisyphus" 引用 | 文档 |

---

## 1. 语义化命名方案

| 旧名 | 新名 | 功能描述 |
|---|---|---|
| Gate A | **`dag_completeness`** | 每个 step 是 done 或 blocked，无 ready/dispatched |
| Gate B | **`unresolved_steps`** | blocked/failed/skipped/cancelled 步骤需要干预 |
| Gate C | **`evidence_reconciliation`** | handoff 声明 ↔ 实际文件/工具调用对账（纠正计划改造后） |
| ~~Gate D~~ | **删除** | SisyphusVerifier 已退役，清除痕迹 |
| Gate E | `goal_satisfaction` → **将被 Gate C 吸收** | 后续计划 `计划_GateC改造_flow级CompletionJudge` 合并 Gate E 进 Gate C Phase 2，合并后 Gate E 删除 |

### 命名使用位置

**代码内**：
- `taskflow_finish.py` 的模块 docstring、注释、行内注释
- 函数名：`_evidence_gate` → `_evidence_reconciliation_gate`，`_goal_gate` → `_goal_satisfaction_gate`
- 变量名：`_EvidenceGateOutcome` → `_EvidenceReconciliationOutcome`
- `_evidence_gate` 的 docstring

**文档**：
- `AGENTS/taskflow.md`
- `AGENTS/infra.md`（Gate E 引用）
- `wiki/long-running-tasks/gates/README.{md,zh,ko,ja}`
- `wiki/long-running-tasks/README.{md,zh,ko,ja}`（Gate A 引用）

---

## 2. Gate D 痕迹清理

### 2.1 代码清理

| 文件 | 行 | 当前内容 | 改为 |
|---|---|---|---|
| `taskflow_finish.py:18-23` | "The old Gate D — SisyphusVerifier..." 整段注释 | **删除** |
| `taskflow_finish.py:492` | "Gates A-C" | "the preceding gates"（不再引用字母序列） |
| `taskflow_resume.py:867` | "finish's Gate A" | "finish's dag_completeness gate" |

### 2.2 Sisyphus prompt 清理

| 文件 | 当前 | 改为 |
|---|---|---|
| `agent/middlewares/todo_continuation/core.py:152` | "Sisyphus contract" | "completion verification contract" |
| `agent/tools/todolist/tools/__init__.py:46` | "Sisyphus" | "completion verification" |
| `tests/workspace/test_prompt_builder_todos.py:213` | `assert "Sisyphus contract" in prompt` | `assert "completion verification contract" in prompt` |

### 2.3 文档清理

| 文件 | 当前 | 改为 |
|---|---|---|
| `wiki/long-running-tasks/todolist/enforcement/README.md` | "E5: Sisyphus Completion Contract" | "E5: Completion Verification Contract" |
| `wiki/long-running-tasks/todolist/enforcement/README.zh.md` | "E5: Sisyphus 完成契约" | "E5: 完成验证契约" |
| `wiki/long-running-tasks/todolist/enforcement/README.ko.md` | "E5: Sisyphus 완료 계약" | "E5: 완료 검증 계약" |
| `wiki/long-running-tasks/todolist/enforcement/README.ja.md` | "E5: Sisyphus 完了契約" | "E5: 完了検証契約" |
| `wiki/long-running-tasks/todolist/README.md` | "E5: Sisyphus doctrine" | "E5: Completion Verification Contract" |
| `wiki/long-running-tasks/todolist/README.ko.md` | "E5: Sisyphus 교리" | "E5: 완료 검증 계약" |
| `wiki/long-running-tasks/todolist/enforcement/README.{md,zh,ko,ja}` | "Completion Contract (Sisyphus)" | "Completion Verification Contract" |

### 2.4 文档中的 "A–E" 引用更新

所有 `Gate A` / `Gate B` / `Gate C` / `Gate E` / `A–E` 引用替换为语义化名称：

| 文件 | 当前 | 改为 |
|---|---|---|
| `taskflow_finish.py:5` | "Gate A — DAG completeness" | "dag_completeness — DAG 完整性" |
| `taskflow_finish.py:7` | "Gate B — a blocked step" | "unresolved_steps — 未解决步骤" |
| `taskflow_finish.py:8` | "Gate C — flow-scoped evidence" | "evidence_reconciliation — 证据对账" |
| `taskflow_finish.py:9` | "Gate E — the goal judge" | "goal_satisfaction — 目标满足判断" |
| `taskflow_finish.py:11-12` | "Gate E and..." / "Gate C's..." | "goal_satisfaction and..." / "evidence_reconciliation's..." |
| `taskflow_finish.py:47-48` | "Gate A..." / "Gate B's..." | "dag_completeness..." / "unresolved_steps'..." |
| `taskflow_finish.py:53` | "Gate E: does the flow's..." | "goal_satisfaction: does the flow's..." |
| `taskflow_finish.py:141` | "Gate C's verdict" | "evidence_reconciliation's verdict" |
| `taskflow_finish.py:402-403` | "Gate A..." / "Gate B..." | "dag_completeness..." / "unresolved_steps..." |
| `taskflow_finish.py:455` | "Gate B — an unresolved..." | "unresolved_steps — an unresolved..." |
| `taskflow_finish.py:481` | "Gate C — the flow's..." | "evidence_reconciliation — the flow's..." |
| `taskflow_finish.py:492` | "Gate E — the goal judge... Gates A-C" | "goal_satisfaction — the goal judge... the preceding gates" |
| `AGENTS/taskflow.md:5` | "finish gates A–E" | "finish gates: dag_completeness, unresolved_steps, evidence_reconciliation, goal_satisfaction" |
| `AGENTS/taskflow.md:8` | "Gate C's evidence READ" | "evidence_reconciliation's evidence READ" |
| `AGENTS/taskflow.md:92` | "gates A–C" | "the first three gates" |
| `AGENTS/taskflow.md:105` | "Gate E's goal judge" | "goal_satisfaction's goal judge" |
| `AGENTS/infra.md:1276` | "Gate E" | "goal_satisfaction" |
| `wiki/long-running-tasks/gates/README.{md,zh,ko,ja}` | "A–E" / "Gate A" / "Gate B" / "Gate C" / "Gate E" | 全部替换为语义化名称 |
| `wiki/long-running-tasks/README.{md,zh,ko,ja}` | "Gate A" | "dag_completeness" |

---

## 3. 文件改动清单

### 代码

| 文件 | 改动 |
|---|---|
| `agent/tools/taskflow/tools/taskflow_finish.py` | Gate A-E 注释/docstring → 语义化名称；删除 Gate D 墓碑注释（18-23 行）；函数名 `_evidence_gate` → `_evidence_reconciliation_gate`；`_goal_gate` → `_goal_satisfaction_gate`；`_EvidenceGateOutcome` → `_EvidenceReconciliationOutcome` |
| `agent/tools/taskflow/tools/taskflow_resume.py:867` | "Gate A" → "dag_completeness" |
| `agent/middlewares/todo_continuation/core.py:152` | "Sisyphus contract" → "completion verification contract" |
| `agent/tools/todolist/tools/__init__.py:46` | "Sisyphus" → "completion verification" |

### 测试

| 文件 | 改动 |
|---|---|
| `tests/workspace/test_prompt_builder_todos.py:213` | `"Sisyphus contract"` → `"completion verification contract"` |
| `tests/agent/tools/taskflow/test_taskflow_finish.py` | 函数名引用更新（`_evidence_gate` → `_evidence_reconciliation_gate` 等） |

### 文档

| 文件 | 改动 |
|---|---|
| `AGENTS/taskflow.md` | Gate A-E → 语义化名称 |
| `AGENTS/infra.md` | Gate E → goal_satisfaction |
| `wiki/long-running-tasks/gates/README.{md,zh,ko,ja}` | Gate A-E → 语义化名称；删除 Gate D 引用 |
| `wiki/long-running-tasks/README.{md,zh,ko,ja}` | Gate A → dag_completeness |
| `wiki/long-running-tasks/todolist/enforcement/README.{md,zh,ko,ja}` | Sisyphus → Completion Verification |
| `wiki/long-running-tasks/todolist/README.{md,ko}` | Sisyphus → Completion Verification |

---

## 4. 验证

```bash
# 1. Sisyphus 残留检查
grep -rn "Sisyphus\|sisyphus" "D:/selfProj/sherry_agent/" --include="*.py" --include="*.md" 2>/dev/null | grep -v __pycache__ | grep -v .venv
# 预期：零结果

# 2. Gate D 残留检查
grep -rn "Gate D\|Gate D—" "D:/selfProj/sherry_agent/" --include="*.py" --include="*.md" 2>/dev/null | grep -v __pycache__ | grep -v .venv
# 预期：零结果

# 3. 旧字母命名残留检查
grep -rn "Gate [A-E]\|gates A.E\|Gates A" "D:/selfProj/sherry_agent/" --include="*.py" --include="*.md" 2>/dev/null | grep -v __pycache__ | grep -v .venv
# 预期：零结果

# 4. 测试
uv run --no-sync pytest tests/workspace/test_prompt_builder_todos.py -q
uv run --no-sync pytest tests/agent/tools/taskflow/test_taskflow_finish.py -q

# 5. 文档门
uv run --no-sync python scripts/check_docs_parity.py
uv run --no-sync python scripts/check_doc_links.py

# 6. 类型检查（函数名变更后）
uv run --no-sync basedpyright agent/tools/taskflow/tools/taskflow_finish.py
```

---

## 5. 风险

| 风险 | 缓解 |
|---|---|
| 函数名变更导致 import 断裂 | grep 全部 `_evidence_gate` / `_goal_gate` / `_EvidenceGateOutcome` 的引用，逐个更新 |
| "Sisyphus" 在 prompt 中的替换影响 agent 行为 | 替换为 "completion verification contract"——语义等价，agent 理解不受影响 |
| wiki 四语言同步 | check_docs_parity.py 门保证四语言一致 |
| 测试断言文本变更 | 同步更新 test_prompt_builder_todos.py 的 assert 字符串 |
