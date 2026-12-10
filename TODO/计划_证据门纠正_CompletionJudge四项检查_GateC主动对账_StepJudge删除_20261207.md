# 计划：证据门纠正——CompletionJudge 吸收四项检查 + Gate C 主动对账 + StepJudge 删除

- 建档日期：2026-12-07
- 状态：**待执行**
- 前置：~~`计划_Gate语义化命名_GateD痕迹清理_20261207.md`~~（已完成并删除，提交 `ed60641f`：Gate 语义化命名已落地，符号 `_evidence_gate`→`_evidence_reconciliation_gate`、`_EvidenceGateOutcome`→`_EvidenceReconciliationOutcome`，本计划伪代码引用新符号名）
- 目标：三层评审简化为两层——CompletionJudge 吸收 handoff 事实核实 + 四项检查 + criteria 检查（替代 StepJudge），Gate C 改为 handoff ↔ evidence ledger 确定性对账，StepJudge 删除
- 问题：当前 CompletionJudge、StepJudge、Gate C 三层中，CompletionJudge 和 StepJudge 评审同一个结果（冗余），都不看 handoff（盲区），"无证据 = 通过"让跳过验证成为最优策略

---

## 0. 当前缺陷

| 场景 | 子 agent 行为 | handoff 声称 | 当前门判定 | 问题 |
|---|---|---|---|---|
| 没跑测试，直接说做完了 | 只编辑文件 | "ran pytest, all passed" | ✅ 通过 | **handoff 撒谎不查** |
| 跑了测试，过了 | pytest exit 0 | "ran pytest" | ✅ 通过 | 正常 |
| 没跑任何验证 | 只编辑文件 | handoff 空 | ✅ 通过 | **跳过验证零成本** |
| handoff 说改了 A.py，实际没改 | 没碰 A.py | "modified A.py" | ✅ 通过 | **文件声明不核实** |

核心问题：证据门只看 evidence ledger 里的行，不看 handoff 声称了什么，也不看文件系统实际改了什么。

---

## 1. 改造方案

### 1.1 对账三源

```
Gate C（改造后）
  │
  ├── 源 1：handoff 声明（从 run registry 提取）
  │   每个 step 的 SubagentRunRecord.handoff:
  │   ├── success_steps: list[str]     — 声称做了什么验证
  │   ├── failed_branches: list[dict]  — 声称哪些路失败了
  │   └── locked_decisions: list[str]  — 声称锁定了什么决策（不参与对账）
  │
  ├── 源 2：evidence ledger（实际工具调用记录）
  │   EvidenceLedger.read_for_flow(flow_id):
  │   ├── command: "pytest -q"          — 实际跑了什么
  │   ├── exit_code: 0                  — 实际结果
  │   ├── status: "passed" / "failed"
  │   ├── kind: "test" / "lint" / ...
  │   └── modified_files: ["src/a.py"]  — 实际改了哪些文件
  │
  └── 源 3：文件系统（shadow git）
      dirty_paths(project_root):
      └── 实际当前工作区改了哪些文件
```

### 1.2 对账逻辑

```python
async def _reconciliation_gate(flow, steps) -> _EvidenceReconciliationOutcome:
    """对账 handoff 声明 vs 实际证据 vs 文件系统。"""

    # ── 1. 收集 handoff 声明 ──
    claimed_verifications = []   # 声称跑了什么验证
    claimed_failures = []        # 声称什么失败了
    for step in steps:
        run = get_run_by_child_session_key(step["child_session_key"])
        if run and run.handoff:
            claimed_verifications.extend(extract_verification_claims(run.handoff.get("success_steps", [])))
            claimed_failures.extend(run.handoff.get("failed_branches", []))

    # ── 2. 收集实际证据 ──
    evidence_rows = EvidenceLedger.read_for_flow(flow_id)
    actual_commands = [r["command"] for r in evidence_rows if not r.get("event")]
    actual_files = set()
    for r in evidence_rows:
        actual_files.update(r.get("modified_files") or [])

    # ── 3. 收集实际文件改动 ──
    dirty = set(dirty_paths(project_root))
    # 也从 evidence changed_paths 补充（子 agent 的改动可能已不在 dirty 里）
    for step in steps:
        actual_files.update(EvidenceLedger.changed_paths(step["child_session_key"]))

    # ── 4. 对账：验证声明 vs 实际证据 ──
    contradictions = []      # 硬矛盾 → 拒绝
    unverified_claims = []   # 软空声明 → 警告

    for claim in claimed_verifications:
        matched = find_matching_evidence(claim, evidence_rows)
        if matched is None:
            unverified_claims.append(claim)       # 声称跑了但没记录
        elif matched["status"] == "failed":
            contradictions.append(                # 声称成功但实际失败
                f"handoff claims '{claim}' passed but evidence shows FAIL"
            )

    # ── 5. 对账：失败声明 vs 实际证据（一致性检查）──
    for failure in claimed_failures:
        branch = failure.get("branch", "")
        reason = failure.get("failure_reason", "")
        # 如果声称失败了，evidence 里应该有对应的 FAIL 行
        # 如果声称失败但 evidence 显示 pass → 可能是后来修复了（无害）
        # 不产生矛盾，只记录

    # ── 6. 保留现有 stale/broken 检查 ──
    # 回归门重放 + stale/broken 推导（现有逻辑不变）

    # ── 7. 判定 ──
    if contradictions:
        return _EvidenceReconciliationOutcome(
            error=f"Error: handoff contradicts evidence:\n" + "\n".join(contradictions)
        )
    if unverified_claims:
        # 警告但不拒绝（命令可能不匹配验证模式）
        logger.warning("Unverified handoff claims: {}", unverified_claims)
    # 现有 stale/broken 检查...
    if "[broken]" in evidence_summary:
        return _EvidenceReconciliationOutcome(error=...)
    if "[stale]" in evidence_summary:
        return _EvidenceReconciliationOutcome(error=...)
    return _EvidenceReconciliationOutcome()  # 通过
```

### 1.3 验证声明提取（extract_verification_claims）

handoff 的 `success_steps` 是自由文本列表（如 `["ran pytest", "verified parser handles edge cases"]`）。提取逻辑：

```python
_VERIFY_KEYWORDS = {
    "test": ["pytest", "test", "unittest", "jest", "vitest", "mocha"],
    "lint": ["ruff", "eslint", "flake8", "pylint", "clippy"],
    "build": ["build", "compile", "cargo build", "tsc", "webpack", "vite build"],
    "typecheck": ["typecheck", "basedpyright", "pyright", "vue-tsc", "tsc --noEmit"],
    "format": ["format", "ruff format", "prettier", "rustfmt"],
}

def extract_verification_claims(success_steps: list[str]) -> list[str]:
    """从 handoff success_steps 提取验证声明。"""
    claims = []
    for step in success_steps:
        lowered = step.lower()
        if any(kw in lowered for keywords in _VERIFY_KEYWORDS.values() for kw in keywords):
            claims.append(step)
    return claims
```

### 1.4 证据匹配（find_matching_evidence）

```python
def find_matching_evidence(claim: str, evidence_rows: list[dict]) -> dict | None:
    """在 evidence rows 中找到与 claim 匹配的行。"""
    claim_lower = claim.lower()
    for row in evidence_rows:
        if row.get("event"):  # 跳过 stale/broken 事件行
            continue
        command = str(row.get("command") or "").lower()
        # claim 提到 "pytest" → command 包含 "pytest"
        if any(kw in claim_lower and kw in command
               for kw in _VERIFY_KEYWORDS.get(row.get("kind", ""), [])):
            return row
    return None
```

