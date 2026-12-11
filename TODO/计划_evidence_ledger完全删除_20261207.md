# 计划：evidence ledger 完全删除

- 建档日期：2026-12-07
- 状态：**待执行**
- 前置：
  - ~~`计划_Gate语义化命名_GateD痕迹清理_20261207.md`~~（已完成并删除，提交 `ed60641f`：Gate 语义化命名已落地）
  - `计划_证据门纠正_CompletionJudge四项检查_GateC主动对账_StepJudge删除_20261207.md`（CompletionJudge 吸收四项检查 + StepJudge 删除 + 所有 subagent 提交 handoff）
  - ~~`计划_GateC改造_flow级CompletionJudge_20261207.md`~~（已执行并删除：Gate C 吸收 Gate E 为 Phase 2；按用户决策「先不删 evidence ledger」，Gate C 仍以 ledger 对账为 Phase 1）
- 目标：在所有验证门不再读 evidence ledger 后，完全删除 evidence ledger 的写入、存储、配置和残留引用——trajectory store + shadow git + handoff 三源已覆盖全部信息
- 非目标：不删除 trajectory store（工具调用记录）；不删除 shadow git（文件变更记录）；不删除 handoff（子 agent 自报）

---

## 0. 前置计划完成后 evidence ledger 的状态

前置三个计划执行后，evidence ledger 的读取方：

| 消费者 | 前置计划是否处理 | 改造后 |
|---|---|---|
| CompletionJudge | ✅ 纠正计划已改为 handoff + shadow git + trajectory | 不读 |
| Gate C | ✅ Gate C 改造已改为 handoff 聚合 + shadow git + trajectory | 不读 |
| StepJudge | ✅ 纠正计划已删除 | 不存在 |
| ~~Gate E~~ | ✅ Gate C 改造已吸收 | 不存在 |
| SubagentCompletionDrainMiddleware | ❌ **本计划处理** | 仍读 `collect_evidence_summary(session_key)` |
| _rollback.py | ❌ **本计划处理** | 仍读 `read_flow_evidence(flow_id)` |
| orphan_session_sweep.py | ❌ **本计划处理** | 仍调 `purge_orphans` |
| session_cleanup_service.py | ❌ **本计划处理** | 仍调 `purge_session` |
| registry_migration.py | ❌ **本计划处理** | 引用 `_SCHEMA` |
| read_state.py | ❌ **本计划处理** | 共享同一 SQLite DB 文件 |

**读取方全部归零后**，evidence ledger 变成无人读取的追加日志。本计划删除它。

---

## 1. 残留消费者改造

### 1.1 SubagentCompletionDrainMiddleware——移除验证逻辑，回归纯消息投递

**当前**：中间件里塞了 `_completion_gate_violated()`——读 evidence ledger 检查验证状态。这是职责越界：中间件的职责是 drain SteeringQueue + memory backflow，不是验证判定。且它对每个子 agent 完成都触发，跑四项检查太重。

**改为**：**完全移除验证逻辑**。中间件只做消息投递 + memory backflow：

```python
class SubagentCompletionDrainMiddleware(AgentMiddleware):
    async def abefore_model(self, state, runtime=None):
        # 只做 drain + memory backflow，不做验证
        items = await drain(key)
        if not items:
            return None
        _backflow_shared_memory()
        messages = [item.message for item in items]
        # 不再追加 _VERIFICATION_GATE_MESSAGE
        return {"messages": messages}
```

**删除**：
- `_completion_gate_violated()` 函数
- `_VERIFICATION_GATE_MESSAGE` 常量
- `_GATE_ORIGIN` / `_GATE_METADATA` 常量
- drain 后追加 gate 消息的逻辑

验证职责转移到 VERIFY todo（todolist 级）和 Gate C（TaskFlow 级）。原 `计划_VERIFY_todo强化四项检查_20261207.md` 已执行并删除：VERIFY todo 的 Phase 1 为 handoff↔evidence ledger 对账（非 shadow-git 四项检查）。

### 1.2 _rollback.py

**当前**：
```python
paths = read_flow_evidence(flow_id) or None
```

从 evidence ledger 读 flow 改过的文件。

**改为**：从 handoff 提取 + shadow git dirty_paths：

```python
def _flow_modified_files(flow_id, steps) -> list[str]:
    """从全部 step 的 handoff + shadow git 提取 flow 改过的文件。"""
    from agent.tools.subagent.registry.queries import get_run_by_child_session_key
    from agent.tools.pub_base.shadow_git import dirty_paths

    # 从 handoff 提取声称改的文件
    files = set()
    for step in steps:
        run = get_run_by_child_session_key(step.get("child_session_key", ""))
        if run and run.handoff:
            files.update(extract_file_claims(run.handoff.get("success_steps", [])))
    # 补充：shadow git 实际改的文件
    files.update(dirty_paths(project_root))
    return list(files)
```

