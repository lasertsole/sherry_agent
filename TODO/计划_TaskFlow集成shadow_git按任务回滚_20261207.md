# 计划：TaskFlow 集成 shadow git 按任务范围回滚

- 建档日期：2026-12-07
- 状态：**待执行**
- 目标：TaskFlow flow 取消/失败时，自动回滚该 flow 期间对工作区文件的改动，只回滚 flow 改过的文件，不影响 flow 之外的改动
- ROI：**高**——Phase 1 所需的 shadow git 原语已存在（`restore_checkpoint`/`diff_between_commits`/`_delete_new_files_since`）；Phase 2 需要的 evidence 读取函数还不存在

---

## 0. 现状

### Shadow git 已有能力

| 函数 | 能力 |
|---|---|
| `take_snapshot(root, reason, session_id)` | 写操作前快照，携带 `turn=X|type=before_write|tool=...|target=...` 元数据 |
| `restore_checkpoint(session_id, commit, file_path=None)` | 回滚到指定提交；`file_path` 可单文件回滚 |
| `diff_between_commits(root, from, to, cap=500)` | 两个提交之间的文件 diff |
| `_delete_new_files_since(root, target)` | 删除目标提交之后新建的文件 |
| `list_checkpoints(session_id)` | 列出快照（带 turn/tool/target 元数据） |
| `shadow_head(root)`（`pub/git_head.py`） | 该项目的当前快照 tip；无 store/无快照时返回 `None` |
| `floor_for(session_id)` | 获取当前轮次的 floor（回滚边界） |

### TaskFlow 已有的状态

Flow 记录（`task_flows` 表）字段：`flow_id, state_json, status, session_id, expected_revision, updated_at, terminal_reason, ...`

- `session_id` = 创建 flow 的会话
- `state_json` 包含 steps（每个 step 有 `step_id`、`session_key`、`status`）
- `taskflow_cancel` 当前只标记 flow 为 cancelled + 取消步骤 + 通知 todos——**不做任何文件回滚**

### 缺口

Flow 创建时没有记录 shadow git 快照点。Flow 取消/失败时不回滚文件。原语全有，没串起来。

---

## 1. 设计

### 1.1 两阶段方案

| 阶段 | 精度 | 实现 | 适用场景 |
|---|---|---|---|
| **Phase 1** | 按时间窗口（flow 起止之间的全部改动） | 记录 flow 开始时的 shadow git tip，取消时 diff + restore | flow 独占会话注意力的常见场景 |
| **Phase 2** | 按文件精确（只回滚 flow 步骤实际触碰的文件） | 集成 evidence ledger 的 modified_files 记录 | flow 与其他工作并行的场景 |

### 1.2 Phase 1：时间窗口回滚

**Flow 创建时**（`taskflow_create` / `taskflow_plan`）：

```python
# 在 flow state 中记录 flow 开始时的 shadow git tip
# 真实签名（2026-12-07 核对）：shadow_head(project_root) 在 pub.git_head，
# 只读且不创建 store；project_root 由 session_workspace_root(session_id) 解析。
from agent.tools.pub_base.path_utils import session_workspace_root
from pub.git_head import shadow_head

root = session_workspace_root(session_id)
start_checkpoint = shadow_head(root) if root is not None else None
flow["start_checkpoint"] = start_checkpoint  # 存入 state_json
```

如果 `shadow_head` 返回 None（没有快照或 shadow git 未启用），`start_checkpoint = None`，回滚功能静默不启用（fail-open）。

**Flow 取消时**（`taskflow_cancel`）：