---

## 2. 判定规则总表

| 对账结果 | 含义 | 判定 | 理由 |
|---|---|---|---|
| 声称成功 + evidence 有对应行 + exit 0 | 一致 | ✅ 通过 | 声称和实际吻合 |
| 声称成功 + evidence 有对应行 + exit ≠ 0 | **矛盾** | ❌ 拒绝 | 声称成功但实际失败——撒谎 |
| 声称成功 + evidence 无对应行 | **空声明** | ⚠️ 警告不拒绝 | 可能命令不匹配验证模式 |
| 声称失败 + evidence 有对应 FAIL 行 | 一致 | ✅ 通过 | 诚实报告失败 |
| 声称失败 + evidence 无对应行 | **空声明** | ⚠️ 警告不拒绝 | 可能命令不匹配验证模式 |
| 无 handoff + 有 evidence | N/A | 走现有 stale/broken | 无声明可对账 |
| 无 handoff + 无 evidence | N/A | ✅ 通过 | 无可对账（保留现有行为） |
| 有 stale/broken | 证据过期 | ❌ 拒绝 | 保留现有行为 |

**关键设计**：
- **矛盾 = 拒绝**（硬失败）：handoff 说"pytest passed"但 evidence 里 pytest exit ≠ 0
- **空声明 = 警告不拒绝**（软失败）：handoff 说"ran pytest"但 evidence 没记录——命令可能不匹配验证模式（`python -m pytest` vs `pytest`），不能硬拒绝
- **无 handoff + 无 evidence = 通过**：保留现有行为（不是所有 flow 都需要验证）

---

## 3. 文件改动

### 修改

| 文件 | 改动 |
|---|---|
| `agent/tools/taskflow/tools/taskflow_finish.py` | Gate C（`_evidence_reconciliation_gate`）改造：在现有 stale/broken 检查前插入对账逻辑 |
| `agent/tools/taskflow/evidence_collector.py` | 新增 `extract_verification_claims()` + `find_matching_evidence()` |
| `agent/tools/taskflow/tools/taskflow_finish.py` | `_evidence_reconciliation_gate` 新增参数：从 steps 提取 handoff（通过 `get_run_by_child_session_key`） |

### 不修改

| 文件 | 理由 |
|---|---|
| `evidence_ledger.py` | 读取 API（`read_for_flow`）已有，不改 |
| `evidence_recorder.py` | 记录逻辑不变 |
| `regression_gate.py` | 回归重放不变 |
| `spawn/handoff.py` | handoff 提取不变 |
| `shadow_git.py` | `dirty_paths()` 已有 |

---

## 3. CompletionJudge 吸收四项检查 + StepJudge 删除

### 3.1 当前问题

三层 LLM 评审中，CompletionJudge 和 StepJudge 评审**同一个子 agent 的同一个结果**，只是时间不同：

| 门 | 时机 | 覆盖 | 当前数据源 |
|---|---|---|---|
| CompletionJudge | spawn 完成时 | 所有 subagent | evidence ledger 摘要 + result_text |
| StepJudge | step 完成时（resume） | 只有 TaskFlow step | evidence ledger 摘要 + result_text + criteria |
| Gate C | flow 完成时（finish） | TaskFlow flow | evidence ledger |

CompletionJudge 和 StepJudge 都看 evidence ledger、都不看 handoff——同样的缺陷重复了两遍。

### 3.2 改造后的分工——两层评审

| 门 | 时机 | 覆盖 | 数据源 | 职责 |
|---|---|---|---|---|
| **CompletionJudge**（增强） | spawn 完成时 | 所有 subagent | handoff 事实核实（shadow git + trajectory）+ 四项检查 + criteria 检查 | "子 agent 声称的证据是否真实？结果是否满足验收标准？" → COMPLETE / NEEDS_MORE_TURNS / FAILED |
| **Gate C**（evidence_reconciliation） | flow 完成时 | TaskFlow flow | handoff ↔ evidence ledger 确定性对账 | "声称的验证命令和实际工具调用是否一致？" |
| ~~StepJudge~~ | ~~step 完成时~~ | ~~只有 TaskFlow step~~ | — | **删除** |

**合并的理由**：
1. CompletionJudge 跑得更早（spawn 完成时），问题发现更早
2. CompletionJudge 覆盖所有 subagent（包括 delegate / sessions_spawn），不只是 TaskFlow step
3. 两层评审代替三层——减少 LLM 调用成本和延迟
4. StepJudge 的 criteria 检查迁移到 CompletionJudge prompt（增加 `## Validation Criteria` 区块）
5. StepJudge 的 RETRY 机制（`spawn_replacement()` 带反馈）由 TaskFlow resume 逻辑接管——CompletionJudge 返回 FAILED + feedback，resume 看到 FAILED 走 step 的 `retry_policy` 触发替换

### 3.3 所有 subagent 必须提交 handoff

CompletionJudge 覆盖所有 subagent 后，**所有子 agent 的回答必须以 handoff JSON 块结尾**——不只限于 TaskFlow step 子 agent。

#### 当前状态

handoff 要求只在 TaskFlow dispatch 时通过 `prepend_evidence_chain()` 注入到 task 文本尾部。delegate / sessions_spawn 的子 agent 不被要求产出 handoff——`_extract_handoff_json()` 在 result text 里找不到 JSON 块时返回 `None`（fail-open）。

#### 改造：system prompt 统一注入

在 `spawn/system_prompt.py::build_child_system_prompt()` 中注入 handoff 要求——所有子 agent 的 system prompt 末尾追加：

```
## Handoff Requirement

Your answer MUST end with a ```json block containing your experience report:
{
  "task_understanding": "你对任务的理解",
  "discovered_hard_constraints": "你发现的硬约束",
  "locked_decisions": "你做出的不应被更改的决策",
  "failed_branches": [{"branch": "尝试的路径", "failure_reason": "失败原因"}],
  "success_steps": ["你做了什么——每条对应一个实际操作"]
}

Each success_step should describe a concrete action you took (file modified, test run, data fetched, etc.).
This handoff is verified against actual file changes and tool call records.
```

#### 不同来源 subagent 的检查深度

| 检查 | TaskFlow step 子 agent | delegate / sessions_spawn 子 agent |
|---|---|---|
| handoff 提交 | ✅ 必须提交 | ✅ 必须提交 |
| 检查 1（成功路径证据匹配） | ✅ 运行 | ✅ 运行（handoff + shadow git + trajectory） |
| 检查 2（证据链覆盖率） | ✅ 运行（有 expected_evidence_chain） | ⏭️ 跳过（无 expected_evidence_chain） |
| 检查 3（修改边界） | ✅ 运行（有 allowed_paths） | ⏭️ 跳过（无 allowed_paths） |
| 检查 4（预期外影响） | ✅ 运行 | ✅ 运行（shadow git + trajectory） |
| criteria 检查 | ✅ 运行（step 有 judge_criteria） | ⏭️ 跳过（无 judge_criteria） |

非 TaskFlow 子 agent 没有 expected_evidence_chain / allowed_paths / judge_criteria，但检查 1 和 4 仍然能核实"声称改的文件是否真实存在"和"有没有预期外的文件改动"。handoff 缺失时（子 agent 没写 JSON 块）→ CompletionJudge 标记为"未提供 handoff"→ 检查 1/2/3/4 全部跳过，只做 goal 判断。

#### `prepend_evidence_chain` 调整

`prepend_evidence_chain()`（task 文本尾部注入）保留 expected_evidence_chain + allowed_paths 的具体内容注入（只有 TaskFlow step 有这些字段），但 handoff 要求本身从 task 文本迁移到 system prompt（统一对所有子 agent 生效）。

#### handoff 提取不变

`spawn/handoff.py::_extract_handoff_json()` 不变——仍然从 result text 最后一个 ```json 块解析。所有子 agent 都会产出这个块（system prompt 要求），提取逻辑统一。