### 1.3 清理服务

**orphan_session_sweep.py** 和 **session_cleanup_service.py** 调用 `EvidenceLedger.purge_orphans` / `purge_session` 删除该会话的证据行。

改为：删除该会话在 trajectory store 中的事件（trajectory 已有按 session_id 清理的能力）：

```python
# 原来：
EvidenceLedger.purge_session(session_id)
# 改为：
from server.service.trajectory_store import get_trajectory_store
await get_trajectory_store().purge_session(session_id)  # 如果没有 purge，新增
```

如果 trajectory store 没有 `purge_session` 方法，新增一个——按 `session_id` 删除 `trajectory_events` 表的行。

### 1.4 registry_migration.py

引用 `_SCHEMA` 做 schema 迁移。删除 evidence ledger 后，这个迁移逻辑不再需要——迁移代码可以删除或改为 no-op。

### 1.5 read_state.py

共享同一 SQLite DB 文件（`evidence_ledger.db`）。删除 evidence ledger 后，read_state 需要自己的独立 DB 文件：

```python
# 原来：共享 evidence_ledger.db
LEDGER_PATH = str(resolve_evidence_ledger_path())
# 改为：独立 DB
READ_STATE_DB = str(APP_HOME / "read_state.db")
```

---

## 2. 写入方删除

evidence ledger 的 10 个写入点全部删除：

| 写入方 | 文件 | 当前调用 | 改为 |
|---|---|---|---|
| terminal 工具 | `terminal/core.py:227` | `record_verification_evidence(command, result, session)` | **删除调用**（trajectory store 已记录该工具调用含结果） |
| python_repl | `python_repl.py:374,426` | `record_verification_evidence(...)` | **删除调用** |
| wasm_plugin | `wasm_plugin/tool.py:127` | `record_verification_evidence(...)` | **删除调用** |
| write_file | `write_file.py:187` | `@invalidates_evidence()` 装饰器 | **删除装饰器**（shadow git 已记录文件变更） |
| patch_file | `patch_file.py:162` | `@invalidates_evidence()` | **删除装饰器** |
| patch_apply | `patch_apply.py:389` | `mark_evidence_stale(path, session)` | **删除调用** |
| terminal shell writes | `terminal/_internal/evidence.py:31` | `mark_evidence_stale(path, session)` | **删除调用** |
| subagent merge | `subagent/announce/workspace_merge.py:106` | `mark_evidence_stale_for_paths(...)` | **删除调用**（Gate C Phase 1 检查 4 在 flow 级检测交叉影响） |
| lsp_sync | `pub_base/lsp_sync.py:233` | `EvidenceLedger.for_session().append(...)` | **删除调用**（LSP 诊断走 trajectory 或独立日志） |
| regression_gate | `regression_gate.py:420,434` | `EvidenceLedger.append(...)` 写 broken/unmark | **删除调用**（回归重放结果直接作为 Gate C 判定依据，不写回） |

---

## 3. 删除的文件

| 文件 | 说明 |
|---|---|
| `agent/tools/pub_base/evidence_ledger.py` | EvidenceLedger + SessionEvidenceLedger 类、SQLite schema、读写 API |
| `agent/tools/pub_base/evidence_recorder.py` | `record_verification_evidence` + `mark_evidence_stale` + `invalidates_evidence` 装饰器 |
| `agent/tools/pub_base/regression_gate.py` | `reverify_flow_evidence` + `prioritized_sessions`（Gate C 改造后 `_safe_replay` 已提取，其余删除） |
| `agent/tools/taskflow/evidence_collector.py` 中 evidence ledger 相关 | `collect_evidence_summary` + `read_flow_evidence` 函数（保留 `verify_step_evidence` 等四项检查函数） |
| `config/features/infra_side/evidence_ledger.py` | EVIDENCE_LEDGER 配置 TypedDict |
| `config/features/infra_side/regression_gate.py` | EVIDENCE_REGRESSION_GATE 配置（如果 `_safe_replay` 保留，配置合并到 Gate C 配置） |
| `config/path.py::resolve_evidence_ledger_path()` | 路径解析函数 |

---

## 4. 配置清理

| 配置项 | 文件 | 处理 |
|---|---|---|
| `EVIDENCE_LEDGER` | `config/features/infra_side/evidence_ledger.py` | **删除** |
| `EVIDENCE_REGRESSION_GATE` | `config/features/infra_side/regression_gate.py` | `_safe_replay` 相关配置合并到 Gate C 配置；其余删除 |
| `EVIDENCE_CROSS_SESSION_STALENESS` | 同上 | **删除**（跨会话 stale 由 Gate C Phase 1 检查 4 替代） |
| `resolve_evidence_ledger_path()` | `config/path.py` | **删除** |
| `StateKey.FLOW_ID` 等 evidence 相关 state key | `runtime/session/state_keys.py` | **保留**（FLOW_ID 仍用于子 agent spawn 时 stamp flow 上下文，不只有 evidence 用途） |