```python
async def _try_rollback_flow(session_id, flow):
    """Fail-open: 回滚失败不阻塞取消流程。"""
    start = flow.get("start_checkpoint")
    if not start:
        return {"rolled_back": False, "reason": "no_start_checkpoint"}
    
    from agent.tools.pub_base.shadow_git import diff_between_commits, restore_checkpoint
    from pub.git_head import shadow_head

    current = shadow_head(root)
    if not current or current == start:
        return {"rolled_back": False, "reason": "no_changes"}
    
    # 1. 找出 flow 期间改动的文件（真实签名：diff_between_commits(root, from, to, cap=500)）
    changed = diff_between_commits(root, start, current)
    if not changed:
        return {"rolled_back": False, "reason": "no_diff"}
    
    # 2. 逐文件回滚到 start
    restored_files = []
    for path in changed:
        result = restore_checkpoint(session_id, start, file_path=path, project_root=root)
        if result.get("restored_to"):
            restored_files.append(path)
    
    # 3. 删除 flow 期间新建的文件
    from agent.tools.pub_base.shadow_git import _delete_new_files_since
    # _delete_new_files_since 是内部函数，需要包一层或直接用 git 命令
    removed = _delete_new_files_since(root, start)
    
    # 4. 回滚后拍一个 post-restore 快照（和 restore_to_turn 一致）
    take_snapshot(root, f"post_restore:flow_{flow_id}", session_id=session_id)
    
    return {"rolled_back": True, "restored": restored_files, "removed": removed}
```

**Flow 失败时**（`taskflow_finish` 的 Gate A-C 失败路径）：

同上，在拒绝 finish 时提供"是否回滚文件改动？"的选项。但 finish 失败不自动回滚——用户可能想保留部分成果，手动选择。

**入口控制**：

`taskflow_cancel` 新增可选参数 `rollback_files: bool = True`（默认开启）：
```python
async def taskflow_cancel(
    flow_id, *, session_id, reason="", expected_revision=None, rollback_files=True
):
    # ... 现有取消逻辑 ...
    if rollback_files:
        rollback_result = await _try_rollback_flow(session_id, flow)
        # 回滚结果写入 flow state 的 terminal_reason
```

### 1.3 Phase 2：精确文件回滚（evidence ledger 集成）

**目标**：只回滚 flow 步骤实际触碰的文件，不影响 flow 期间其他工具调用改动的文件。

**基础设施已存在**：
- Evidence ledger 记录每次 file-edit / terminal / python_repl 事件
- 每条事件 stamp 了 `session_id`（哪个会话改的）
- Flow finish 时已经能查询 flow-scoped 的 evidence（`finish temporarily stamps the creator's StateKey.FLOW_ID`）
- `verification_state` 累积了每个会话修改过的文件路径（`modified_files`，上限 200）

**实现**：

```python
async def _try_rollback_flow_precise(session_id, flow):
    start = flow.get("start_checkpoint")
    if not start:
        return {"rolled_back": False, "reason": "no_start_checkpoint"}
    
    # 1. 查 evidence ledger：这个 flow 的所有步骤（子会话 + 创建者会话）改过哪些文件
    # NOTE（2026-12-07 核对）：read_flow_evidence / read_flow_created_files 目前
    # 都不存在，Phase 2 需要先在 evidence_collector.py 里实现它们；实现前只能走
    # Phase 1 的时间窗口回滚。
    from agent.tools.pub_base.evidence_collector import read_flow_evidence
    flow_sessions = [flow["session_id"]] + [s["session_key"] for s in flow["state"].get("steps", []) if s.get("session_key")]
    modified_files = read_flow_evidence(flow_id=flow["flow_id"], sessions=flow_sessions)
    # modified_files = ["src/main.py", "tests/test_foo.py", ...]
    
    if not modified_files:
        # fallback 到 Phase 1 的时间窗口回滚
        return await _try_rollback_flow(session_id, flow)
    
    # 2. 逐文件回滚到 start_checkpoint
    restored = []
    for path in modified_files:
        result = restore_checkpoint(session_id, start, file_path=path, project_root=root)
        if result.get("restored_to"):
            restored.append(path)
    
    # 3. 删除 flow 期间新建的文件（evidence 中记录的 create 事件）
    # 只删除 evidence 标记为 flow 步骤创建的文件
    created_files = read_flow_created_files(flow_id=flow["flow_id"], sessions=flow_sessions)
    for path in created_files:
        if (root / path).exists():
            (root / path).unlink()
    
    return {"rolled_back": True, "restored": restored, "removed": created_files}
```

### 1.4 安全约束

| 约束 | 实现 |
|---|---|
| 回滚前拍 pre-restore 快照 | `take_snapshot(root, f"pre_restore:flow_{flow_id}")` — 用户可以"撤销撤销" |
| 回滚后拍 post-restore 快照 | 同 `restore_to_turn` 的行为 |
| `is_frozen(root)` 时不回滚 | 检查 freeze 状态，fail-open 跳过 |
| 跨进程 floor 不回滚 | `start_checkpoint` 的 boot id 校验（和 `restore_to_turn` 一致） |
| 回滚失败不阻塞取消 | `_try_rollback_flow` 全程 try/except，fail-open |
| 用户可选不回滚 | `rollback_files=False` 参数 |