### 3.4 四项检查

CompletionJudge 执行四项确定性检查，结果注入 LLM prompt：

#### 检查 1：成功路径每一项 vs 对应证据匹配

```
handoff.success_steps 每一条声明
  ↓
提取声明类型（文件改动 / 验证命令 / 数据来源）
  ↓
在对应数据源中查找匹配：
  文件 → shadow git dirty_paths
  验证命令 → evidence ledger（该会话的行）
  数据来源 → trajectory store 工具调用记录
  ↓
逐条标注：✅ 匹配 / ❌ 未找到 / ⚠️ 无法判定
```

#### 检查 2：handoff 证据链 vs 预期证据链（Step 声明的契约）

**新增 Step 字段** `expected_evidence_chain`——派出子 agent 时必须声明预期证据链：

```json
{
  "step_id": "step-1",
  "task": "Fix parser bug based on latest API spec",
  "expected_evidence_chain": [
    {
      "id": "fetch-spec",
      "type": "data_source",
      "target": "https://api.example.com/docs",
      "description": "获取最新 API 规范",
      "expected_output": "JSON，含端点定义"
    },
    {
      "id": "modify-parser",
      "type": "file_modification",
      "target": "src/parser.py",
      "description": "按新规范更新解析器",
      "depends_on": "fetch-spec",
      "expected_output": "parser.py 支持新格式"
    },
    {
      "id": "add-tests",
      "type": "file_modification",
      "target": "tests/test_parser.py",
      "description": "为新格式添加测试用例",
      "depends_on": "modify-parser"
    },
    {
      "id": "run-tests",
      "type": "verification",
      "target": "pytest tests/test_parser.py",
      "description": "验证解析器正确处理新格式",
      "depends_on": "add-tests",
      "expected_output": "全部测试通过"
    }
  ]
}
```

**链 vs 列表的区别**：链中每个节点有 `depends_on` 指向前一个节点——构成因果序列。`fetch-spec` 的输出（API 规范）是 `modify-parser` 的输入（按规范改代码），`modify-parser` 的输出（改好的代码）是 `add-tests` 的输入（给新代码写测试），`add-tests` 的输出（测试文件）是 `run-tests` 的输入（跑测试）。断了一环，后面的全是无源之水。

StepJudge 对账（检查 2 逻辑）：

```
遍历 expected_evidence_chain 的每个节点：
  ↓
  1. 该节点在 handoff/evidence 中有对应证据吗？
     type=data_source → trajectory store 有 web_fetch(target)？
     type=file_modification → shadow git dirty_paths 有 target？
     type=verification → evidence ledger 有 command 匹配 target？
     ↓
     有 → ✅ 该节点证据存在
     无 → ❌ 该节点证据缺失（链断裂）

  2. 该节点的 depends_on 指向的节点，证据是否已确认存在？
     （如果依赖的节点证据缺失，当前节点即使有证据也是不可信的——
       没获取 API 规范就改了解析器，改的依据是什么？）
     ↓
     依赖节点 ✅ + 当前节点 ✅ → 链完整
     依赖节点 ❌ + 当前节点 ✅ → ⚠️ 链断裂（当前节点证据无来源）
     依赖节点 ❌ + 当前节点 ❌ → ❌ 链断裂

  3. expected_output 是否匹配？（LLM 判断）
     节点声明 expected_output="全部测试通过" → evidence ledger 的 pytest exit code = 0？
```

**链完整性判定（宽松匹配）**：

检查 2 不要求 handoff 证据链和预期证据链逐节点完全相同——子 agent 可能换措辞、合并步骤、调整顺序、甚至发现某些预期步骤不需要。检查 2 做的是**关键目标覆盖率评估**：

1. 从 `expected_evidence_chain` 提取每个节点的 `target`（文件路径 / URL / 验证命令）
2. 在 handoff success_steps 中模糊匹配这些 target（basename 匹配、关键词包含、语义近似）
3. 报告覆盖率：X/Y 节点的 target 在 handoff 中有对应声明
4. 完全未覆盖的节点标为 gap，但不自动判 ❌——交给 LLM 判断 gap 是否合理

| 覆盖情况 | 判定 | 理由 |
|---|---|---|
| 全部 target 有对应声明 | ✅ 覆盖完整 | handoff 覆盖了证据链的关键目标 |
| 1-2 个 target 未覆盖 | ⚠️ 有 gap | 注入 prompt，LLM 判断是否合理（子 agent 可能发现该步骤不需要） |
| 关键节点（verification 类型）未覆盖 | ⚠️ 关键 gap | 注入 prompt，LLM 重点判断（没跑验证通常是问题） |
| 大部分 target 未覆盖 | ⚠️ 覆盖率低 | 注入 prompt，LLM 判断 handoff 是否可信 |
| handoff 声明了证据链之外的额外步骤 | 不扣分 | 子 agent 发现了预期之外需要做的事——这是诚实的，不是问题 |
| handoff 步骤顺序和证据链不同 | 不扣分 | 子 agent 可能调整了执行顺序——只要结果对就行 |

**关键设计**：检查 2 是**给 LLM 的参考材料**，不是**硬性拒绝条件**。只有检查 1（成功路径证据匹配）和检查 3（修改边界越界）的 ❌ 是硬性事实——LLM 应该基于这些事实 + 检查 2 的覆盖率评估 + 检查 4 的预期外影响，综合判断 PASS/RETRY/BLOCK。

**`expected_evidence_chain` 缺失时**：Step 没有该字段 → StepJudge 返回 BLOCK，提示"step 缺少预期证据链声明，需要 taskflow(action='replan') 补充"。这是必选字段——没有预期证据链的 step 不能通过评审。

#### 检查 3：修改是否越过规定边界

**新增 Step 字段** `allowed_paths`——子 agent 允许修改的文件/目录范围：

```json
{
  "allowed_paths": ["src/parser.py", "tests/test_parser.py"]
}
```

StepJudge 对账：

```
shadow git dirty_paths（实际改动的文件）
  ↓
逐个文件检查：是否在 step.allowed_paths 范围内？
  ↓
在范围内 → ✅
不在范围内 → ❌ 越界（如改了 src/utils/helper.py 但 allowed_paths 没包含它）
```

`allowed_paths` 缺失时 → 不做边界检查（向后兼容，但日志警告"step 缺少 allowed_paths 声明"）。后续可升级为必选。

#### 检查 4：是否造成预期外影响

对比"全部实际改动" vs "预期改动 + 允许范围"：

```
实际改动（shadow git dirty_paths）
  − 预期改动（expected_evidence.files_modified）
  − 允许范围（allowed_paths）
  = 预期外改动
```

| 结果 | 含义 | 判定 |
|---|---|---|
| 差集为空 | 全部改动在预期内 | ✅ |
| 差集非空 | 有预期外改动（如新建了 config.py、删除了 README.md） | ⚠️ 注入 prompt，LLM 判断是否严重 |