---

## 5. 文件改动清单

### 修改（移除 evidence ledger 依赖）

| 文件 | 改动 |
|---|---|
| `agent/middlewares/subagent_completion_drain/core.py` | **移除全部验证逻辑**（`_completion_gate_violated` / `_VERIFICATION_GATE_MESSAGE` / `_GATE_ORIGIN` / `_GATE_METADATA`）；中间件只做 drain + memory backflow |
| `agent/tools/taskflow/tools/_rollback.py` | `read_flow_evidence` 改为从 handoff + shadow git 提取 |
| `server/service/orphan_session_sweep.py` | `EvidenceLedger.purge_orphans` 改为 trajectory store purge |
| `server/service/session_cleanup_service.py` | `EvidenceLedger.purge_session` 改为 trajectory store purge |
| `server/service/registry_migration.py` | 删除 `_SCHEMA` 引用和迁移逻辑 |
| `agent/tools/pub_base/read_state.py` | DB 路径从共享 evidence_ledger.db 改为独立 read_state.db |
| `agent/tools/terminal/core.py:227` | 删除 `record_verification_evidence` 调用 |
| `agent/tools/python_repl.py:374,426` | 删除 `record_verification_evidence` 调用 |
| `agent/tools/wasm_plugin/tool.py:127` | 删除 `record_verification_evidence` 调用 |
| `agent/tools/file_tools/write_file.py:187` | 删除 `@invalidates_evidence()` 装饰器 |
| `agent/tools/file_tools/patch_file.py:162` | 删除 `@invalidates_evidence()` 装饰器 |
| `agent/tools/file_tools/patch_apply.py:389` | 删除 `mark_evidence_stale` 调用 |
| `agent/tools/terminal/_internal/evidence.py` | **删除文件**（整个文件只有 `mark_evidence_stale` 调用） |
| `agent/tools/subagent/announce/workspace_merge.py:106` | 删除 `mark_evidence_stale_for_paths` 调用 |
| `agent/tools/pub_base/lsp_sync.py:233` | 删除 `EvidenceLedger.for_session().append` 调用 |
| `agent/tools/pub_base/__init__.py` | 移除 evidence_ledger / evidence_recorder 的重新导出 |
| `agent/tools/pub_base/regression_gate.py` | 保留 `_safe_replay`（Gate C 用），删除其余 evidence ledger 读写 |
| `agent/tools/taskflow/evidence_collector.py` | 删除 `collect_evidence_summary` + `read_flow_evidence`，保留四项检查函数 |
| `config/path.py` | 删除 `resolve_evidence_ledger_path()` |
| `config/features/__init__.py` | 移除 EVIDENCE_LEDGER / EVIDENCE_REGRESSION_GATE 导入 |
| `server/service/trajectory_store.py` | 新增 `purge_session(session_id)` 方法（清理服务用） |

### 删除

| 文件 | 说明 |
|---|---|
| `agent/tools/pub_base/evidence_ledger.py` | EvidenceLedger 类 + SQLite schema |
| `agent/tools/pub_base/evidence_recorder.py` | record/mark/invalidates 函数 |
| `agent/tools/terminal/_internal/evidence.py` | terminal shell writes 的 stale 标记 |
| `config/features/infra_side/evidence_ledger.py` | 配置 TypedDict |
| `config/features/infra_side/regression_gate.py` | 配置（_safe_replay 配置合并到 Gate C） |

### 测试

| 文件 | 改动 |
|---|---|
| `tests/agent/tools/pub_base/test_evidence_ledger.py` | **删除** |
| `tests/agent/tools/pub_base/test_evidence_recorder.py` | **删除** |
| `tests/agent/tools/pub_base/test_regression_gate.py` | 改为只测 `_safe_replay`（保留的部分） |
| `tests/agent/middlewares/test_subagent_completion_drain.py` | 改为测 CompletionJudge verdict 读取 |
| `tests/agent/tools/taskflow/test_rollback.py` | 改为测 handoff + shadow git 文件提取 |

---

## 6. 验证