---

## 2. 文件改动清单

### 后端

| 文件 | 改动 |
|---|---|
| `agent/tools/pub_base/shadow_git.py` | 新增 `restore_flow(session_id, start_checkpoint, flow_id)` 高层 API，封装 diff + 逐文件 restore + delete new files + pre/post snapshot |
| `agent/tools/taskflow/tools/taskflow_create.py` | flow 创建时记录 `start_checkpoint = shadow_head(session_id)` 到 flow state |
| `agent/tools/taskflow/tools/taskflow_plan.py` | 同上（plan 创建的 flow 也记录） |
| `agent/tools/taskflow/tools/taskflow_cancel.py` | 取消时调用 `restore_flow()`，新增 `rollback_files` 参数 |
| `agent/tools/taskflow/tools/taskflow_finish.py` | finish 失败路径提供回滚选项（不自动） |
| `agent/tools/taskflow/registry/store_sqlite.py` | `state_json` 中持久化 `start_checkpoint` 字段（无需改表结构——state_json 是 JSON） |
| `agent/tools/pub_base/evidence_collector.py` | Phase 2：新增 `read_flow_evidence(flow_id, sessions)` 与 `read_flow_created_files(...)`（两者目前都不存在） |

### 前端

| 文件 | 改动 |
|---|---|
| `client/app/stores/taskflow.ts` | cancel 时传递 `rollback_files` 参数 |
| 右侧栏 `TaskFlowBoardPanel.vue` | cancel 按钮增加"回滚文件改动"确认选项 |

### 测试

| 文件 | 改动 |
|---|---|
| `tests/agent/tools/taskflow/test_taskflow_cancel.py` | 新增回滚测试：创建 flow → 写文件 → 取消 → 确认文件回滚 |
| `tests/agent/tools/pub_base/test_shadow_git.py` | 新增 `restore_flow` 测试 |

---

## 3. 验证

```bash
# 1. 单元测试
uv run --no-sync pytest tests/agent/tools/pub_base/test_shadow_git.py -q -k "restore_flow"
uv run --no-sync pytest tests/agent/tools/taskflow/test_taskflow_cancel.py -q

# 2. 手动验证流程
# a. 创建 flow → dispatch 步骤 → 步骤写文件 → 取消 flow
# b. 确认步骤写的文件被回滚到 flow 创建前的状态
# c. 确认 flow 之前的手动编辑不受影响
# d. 确认 pre-restore 快照存在（可以"撤销撤销"）
# e. cancel 时选 rollback_files=False → 确认文件不回滚

# 3. 边界场景
# a. flow 无文件改动 → 回滚 no-op
# b. shadow git 未启用 → 回滚静默跳过
# c. flow 跨重启 → start_checkpoint 的 boot id 校验
```

---

## 4. 预期效果

| 场景 | 行为 |
|---|---|
| Flow 取消 | 自动回滚 flow 期间的文件改动（Phase 1：全部改动；Phase 2：仅 flow 步骤改动的文件） |
| Flow 失败 | 不自动回滚，提供选项 |
| Flow 正常完成 | 不回滚 |
| `rollback_files=False` | 取消但不回滚文件 |
| 无 start_checkpoint | 静默跳过（fail-open） |

---

## 5. 风险

| 风险 | 缓解 |
|---|---|
| Phase 1 回滚了 flow 之外的改动 | Phase 1 文档说明"回滚 flow 期间全部文件改动"；Phase 2 用 evidence ledger 精确化 |
| 回滚和并发写入冲突 | `_writer` 锁 + `is_frozen` 检查（和 `restore_to_turn` 一致） |
| 跨重启 start_checkpoint 失效 | boot id 校验；fail-open 跳过 |
| 大量文件回滚慢 | `diff_between_commits` 有 cap；逐文件 `git checkout <commit> -- <path>` 是 O(n) |
| evidence ledger 未记录的文件（如直接 shell 写入） | Phase 2 fallback 到 Phase 1 时间窗口 |