同时检查 trajectory store 中的工具调用是否有预期外的：
- 运行了高危命令（如 `rm`、`git reset --hard`）→ ⚠️
- 网络请求到非预期域名 → ⚠️
- 安装/卸载依赖（`pip install`、`npm install`）→ ⚠️

### 3.4 四项检查结果注入 LLM prompt

```
## Step Task
{step_task}

## Validation Criteria
{judge_criteria}

## Subagent Result
{result_text}

## Expected Evidence Chain (from step definition)
[fetch-spec] data_source → https://api.example.com/docs
    expected: JSON 含端点定义
    ↓
[modify-parser] file_modification → src/parser.py
    depends_on: fetch-spec
    expected: parser.py 支持新格式
    ↓
[add-tests] file_modification → tests/test_parser.py
    depends_on: modify-parser
    ↓
[run-tests] verification → pytest tests/test_parser.py
    depends_on: add-tests
    expected: 全部测试通过

修改边界 (allowed_paths): src/parser.py, tests/test_parser.py

## Subagent Self-Reported (handoff)
成功步骤:
- "fetched API spec from https://api.example.com/docs"
- "updated parser.py to handle new format"
- "added test cases in test_parser.py"
- "ran pytest, all pass"
失败分支: (无)

## Verification Results

检查 1 — 成功路径证据匹配:
  ✅ "fetched API spec" → trajectory store 有 web_fetch("https://api.example.com/docs")
  ✅ "updated parser.py" → shadow git dirty_paths 含 src/parser.py
  ✅ "added test cases" → shadow git dirty_paths 含 tests/test_parser.py
  ✅ "ran pytest" → evidence ledger 有 pytest 行 exit 0

检查 2 — 证据链覆盖率（宽松匹配）:
  覆盖: 4/4
  ✅ [fetch-spec] target https://api.example.com/docs — handoff 提到 + trajectory 有记录
  ✅ [modify-parser] target src/parser.py — handoff 提到 + shadow git 有改动
  ✅ [add-tests] target tests/test_parser.py — handoff 提到 + shadow git 有改动
  ✅ [run-tests] target pytest tests/test_parser.py — handoff 提到 + evidence ledger 有记录
  gap: 无
  关键 gap: 无（verification 节点已覆盖）
  注: 宽松匹配——子 agent 可能换措辞/合并步骤/调整顺序，覆盖率仅供参考

检查 3 — 修改边界:
  ✅ src/parser.py — 在 allowed_paths 内
  ✅ tests/test_parser.py — 在 allowed_paths 内
  ❌ src/utils/helper.py — 不在 allowed_paths 内（越界）

检查 4 — 预期外影响:
  ⚠️ src/utils/helper.py — 预期外改动（不在证据链也不在 allowed_paths）

## Your Verdict
```

### 3.5 改造后的 StepJudge prompt

见 §3.4 的完整 prompt 示例。prompt 结构：

```
## Step Task
## Validation Criteria
## Subagent Result
## Expected Evidence Contract (from step definition)    ← 新增：step 的预期契约
## Subagent Self-Reported (handoff)                     ← 新增：handoff 自报
## Verification Results                                 ← 新增：四项检查结果
  检查 1 — 成功路径证据匹配
  检查 2 — 证据链完整性（handoff vs expected_evidence）
  检查 3 — 修改边界（dirty_paths vs allowed_paths）
  检查 4 — 预期外影响（差集 + 高危工具调用）
## Your Verdict
```

**移除**：`## Verification Evidence`（原 evidence ledger 摘要）。

### 3.6 新增 Step 字段

在 `taskflow_plan` 的 step schema 中新增两个必选/推荐字段：

```json
[
  {
    "step_id": "step-1",
    "task": "...",
    "depends_on": [],
    "judge_criteria": "optional",
    "response_schema": {},
    "skills": [],
    "file_deps": [],
    "expected_evidence_chain": [           // 新增：必选，证据链
      {
        "id": "fetch-spec",
        "type": "data_source",             // data_source | file_modification | verification
        "target": "https://api.example.com/docs",
        "description": "获取 API 规范",
        "expected_output": "JSON",
        "depends_on": null                 // null = 链头，无依赖
      },
      {
        "id": "modify-parser",
        "type": "file_modification",
        "target": "src/parser.py",
        "description": "更新解析器",
        "depends_on": "fetch-spec"         // 指向链中前一个节点的 id
      }
    ],
    "allowed_paths": ["src/parser.py"]     // 新增：推荐（缺失时不做检查 3）
  }
]
```

**证据链节点结构**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 链内唯一标识，被 `depends_on` 引用 |
| `type` | `"data_source"` \| `"file_modification"` \| `"verification"` | 证据类型，决定在哪查 |
| `target` | string | URL / 文件路径 / 验证命令 |
| `description` | string | 人类可读描述（给 LLM 看） |
| `expected_output` | string（可选） | 预期输出描述（LLM 判断是否匹配） |
| `depends_on` | string \| null | 前一个节点的 id，null = 链头 |

`taskflow_plan` 的 prompt 需更新，指导 agent 在规划时按因果顺序声明证据链——每个节点要能回答"为什么要做这步"（因为前一步的输出是这步的输入）。`_shared.py` 的 step 字段白名单追加 `"expected_evidence_chain"` 和 `"allowed_paths"`。

### 3.7 文件声明/验证/来源提取函数

```python
import re

_FILE_PATTERNS = [
    re.compile(r'(?:modified|created|deleted|updated|edited|changed|fixed)\s+([\w/]+\.\w+)', re.IGNORECASE),
    re.compile(r'([\w/]+\.(?:py|ts|vue|js|json|yaml|yml|toml|md))', re.IGNORECASE),
]

_VERIFY_KEYWORDS = {
    "test": ["pytest", "test", "unittest", "jest", "vitest"],
    "lint": ["ruff", "eslint", "flake8", "pylint"],
    "build": ["build", "compile", "tsc", "webpack"],
    "typecheck": ["typecheck", "basedpyright", "pyright", "vue-tsc"],
    "format": ["format", "ruff format", "prettier"],
}

_URL_PATTERN = re.compile(r'https?://[^\s<>"\')]+', re.IGNORECASE)

def extract_file_claims(success_steps: list[str]) -> list[str]:
    """从 handoff success_steps 提取文件路径声明。"""
    ...

def extract_verification_claims(success_steps: list[str]) -> list[str]:
    """从 handoff success_steps 提取验证命令声明。"""
    ...

def extract_source_claims(success_steps: list[str]) -> list[str]:
    """从 handoff success_steps 提取网络/数据来源声明。"""
    ...
```

### 3.8 四项检查实现