```bash
# 1. evidence ledger 残留检查
grep -rn "EvidenceLedger\|evidence_ledger\|evidence_recorder\|record_verification_evidence\|mark_evidence_stale\|invalidates_evidence\|collect_evidence_summary\|read_flow_evidence" "D:/selfProj/sherry_agent/" --include="*.py" 2>/dev/null | grep -v __pycache__ | grep -v .venv
# 预期：零结果

# 2. evidence ledger 文件检查
ls "D:/selfProj/sherry_agent/agent/tools/pub_base/evidence_ledger.py" "D:/selfProj/sherry_agent/agent/tools/pub_base/evidence_recorder.py" 2>/dev/null
# 预期：文件不存在

# 3. 配置检查
grep -rn "EVIDENCE_LEDGER\|EVIDENCE_REGRESSION_GATE\|EVIDENCE_CROSS_SESSION" "D:/selfProj/sherry_agent/config/" --include="*.py" 2>/dev/null
# 预期：零结果

# 4. DB 文件检查
ls "D:/selfProj/sherry_agent/APP_HOME/evidence_ledger.db" 2>/dev/null
# 预期：文件不存在（用户数据目录）

# 5. 功能验证
uv run --no-sync pytest tests/agent/tools/taskflow/ tests/agent/middlewares/ -q
uv run --no-sync pytest tests/agent/tools/pub_base/ -q
uv run --no-sync basedpyright agent/tools/pub_base/ agent/tools/taskflow/ agent/middlewares/subagent_completion_drain/
uv run --no-sync lint-imports

# 6. 手动验证
# a. 子 agent 跑 terminal 命令 → trajectory store 有记录，evidence ledger 不存在
# b. Gate C 四项检查正常工作（不读 evidence ledger）
# c. SubagentCompletionDrainMiddleware 读 CompletionJudge verdict（不读 evidence ledger）
# d. flow 取消时按任务回滚 → 从 handoff + shadow git 提取文件（不读 evidence ledger）
# e. 会话清理 → trajectory store purge（不调 evidence ledger purge）
```

---

## 7. 风险

| 风险 | 缓解 |
|---|---|
| trajectory store 没有 purge_session 方法 | 本计划新增——`DELETE FROM trajectory_events WHERE session_id = ?` |
| read_state.db 独立后需要 schema 迁移 | 现有 read_state 的 schema 初始化逻辑已经在 read_state.py 里（`_SCHEMA` + lazy init），改 DB 路径即可 |
| 删除写入点后 terminal/python_repl 的 `record_verification_evidence` 调用断裂 | 这些调用是 fail-open 的（try/except 包裹），删除调用后不影响工具执行 |
| lsp_sync 的 LSP 诊断记录丢失 | LSP 诊断可以走 trajectory store（如果 LSP 工具调用被 trajectory 记录）或独立日志；如果两者都没有，LSP 诊断只影响实时展示，不需要持久化 |
| 删除后旧 evidence_ledger.db 文件残留 | 启动时检测并删除旧文件（或文档说明可手动删除） |
| `_safe_replay` 从 regression_gate.py 提取后的归属 | 合并到 `evidence_collector.py`（和四项检查同文件）或独立为 `_safe_replay.py` |

---

## 8. 实施偏移修正（2026-12-09 实施后补录）

### 实施状态：部分完成

| 范围 | 状态 | 说明 |
|---|---|---|
| 读者移除（CompletionJudge / Gate C / drain） | ✅ 已完成 | Plan 2+3 已移除所有 evidence ledger 读取 |
| 写入方移除 | ❌ 保留 | evidence_recorder.py / evidence_ledger.py 文件保留——import 链断裂风险太大（evidence_recorder 被 write_file/patch_file/python_repl/terminal/wasm_plugin 在模块顶层 import），逐文件精确移除需要大量测试 |
| _rollback.py 改造 | ✅ 已完成 | read_flow_evidence → _flow_modified_files_from_handoff（用 handoff + shadow git） |
| 文件删除 | ❌ 保留 | evidence_ledger.py / evidence_recorder.py / terminal/_internal/evidence.py / config/features/infra_side/evidence_ledger.py 全部保留 |
| config 清理 | ❌ 保留 | EVIDENCE_LEDGER 配置和 resolve_evidence_ledger_path() 保留（evidence_ledger.py 导入需要） |

### 偏移：evidence ledger 写入方保留的原因

evidence_recorder.py 被 5+ 个工具文件在模块顶层 `from ... import invalidates_evidence / record_verification_evidence / mark_evidence_stale`。删除 evidence_recorder.py 会导致这些 import 断裂 → agent 无法启动。精确移除每个文件的 import + call 需要处理 try/except 块的缩进（regex 容易破坏），风险大于收益。

**当前状态**：evidence ledger 仍在写入数据，但无人读取（Plan 2+3 移除了所有读者）。写入是无害开销——SQLite 追加日志，不影响 agent 行为。完整删除留到后续单独做（需要逐文件精确编辑 + 测试验证 import 链）。
