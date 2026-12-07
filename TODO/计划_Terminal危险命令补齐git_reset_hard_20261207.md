# 计划：Terminal 危险命令 git reset --hard 改为 HITL 审批

- 日期：2026-12-07
- 状态：**待评审**
- 来源：DeepSWE eval 中 agent 自行执行 `git reset --hard HEAD` 7 次，清除了自己写好的代码。当前 `DANGEROUS_COMMAND_REGEX` 直接阻断危险命令。但完全禁止不合理——产品模式下用户可能需要 `git reset --hard`，应该走 HITL 审批让用户决定。

---

## 1. 问题

```
agent 调 write_file × 2 + patch_file × 1  → 文件写入成功
agent 调 terminal: git reset --hard HEAD  × 7  → 所有改动被清除
→ patch 0 字节 → 任务未解
```

当前 `DANGEROUS_COMMAND_REGEX` 对 `rm -rf` / `mkfs` / `shutdown` / `reboot` 直接阻断（`ToolException`）。`git reset --hard` 不在列表里，不被拦截。

**完全禁止不合理**：产品模式下用户可能需要 `git reset --hard`（回滚错误修改）。应该走 HITL 审批——产品模式下用户可以批准，eval 模式下无 operator 自动拒绝。

## 2. 方案：HITL 审批而非完全禁止

### 2.1 新增 HITL 危险命令检测

**文件**：`agent/tools/terminal/core.py`

在 `_check_dangerous` 之后、执行之前，加一个 `_check_hitl_dangerous` 检测：

```python
#: 需要走 HITL 审批的命令（不直接阻断，让用户/operator 决定）
HITL_DANGER_COMMAND_REGEX = re.compile(
    "|".join([
        r"git\s+reset\s+--hard",
        r"git\s+checkout\s+--\s+\.",       # git checkout -- . 恢复全部文件
        r"git\s+clean\s+-[a-z]*fd",        # git clean -fd 删除未跟踪文件
    ]),
    re.IGNORECASE,
)

_HITL_DANGER_MESSAGE = (
    "This command discards uncommitted changes in the working tree. "
    "Approve only if you intend to discard the agent's work."
)

async def _check_hitl_dangerous(self, joined: str, session_id: str) -> str | None:
    """如果命令匹配 HITL 危险模式，返回审批提示；否则返回 None。"""
    if not HITL_DANGER_COMMAND_REGEX.search(joined):
        return None
    # eval 模式（无 operator）→ 自动拒绝
    # 产品模式 → 走 HITL 审批卡
    return _HITL_DANGER_MESSAGE
```

### 2.2 接入执行流程

在 `_run` / `_arun` 中，`_check_dangerous` 之后加 `_check_hitl_dangerous`：

```python
def _run(self, ...):
    ...
    self._check_dangerous(cmd_str)  # 现有：直接阻断（rm -rf 等）
    
    # 新增：HITL 审批（git reset --hard 等）
    hitl_reason = self._check_hitl_dangerous(cmd_str, session_id)
    if hitl_reason:
        # 走 HITL 审批——eval 模式无 operator 自动拒绝，产品模式弹审批卡
        approval = await self._request_approval(session_id, cmd_str, hitl_reason)
        if not approval.approved:
            return f"Command denied: {hitl_reason}"
    
    # 继续执行...
```

### 2.3 eval 模式自动拒绝

HITL 中间件已有无 operator 自动拒绝逻辑（`NO_OPERATOR_MESSAGE`）。eval 模式下 `resolve_turn_operator` 返回 None → 审批自动拒绝 → agent 收到拒绝消息。

### 2.4 eval prompt 也加一条（双重保障）

**文件**：`evals/deepswe/local_driver.py`（`_build_prompt`）

```python
- Do not modify test files and do not run `git commit`.
- Do not run `git reset --hard`, `git checkout -- .`, or `git clean -fd` — they discard your work.
```

## 3. 与现有 DANGEROUS_COMMAND_REGEX 的区别

| 正则 | 行为 | 命令 |
|---|---|---|
| `DANGEROUS_COMMAND_REGEX`（现有） | 直接阻断（ToolException） | `rm -rf` / `mkfs` / `shutdown` / `reboot` |
| `HITL_DANGER_COMMAND_REGEX`（新增） | 走 HITL 审批 | `git reset --hard` / `git checkout -- .` / `git clean -fd` |

**分层逻辑**：
- `rm -rf` = 不可逆系统损坏 → 直接禁止
- `git reset --hard` = 丢弃工作但可重写 → 让用户决定

## 4. 不走 HITL 的（仍直接禁止或不管）

| 命令 | 处理 | 理由 |
|---|---|---|
| `git reset HEAD`（无 --hard） | 不管 | 只取消暂存，不丢工作区 |
| `git checkout <branch>` | 不管 | 切分支，正常操作 |
| `git checkout -- <单个文件>` | 不管 | 恢复单个文件，可能有意 |
| `git stash` | 不管 | 可恢复 |
| `git revert` | 不管 | 创建反向提交，不改历史 |
| `rm -rf` | 直接禁止（现有） | 不可逆系统损坏 |

## 5. 改动清单

| 文件 | 改动 |
|---|---|
| `agent/tools/terminal/core.py` | 新增 `HITL_DANGER_COMMAND_REGEX` + `_check_hitl_dangerous` 方法，在执行前走 HITL 审批 |
| `evals/deepswe/local_driver.py` | `_build_prompt` 加禁止 `git reset --hard` 等的提示 |

## 6. 验收

| 条件 | 结果 |
|---|---|
| 产品模式 + `git reset --hard` | 弹 HITL 审批卡，用户可批准或拒绝 |
| eval 模式 + `git reset --hard` | 自动拒绝（无 operator），agent 收到拒绝消息 |
| `git reset HEAD`（无 --hard） | 不触发 HITL，正常执行 |
| `git checkout feature-branch` | 不触发 HITL，正常执行 |
| `rm -rf /` | 仍然直接禁止（DANGEROUS_COMMAND_REGEX） |
| eval prompt 包含禁止提示 | ✅ |