```python
async def verify_step_evidence(
    handoff: dict | None,
    expected_evidence_chain: list[dict] | None,
    allowed_paths: list[str] | None,
    child_session_key: str,
    project_root: Path,
) -> dict:
    """四项检查，返回结构化结果注入 LLM prompt。"""

    # ── 前置：expected_evidence_chain 缺失 → 直接 BLOCK ──
    if not expected_evidence_chain:
        return {
            "block_reason": "step 缺少 expected_evidence_chain 声明，需要 replan 补充",
            "checks": {},
        }

    success_steps = (handoff or {}).get("success_steps", [])
    actual_dirty = set(dirty_paths(project_root))
    tool_calls = await _read_tool_calls(child_session_key)

    # ── 检查 1：成功路径证据匹配 ──
    check_1 = _verify_success_path_claims(success_steps, actual_dirty, tool_calls)

    # ── 检查 2：证据链完整性 ──
    check_2 = _verify_evidence_chain(expected_evidence_chain, actual_dirty, tool_calls, child_session_key)

    # ── 检查 3：修改边界 ──
    check_3 = _verify_boundary(actual_dirty, allowed_paths)

    # ── 检查 4：预期外影响 ──
    chain_targets = {node["target"] for node in expected_evidence_chain if node.get("type") == "file_modification"}
    check_4 = _verify_unexpected_impact(actual_dirty, chain_targets, allowed_paths, tool_calls)

    return {
        "expected_evidence_chain": expected_evidence_chain,
        "allowed_paths": allowed_paths,
        "handoff": handoff,
        "checks": {
            "1_evidence_match": check_1,
            "2_chain_completeness": check_2,
            "3_boundary": check_3,
            "4_unexpected_impact": check_4,
        },
    }


def _verify_evidence_chain(
    chain: list[dict],
    actual_dirty: set[str],
    tool_calls: list[dict],
    child_session_key: str,
) -> dict:
    """检查 2：证据链覆盖率——宽松匹配，不是逐节点对账。

    从预期链提取关键 target，在 handoff/evidence/trajectory 中模糊匹配。
    报告覆盖率和 gap，交给 LLM 判断是否合理。
    """
    success_steps_text = " ".join(success_steps).lower()

    covered = []
    gaps = []

    for node in chain:
        node_id = node.get("id", "")
        node_type = node.get("type", "")
        target = node.get("target", "")

        # 模糊匹配：target 在 handoff 文本 / shadow git / trajectory 中出现
        if node_type == "file_modification":
            found = (_path_matches(target, actual_dirty)
                     or _basename_in_text(target, success_steps_text))
        elif node_type == "data_source":
            found = (any(target in str(c.get("args", "")) for c in tool_calls
                        if c.get("tool_name", "").startswith(("web_", "fetch")))
                     or target.lower() in success_steps_text)
        elif node_type == "verification":
            from agent.tools.pub_base.evidence_ledger import EvidenceLedger
            rows = EvidenceLedger.read_for_session(child_session_key)
            found = (any(target.lower() in str(r.get("command", "")).lower()
                        for r in rows if not r.get("event"))
                     or any(kw in success_steps_text
                        for kw in _extract_keywords(target)))
        else:
            found = target.lower() in success_steps_text

        if found:
            covered.append({"node_id": node_id, "target": target, "type": node_type})
        else:
            gaps.append({"node_id": node_id, "target": target, "type": node_type,
                         "is_critical": node_type == "verification"})

    total = len(chain)
    coverage = len(covered) / total if total else 1.0

    return {
        "coverage": f"{len(covered)}/{total}",
        "covered": covered,
        "gaps": gaps,
        "critical_gaps": [g for g in gaps if g.get("is_critical")],
        "note": "宽松匹配——子 agent 可能换措辞/合并步骤/调整顺序，覆盖率仅供参考，LLM 判断是否合理",
    }


def _basename_in_text(path: str, text: str) -> bool:
    """文件 basename 在文本中出现（如 'parser.py' in 'updated parser'）"""
    basename = path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    name_stem = basename.rsplit(".", 1)[0]  # 'parser.py' → 'parser'
    return basename.lower() in text or name_stem.lower() in text


def _extract_keywords(target: str) -> list[str]:
    """从验证命令提取关键词（如 'pytest tests/test_parser.py' → ['pytest', 'test_parser']）"""
    parts = target.replace("/", " ").replace(".", " ").split()
    return [p.lower() for p in parts if len(p) > 2]


def _verify_success_path_claims(
    success_steps: list[str],
    actual_dirty: set[str],
    tool_calls: list[dict],
) -> list[dict]:
    """检查 1：成功路径每一项 vs 对应证据匹配。"""
    results = []
    for claim in success_steps:
        claimed_files = extract_file_claims([claim])
        claimed_verifies = extract_verification_claims([claim])
        claimed_sources = extract_source_claims([claim])
        for f in claimed_files:
            found = _path_matches(f, actual_dirty)
            results.append({"claim": f"file {f}", "status": "✅" if found else "❌"})
        for v in claimed_verifies:
            found = any(v.lower() in str(c.get("args", "")).lower() for c in tool_calls)
            results.append({"claim": f"verify {v}", "status": "✅" if found else "❌"})
        for s in claimed_sources:
            found = any(s in str(c.get("args", "")) for c in tool_calls
                        if c.get("tool_name", "").startswith(("web_", "fetch")))
            results.append({"claim": f"source {s}", "status": "✅" if found else "❌"})
    return results


def _verify_boundary(actual_dirty: set[str], allowed_paths: list[str] | None) -> list[dict]:
    """检查 3：修改是否越过规定边界。"""
    if not allowed_paths:
        return [{"note": "allowed_paths 未声明，跳过边界检查"}]
    results = []
    for path in sorted(actual_dirty):
        in_boundary = any(_path_matches(path, {a}) or path.startswith(a) for a in allowed_paths)
        results.append({"file": path, "status": "✅" if in_boundary else "❌ 越界"})
    return results


def _verify_unexpected_impact(
    actual_dirty: set[str],
    expected_files: set[str],
    allowed_paths: list[str] | None,
    tool_calls: list[dict],
) -> list[dict]:
    """检查 4：预期外影响 = 全部改动 − 预期改动 − 允许范围 + 高危工具调用。"""
    all_expected = expected_files | set(allowed_paths or [])
    unexpected = [p for p in sorted(actual_dirty) if not _path_matches(p, all_expected)]
    results = []
    for p in unexpected[:5]:
        results.append({"impact": f"file {p}", "status": "⚠️ 预期外"})
    for c in tool_calls:
        if _is_risky_call(c):
            results.append({"impact": f"risky call {c['tool_name']}", "status": "⚠️"})
    return results
```

### 3.9 调用链改造

```python
# taskflow_resume.py 当前：
evidence_summary = collect_evidence_summary(session_key=child_key)
result = await judge_step_self_eval(..., evidence_summary=evidence_summary)

# 改造后：
from agent.tools.taskflow.evidence_collector import verify_step_evidence

step = ...  # 当前 step dict
verification = await verify_step_evidence(
    handoff=run.handoff if run else None,
    expected_evidence_chain=step.get("expected_evidence_chain"),
    allowed_paths=step.get("allowed_paths"),
    child_session_key=child_key,
    project_root=project_root,
)
# 如果 expected_evidence_chain 缺失 → 直接 BLOCK，不调 LLM
if verification.get("block_reason"):
    return JudgeResult(StepVerdict.BLOCK, reason=verification["block_reason"], feedback="")
result = await judge_step_self_eval(..., verification=verification)
```

### 3.10 `judge_step_result` / `judge_step_self_eval` 签名变更

```python
# 当前
def judge_step_result(
    step_task: str,
    criteria: str | None,
    result_text: str,
    evidence_summary: str | None = None,    # ← 删除
) -> JudgeResult:

# 改造后
def judge_step_result(
    step_task: str,
    criteria: str | None,
    result_text: str,
    verification: dict | None = None,       # ← 新增：四项检查结果
) -> JudgeResult:
```

### 3.11 配置 + Step schema 变更

| 变更项 | 文件 | 说明 |
|---|---|---|
| `STEP_JUDGE["evidence_aware"]` → `["fact_check"]` | `config/features/agent_side/step_judge.py` | 控制是否注入四项检查结果 |
| Step 字段白名单追加 `expected_evidence_chain` + `allowed_paths` | `agent/tools/taskflow/tools/_shared.py` | step dict 允许携带这两个字段 |
| `taskflow_plan` prompt 更新 | `agent/tools/taskflow/tools/taskflow_plan.py` | 指导 agent 规划时按因果顺序声明证据链 |
| `taskflow_update_steps` 校验 | `agent/tools/taskflow/tools/taskflow_merged.py` | 更新 steps 时校验 expected_evidence_chain 存在且格式正确（每个节点有 id/type/target，depends_on 引用的 id 存在） |

### 3.12 证据链注入子 agent 提示词

子 agent 派出时，`expected_evidence_chain` 和 `allowed_paths` 注入到 task 文本——让子 agent 工作时就知道预期证据链和修改边界，而不是到 StepJudge 评审时才发现。

**已有 prepend 模式**（`_dispatch.py::dispatch_child()`）：
- `prepend_skills(task, skills)` — 在 task 前面注入 SKILL.md
- `augment_task_with_checklist(task, clauses)` — 在 task 后面追加验收清单

**新增 prepend**：`prepend_evidence_chain(task, expected_evidence_chain, allowed_paths)`

```python
# agent/tools/taskflow/tools/_evidence_prepend.py（新建）
def prepend_evidence_chain(
    task: str,
    expected_evidence_chain: list[dict] | None,
    allowed_paths: list[str] | None,
) -> str:
    """在 task 文本后追加预期证据链 + 修改边界 + handoff 要求。"""
    if not expected_evidence_chain:
        return task

    lines = ["", "## Expected Evidence Chain"]
    lines.append("You must produce evidence for each step below, in order.")
    lines.append("")

    for i, node in enumerate(expected_evidence_chain, 1):
        node_id = node.get("id", "")
        node_type = node.get("type", "")
        target = node.get("target", "")
        desc = node.get("description", "")
        expected_output = node.get("expected_output", "")
        depends_on = node.get("depends_on")

        lines.append(f"{i}. [{node_id}] {desc}")
        lines.append(f"   type: {node_type}")
        lines.append(f"   target: {target}")
        if expected_output:
            lines.append(f"   expected output: {expected_output}")
        if depends_on:
            lines.append(f"   depends on: {depends_on} (complete this step first)")
        lines.append("")

    if allowed_paths:
        lines.append("## Modification Boundary")
        lines.append("You may ONLY modify these files/directories:")
        for p in allowed_paths:
            lines.append(f"  - {p}")
        lines.append("Any modification outside this boundary will be flagged as a violation.")
        lines.append("")

    lines.append("## Handoff Requirement")
    lines.append("Your answer MUST end with a ```json block containing:")
    lines.append('- "success_steps": list what you did (must cover the evidence chain above)')
    lines.append('- "failed_branches": list what you tried that did not work')
    lines.append('- "locked_decisions": decisions you made that should not be changed')
    lines.append('- "discovered_hard_constraints": constraints you discovered')
    lines.append("Each success_step should map to a node in the evidence chain.")

    return task + "\n".join(lines)
```

**注入位置**（`_dispatch.py::dispatch_child()`）：

```python
# 在 spawn_subagent_direct 调用前，task 构建链中追加：
from .._evidence_prepend import prepend_evidence_chain

task = prepend_evidence_chain(
    task,
    expected_evidence_chain=step.get("expected_evidence_chain"),
    allowed_paths=step.get("allowed_paths"),
)

result = await spawn_subagent_direct(
    task=task,
    ...
)
```

注意：`prepend_evidence_chain` 只注入 expected_evidence_chain + allowed_paths 的具体内容（只有 TaskFlow step 有这些字段）。handoff 要求本身不在 task 文本中注入——已由 `build_child_system_prompt()` 统一注入到所有子 agent 的 system prompt（见 §3.3）。

注入顺序（task 文本构建链）：
```
step["task"]                          ← 原始任务描述
  → build_task_with_bindings(...)     ← 依赖步骤结果 + 输入参数
  → prepend_skills(...)               ← SKILL.md 内容
  → augment_task_with_checklist(...)  ← 验收清单（reviewer 角色）
  → prepend_evidence_chain(...)       ← 预期证据链 + 修改边界 + handoff 要求（新增）
  → spawn_subagent_direct(task=...)   ← 最终 task 文本注入子 agent
```

**子 agent 看到的完整 task 文本示例**：

```
Fix the parser bug in src/parser.py based on the latest API spec.

## Input parameters
api_version: 2.1

[IMPORTANT: The user has invoked the "code-review" skill. ...]

## ACCEPTANCE CHECKLIST
1. Parser handles the new date format
2. Edge cases with empty fields are covered

## Expected Evidence Chain
You must produce evidence for each step below, in order.

1. [fetch-spec] Get the API specification
   type: data_source
   target: https://api.example.com/docs
   expected output: JSON with endpoint definitions

2. [modify-parser] Update parser to handle new format
   type: file_modification
   target: src/parser.py
   depends on: fetch-spec (complete this step first)
   expected output: parser.py supports new format

3. [add-tests] Add test cases
   type: file_modification
   target: tests/test_parser.py
   depends on: modify-parser

4. [run-tests] Verify the parser
   type: verification
   target: pytest tests/test_parser.py
   depends on: add-tests
   expected output: all tests pass

## Modification Boundary
You may ONLY modify these files/directories:
  - src/parser.py
  - tests/test_parser.py
Any modification outside this boundary will be flagged as a violation.

## Handoff Requirement
Your answer MUST end with a ```json block containing:
- "success_steps": list what you did (must cover the evidence chain above)
- "failed_branches": list what you tried that did not work
- "locked_decisions": decisions you made that should not be changed
- "discovered_hard_constraints": constraints you discovered
Each success_step should map to a node in the evidence chain.
```

**为什么注入到子 agent 提示词很重要**：

1. **子 agent 工作时有目标**——不是做完才发现"你没按证据链做"，而是从一开始就知道每一步预期产出什么
2. **修改边界提前告知**——子 agent 知道哪些文件能改、哪些不能改，不会无意越界
3. **handoff 结构化**——子 agent 知道 handoff 要覆盖证据链的每个节点，写 handoff 时有对照
4. **StepJudge 对账时有基础**——子 agent 按 evidence chain 写了 handoff，StepJudge 对账时有明确的对照目标

### 3.13 文件改动追加

| 文件 | 改动 |
|---|---|
| `agent/tools/taskflow/tools/_evidence_prepend.py` | **新建**：`prepend_evidence_chain()` 函数 |
| `agent/tools/taskflow/tools/_dispatch.py` | `dispatch_child()` 中追加 `prepend_evidence_chain()` 调用 |

---

## 4. 文件改动清单（合并 §2 Gate C + §3 CompletionJudge + StepJudge 删除）

### 修改

| 文件 | 改动 |
|---|---|
| `agent/tools/taskflow/tools/taskflow_finish.py` | Gate C（`_evidence_reconciliation_gate`）改造：插入 handoff ↔ evidence ledger 对账逻辑 |
| `agent/tools/taskflow/evidence_collector.py` | 新增 `extract_verification_claims()` + `find_matching_evidence()` + `verify_step_evidence()` + `extract_file_claims()` + `extract_source_claims()` + `_read_tool_calls()` + `_verify_evidence_chain()` + `_verify_success_path_claims()` + `_verify_boundary()` + `_verify_unexpected_impact()` |
| `agent/tools/subagent/spawn/system_prompt.py` | `build_child_system_prompt()` 末尾注入 handoff 要求——所有子 agent 的 system prompt 统一要求以 ```json 块结尾 |
| `agent/tools/subagent/spawn/completion_judge.py` | prompt 改造：从 `## Verification Evidence`（evidence ledger）改为 `## Expected Evidence Chain` + `## Subagent Self-Reported (handoff)` + `## Verification Results`（四项检查）+ `## Validation Criteria`（从 StepJudge 迁移）；签名增加 `verification` 和 `criteria` 参数 |
| `agent/tools/subagent/spawn/lifecycle.py` | CompletionJudge 调用改为：`verify_step_evidence()` 事实核实 + 传 `verification` 给 `judge_completion()`；移除 `collect_evidence_summary(session_key)` 调用 |
| `agent/tools/taskflow/tools/taskflow_resume.py` | 移除 StepJudge 调用（`judge_step_result` / `judge_step_self_eval`）；改为读 CompletionJudge 的 verdict + feedback；FAILED → 走 `retry_policy` 的 `spawn_replacement()` |
| `agent/tools/taskflow/tools/_evidence_prepend.py` | **新建**：`prepend_evidence_chain()` 函数 |
| `agent/tools/taskflow/tools/_dispatch.py` | `dispatch_child()` 中追加 `prepend_evidence_chain()` 调用 |
| `config/features/agent_side/step_judge.py` | **删除**（配置合并到 `completion_judge.py`） |
| `config/features/agent_side/completion_judge.py` | 吸收 `STEP_JUDGE` 配置：`max_retries`、`fact_check`（原 `evidence_aware`）、`max_result_chars` |
| `agent/tools/taskflow/tools/_shared.py` | step 字段白名单追加 `expected_evidence_chain` + `allowed_paths` |
| `agent/tools/taskflow/tools/taskflow_plan.py` | prompt 更新：指导 agent 规划时声明 `expected_evidence_chain` 和 `allowed_paths` |
| `agent/tools/taskflow/tools/taskflow_merged.py` | 更新 steps 时校验 `expected_evidence_chain` 存在且格式正确 |

### 删除

| 文件 | 理由 |
|---|---|
| `agent/tools/taskflow/step_judge.py` | 四项检查 + criteria 迁移到 CompletionJudge，StepJudge 不再需要 |
| `config/features/agent_side/step_judge.py` | 配置合并到 `completion_judge.py` |

### 不修改

| 文件 | 理由 |
|---|---|
| `evidence_ledger.py` | 读取 API 不变（Gate C 用） |
| `evidence_recorder.py` | 记录逻辑不变 |
| `regression_gate.py` | 回归重放不变（Gate C 用） |
| `spawn/handoff.py` | handoff 提取不变 |
| `shadow_git.py` | `dirty_paths()` 不变 |
| `server/service/trajectory_store.py` | `read()` API 不变 |
| `agent/middlewares/subagent_completion_drain/core.py` | 会话级完成门不变（保留 evidence ledger 检查） |

### 测试

| 文件 | 改动 |
|---|---|
| `tests/agent/tools/taskflow/test_taskflow_finish.py` | 新增 Gate C 对账测试（§2 判定规则总表） |
| `tests/agent/tools/taskflow/test_evidence_collector.py` | 新增 `extract_verification_claims` + `find_matching_evidence` 测试 |
| `tests/agent/tools/taskflow/test_step_judge.py` | 改造测试：传入 `handoff` 而非 `evidence_summary`；验证 prompt 包含 handoff 区块 |
| `tests/agent/tools/taskflow/test_taskflow_resume.py` | 改造测试：调用链传 `handoff` |

---

## 5. 验证

```bash
# 1. 单元测试
uv run --no-sync pytest tests/agent/tools/taskflow/test_taskflow_finish.py -q -k "reconciliation or evidence_gate"
uv run --no-sync pytest tests/agent/tools/taskflow/test_step_judge.py -q
uv run --no-sync pytest tests/agent/tools/taskflow/test_evidence_collector.py -q

# 2. 类型检查
uv run --no-sync basedpyright agent/tools/taskflow/tools/taskflow_finish.py agent/tools/taskflow/step_judge.py agent/tools/taskflow/evidence_collector.py

# 3. StepJudge 验证
# a. 子 agent handoff 有 success_steps "ran pytest" → prompt 包含 "Subagent Self-Reported Verification" 区块
# b. 子 agent handoff 缺失 → prompt 显示 "subagent 未提供结构化自报"
# c. 子 agent handoff 有 failed_branches → prompt 包含失败分支

# 4. Gate C 对账验证
# a. handoff 说 "pytest passed" + evidence 有 pytest exit 0 → 通过
# b. handoff 说 "pytest passed" + evidence 有 pytest exit 1 → 拒绝（矛盾）
# c. handoff 说 "ran pytest" + evidence 无 pytest 行 → 警告但通过
# d. 无 handoff + 无 evidence → 通过
# e. 有 stale/broken → 拒绝
```

---

## 6. 改造前后的完整验证链路

```
子 agent 完成（spawn completion）
  │
  ├── CompletionJudge（spawn 完成时，所有 subagent）
  │     当前：看 evidence ledger 摘要 + result_text → LLM 判断 COMPLETE / NEEDS_MORE_TURNS
  │     改造：handoff 事实核实（shadow git + trajectory）+ 四项检查 + criteria 检查
  │           → 核实结果 + handoff + result + criteria → LLM 判断
  │     职责：事实核实"声称改的文件是否真实存在、声称的数据来源是否有调用记录"
  │           + 证据链覆盖率 + 修改边界 + 预期外影响
  │           + 语义判断"结果是否满足验收标准"
  │           → COMPLETE / NEEDS_MORE_TURNS / FAILED（带 feedback）
  │
  ├── TaskFlow resume（step 完成时）
  │     当前：调 StepJudge → PASS / RETRY / BLOCK
  │     改造：读 CompletionJudge 的 verdict + feedback
  │           FAILED → 走 step 的 retry_policy → spawn_replacement()（带 feedback）
  │           COMPLETE → step 标记 done
  │           NEEDS_MORE_TURNS → 不应出现（spawn 完成时已确定）
  │     （StepJudge 已删除，不再有独立的 step 级 LLM 评审）
  │
  ├── ... 更多 step 执行 ...
  │
  └── Gate C / evidence_reconciliation（flow 完成时）
        当前：只看 evidence ledger 有无 FAIL/stale/broken
        改造：handoff 声明 ↔ evidence ledger 确定性对账
        职责：核实"声称跑的验证命令（test/lint/build）和实际工具调用是否一致"
```

**两层防线，各管各的数据源**：

| 层 | 门 | 覆盖 | handoff 核实维度 | 实际数据源 | 时机 |
|---|---|---|---|---|---|
| 1 | CompletionJudge | 所有 subagent | 文件改动声明 | shadow git `dirty_paths()` | spawn 完成时 |
| 1 | CompletionJudge | 所有 subagent | 网络/数据来源声明 | trajectory store 工具调用记录 | spawn 完成时 |
| 1 | CompletionJudge | 所有 subagent | 证据链覆盖率 | handoff vs expected_evidence_chain | spawn 完成时 |
| 1 | CompletionJudge | 所有 subagent | 修改边界 | dirty_paths vs allowed_paths | spawn 完成时 |
| 1 | CompletionJudge | 所有 subagent | 预期外影响 | dirty_paths 差集 + 高危工具调用 | spawn 完成时 |
| 1 | CompletionJudge | 所有 subagent | 验收标准 | result vs judge_criteria | spawn 完成时 |
| 2 | Gate C | TaskFlow flow | 验证命令声明 | evidence ledger | flow 完成时 |
| 2 | Gate C | TaskFlow flow | stale/broken | evidence ledger + regression gate | flow 完成时 |

子 agent 要同时骗过两层才能带假证据完成 flow：
- CompletionJudge 检查"声称改的文件是否真实存在、声称的数据来源是否有调用记录、证据链是否覆盖、边界是否越界、结果是否满足验收标准"（事实核实 + LLM 语义判断）
- Gate C 检查"声称跑的验证命令是否在 evidence ledger 里有对应行且 exit code 匹配"（确定性对账）

evidence ledger 不再在 CompletionJudge 里消费——CompletionJudge 用 shadow git + trajectory store + handoff 做事实核实，Gate C 用 evidence ledger 做验证命令对账，数据源各管各的，无重复消费。StepJudge 删除后从三层评审简化为两层。

---

## 7. 风险

| 风险 | 缓解 |
|---|---|
| handoff 是自由文本，文件/URL 提取不准 | 提取遗漏 = ⚠️ 未声明，不拒绝；LLM 看到"未声明改动"也能注意到 |
| handoff 缺失（子 agent 没写 JSON 块） | `handoff: None` → 事实核实报告为空，StepJudge prompt 显示"未提供自报"；Gate C 跳过对账走 stale/broken |
| 文件路径匹配不精确（basename vs relative path） | 多策略匹配：精确 + basename + 后缀匹配；匹配不上标 ⚠️ 不标 ❌ |
| trajectory store 异步读取增加 StepJudge 延迟 | trajectory read 是 SQLite 查询，~10ms；shadow git dirty_paths ~10ms；合计 <50ms |
| StepJudge 不看 evidence ledger 后无法在 step 级发现"声称成功但验证失败" | 这是 Gate C 的职责——Gate C 在 flow 完成时做验证命令对账；step 级发现文件/网络来源虚假已覆盖大部分场景 |
| 子 agent 用非 web 工具获取数据（如直接 HTTP 库） | trajectory store 记录全部工具调用，不限 web_fetch；python_repl 里的 requests 调用不在 trajectory 中但也不在 handoff 声称范围内 |
| handoff 是自由文本，验证声明提取不准 | 空声明 = 警告不拒绝（Gate C）；StepJudge 看 LLM 判断力（prompt 里是原始文本，不依赖提取） |
| handoff 缺失（子 agent 没写 JSON 块） | StepJudge prompt 显示"未提供自报"；Gate C 跳过对账走 stale/broken 检查 |
| StepJudge 不看 evidence ledger 后无法发现"声称成功但实际失败" | 这是 Gate C 的职责——Gate C 在 flow 完成时做确定性对账，StepJudge 在 step 完成时做语义判断，两层分工 |
| `STEP_JUDGE["evidence_aware"]` 配置语义变更 | 重命名为 `handoff_aware`，默认 True，配置迁移在 `config/features` 里一次性完成 |
| StepJudge 和 Gate C 之间有时间窗口（step 完成到 flow 完成之间矛盾未发现） | 这是可接受的——step 完成时做语义判断（快），flow 完成时做事实核实（完整）。中间窗口的矛盾在 Gate C 被拦截 |

---

## 8. 实施偏移修正（2026-12-09 实施后补录）

以下 6 处偏移在实施中发现，原始计划文本未覆盖。目标机器照做时需以本节为准。

### 偏移 1：`success_steps` 格式是 `list[dict]` 不是 `list[str]`

**计划原文**（§3.3 / §3.7）：`success_steps: ["你做了什么——每条对应一个实际操作"]`（字符串列表）

**实际代码**（`system_prompt.py` L203）：
```python
'  "success_steps": [{"step": "<a DIRECT step to completion>", '
'"tool": "<tool used, if any>", "params": "<key parameters>", '
'"outcome": "<what it produced>"}]'
```

**修正**：`success_steps` 是 dict 列表，每个 dict 有 `step`/`tool`/`params`/`outcome` 键。需加归一化函数 `_normalize_success_steps(raw: Any) -> list[str]`，从 dict 中提取 `step` + `outcome` 拼成字符串。该函数在 `evidence_collector.py` 中实现（四项检查函数之前）。

### 偏移 2：handoff 访问路径是 `run.completion.handoff` 不是 `run.handoff`

**计划原文**（§1.1 / §3.8 等）：`run.handoff` 直接访问

**实际代码**：`handoff` 是 `CompletionState` 的字段（`types/registry.py` L75），不在 `SubagentRunRecord` 上。访问路径：
```python
run = get_run_by_child_session_key(child_key)
if run and run.completion and run.completion.handoff:
    handoff = run.completion.handoff
```

**修正**：计划中所有 `run.handoff` 引用改为 `run.completion.handoff`。

### 偏移 3：`get_flow_sync` 需要两个参数

**计划原文**（§3.9 调用链等）：`get_flow_sync(flow_id)`

**实际签名**（`registry/store_sqlite.py` L706）：
```python
def get_flow_sync(flow_id: str, session_id: str) -> dict | None:
```

**修正**：调用时需传 `session_id`（用 `run.requester_session_key`）：
```python
flow = get_flow_sync(run.flow_id, run.requester_session_key)
```

### 偏移 4：`_first_turn_self_evident` 需改签名和判定逻辑

**计划原文**：未提及修改此函数

**实际实施**：`_first_turn_self_evident` 从 `(result_text, evidence_summary: str)` 改为 `(result_text, verification: dict)`。判定逻辑从检查 `"[pass]"` / `"FAIL"` / `"[stale]"` / `"[broken]"` 字符串改为检查 `verification["hard_failures"]` 是否为空 + `checks["1_evidence_match"]` 是否非空。

**修正**：在 `lifecycle.py` 中同步改造此函数（计划遗漏了这一步）。

### 偏移 5：四项检查用 trajectory store，不用 evidence ledger

**计划原文**（§3.4 / §3.8）：检查 1 的"验证命令 → evidence ledger（该会话的行）"、检查 2 的"verification → evidence ledger 有 command 匹配 target"

**实际实施**：与计划 §3.2 的目标方向一致（"handoff 事实核实（shadow git + trajectory）"），四项检查**不读 evidence ledger**。验证命令核实改为从 trajectory store 读 `tool_start` 事件的 `payload.tool_name` + `payload.args`。

**修正**：§3.4 / §3.8 的伪代码中所有 `EvidenceLedger.read_for_session` / `evidence_rows` 引用改为 `_read_tool_calls(child_session_key)` 从 trajectory store 读。这消除了计划内部的自相矛盾（§3.2 说不用 evidence ledger，§3.4/§3.8 的伪代码又在用）。

### 偏移 6：4 个新增 helper 函数未在计划中提及

**实际实施**中新增了以下函数，计划原文未覆盖：

| 函数 | 文件 | 说明 |
|---|---|---|
| `_normalize_success_steps(raw)` | `evidence_collector.py` | 归一化 success_steps 的 dict/str 两种格式 |
| `format_verification_for_prompt(verification)` | `evidence_collector.py` | 将四项检查结果格式化为 LLM prompt 文本 |
| `_lookup_step_evidence_chain(run)` | `lifecycle.py` | 从 TaskFlow flow 查 step 的 expected_evidence_chain |
| `_lookup_allowed_paths(run)` | `lifecycle.py` | 从 TaskFlow flow 查 step 的 allowed_paths |

**修正**：目标机器实施时需同步新建这 4 个函数。
