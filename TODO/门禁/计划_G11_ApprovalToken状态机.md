# G11 — Approval Token 状态机

> 优先级: P0 | 依赖: G1(Guardian APPROVED_FOR_SESSION → 创建 token)

---

## Before(现状)

### 当前代码

**`agent/middlewares/humanInTheLoop/approval_store.py:108-154`** — ToolApprovalStore:
```python
class ToolApprovalStore:
    def evaluate(self, ...) -> ApprovalEvaluation:
        # 从 JSON 文件读取已审批的工具配置
        # 返回 verdict: APPROVED / DENIED / UNDECIDED
    def record(self, ...):
        # 写入审批记录到 JSON 文件
```

**`agent/middlewares/humanInTheLoop/approval_store.py:59`** — ApprovalVerdict:
```python
class ApprovalVerdict(StrEnum):
    APPROVED = "approved"
    DENIED = "denied"
    UNDECIDED = "undecided"
```

**`agent/middlewares/humanInTheLoop/types.py:40-64`** — ApprovalMode:
```python
class ApprovalMode(StrEnum):
    SMART = "smart"
    OFF = "off"
    ONCE = "once"      # 单次批准,下次再评估
    ALWAYS = "always"  # 永久允许列表(跨会话持久)
```

### 当前行为

1. **审批是文件持久化的**(JSON 文件),无内存状态机
2. **无 5 态生命周期**:只有 APPROVED/DENIED/UNDECIDED,无 Pending/Granted/Consumed/Expired/Revoked
3. **无作用域匹配**:ALWAYS 是全局工具名级别,无 policy/action/session/tool 维度
4. **无一次性消费(max_uses)**:ONCE 是"下次再评估"但无消费计数
5. **无过期**:ALWAYS 永不过期;ONCE 无 TTL
6. **无委托链**:subagent 继承父审批是隐式的,无委托记录
7. **无 executor 身份校验**:不验证消费 token 的执行者与批准者一致
8. **无重放保护**:JSON 文件读写无原子消费

---

## After(目标态)

### 新增文件

```
agent/middlewares/humanInTheLoop/approval_tokens.py   ← ApprovalTokenLedger
```

### 修改文件

- `agent/middlewares/humanInTheLoop/approval.py` — smart_approve 结果持久化为 token
- `agent/middlewares/humanInTheLoop/core.py` — 工具调用前 verify token → 跳过审查;调用时 consume
- `agent/middlewares/humanInTheLoop/guardian/authorization.py` — 授权版本变更 → invalidate_all

---

## 详细设计

### approval_tokens.py

```python
# agent/middlewares/humanInTheLoop/approval_tokens.py

from __future__ import annotations
import sqlite3, time, uuid
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

class TokenState(StrEnum):
    PENDING = "pending"
    GRANTED = "granted"
    CONSUMED = "consumed"
    EXPIRED = "expired"
    REVOKED = "revoked"

class ConsumeResult(StrEnum):
    CONSUMED = "consumed"
    NOT_FOUND = "not_found"
    EXPIRED = "expired"
    UNAUTHORIZED_DELEGATE = "unauthorized_delegate"
    SCOPE_MISMATCH = "scope_mismatch"
    ALREADY_CONSUMED = "already_consumed"

@dataclass(frozen=True)
class ApprovalScope:
    """token 作用域。"""
    policy: str               # 策略规则名(如 "git_read_only")
    action: str               # action 类型("exec" / "file_write" / "mcp_call")
    session_id: str | None = None    # 绑定会话(None=全局)
    tool_name: str | None = None     # 绑定工具(None=全工具)

@dataclass
class DelegationHop:
    actor: str                # "main" / "subagent:<id>"
    session_id: str
    reason: str

@dataclass
class ApprovalToken:
    token_id: str
    scope: ApprovalScope
    state: TokenState
    granted_at: float
    expires_at: float | None
    max_uses: int
    uses: int
    approved_executor: str
    auth_version: int                # 授权版本(绑定到 G1 AuthorizationState)
    delegation_chain: list[DelegationHop] = field(default_factory=list)

class ApprovalTokenLedger:
    """Per-session approval token 账本(SQLite 持久化)。"""

    def __init__(self, db_path: Path):
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS approval_tokens (
                token_id TEXT PRIMARY KEY,
                policy TEXT NOT NULL,
                action TEXT NOT NULL,
                session_id TEXT,
                tool_name TEXT,
                state TEXT NOT NULL DEFAULT 'pending',
                granted_at REAL,
                expires_at REAL,
                max_uses INTEGER DEFAULT 1,
                uses INTEGER DEFAULT 0,
                approved_executor TEXT,
                auth_version INTEGER,
                delegation_chain TEXT  -- JSON
            );
            CREATE INDEX IF NOT EXISTS idx_scope
            ON approval_tokens(policy, action, session_id, tool_name);
        """)

    def grant(self, scope: ApprovalScope, *, executor: str,
              auth_version: int, ttl: float | None = None,
              max_uses: int = 1) -> ApprovalToken:
        """G1 Guardian APPROVED_FOR_SESSION → 创建 token。"""
        token_id = str(uuid.uuid4())
        now = time.time()
        expires_at = now + ttl if ttl else None
        self._conn.execute(
            "INSERT INTO approval_tokens (...) VALUES (...)",
            (token_id, scope.policy, scope.action, scope.session_id,
             scope.tool_name, TokenState.GRANTED, now, expires_at,
             max_uses, 0, executor, auth_version, "[]"))
        self._conn.commit()
        return ApprovalToken(token_id, scope, TokenState.GRANTED, now,
                           expires_at, max_uses, 0, executor, auth_version)

    def verify(self, scope: ApprovalScope, executor: str,
               auth_version: int) -> bool:
        """检查是否有有效 token(未过期/未消费完/executor 匹配/auth 版本一致)。"""
        row = self._conn.execute(
            "SELECT * FROM approval_tokens WHERE policy=? AND action=? "
            "AND (session_id=? OR session_id IS NULL) "
            "AND (tool_name=? OR tool_name IS NULL) "
            "AND state='granted' ORDER BY granted_at DESC LIMIT 1",
            (scope.policy, scope.action, scope.session_id, scope.tool_name)).fetchone()
        if not row:
            return False
        # 检查过期
        if row["expires_at"] and time.time() > row["expires_at"]:
            self._set_state(row["token_id"], TokenState.EXPIRED)
            return False
        # 检查 auth 版本
        if row["auth_version"] != auth_version:
            return False  # 授权版本变更,旧 token 失效
        # 检查 executor
        if row["approved_executor"] != executor:
            return False  # 不同执行者
        # 检查 max_uses
        if row["uses"] >= row["max_uses"]:
            return False  # 已用完
        return True

    def consume(self, scope: ApprovalScope, executor: str,
                auth_version: int) -> ConsumeResult:
        """消费 token(原子;重放被拒)。"""
        # 原子 UPDATE:uses+1,到 max_uses → CONSUMED
        cursor = self._conn.execute(
            "UPDATE approval_tokens SET uses = uses + 1, "
            "state = CASE WHEN uses + 1 >= max_uses THEN 'consumed' ELSE state END "
            "WHERE token_id = (SELECT token_id FROM approval_tokens "
            "WHERE policy=? AND action=? AND state='granted' "
            "AND (session_id=? OR session_id IS NULL) "
            "AND approved_executor=? AND auth_version=? "
            "AND uses < max_uses LIMIT 1)",
            (scope.policy, scope.action, scope.session_id,
             executor, auth_version))
        self._conn.commit()
        if cursor.rowcount == 0:
            return ConsumeResult.NOT_FOUND
        return ConsumeResult.CONSUMED

    def revoke(self, token_id: str, reason: str) -> None:
        """撤销 token + 审计。"""
        self._conn.execute(
            "UPDATE approval_tokens SET state='revoked' WHERE token_id=?",
            (token_id,))
        self._conn.commit()
        # 审计日志
        ...

    def invalidate_all(self, session_id: str) -> int:
        """G1 授权版本变更 → 失效该会话所有 token。"""
        cursor = self._conn.execute(
            "UPDATE approval_tokens SET state='expired' "
            "WHERE session_id=? AND state='granted'",
            (session_id,))
        self._conn.commit()
        return cursor.rowcount

    def delegate(self, token_id: str, to_actor: str,
                 to_session_id: str, reason: str) -> None:
        """main → subagent 委托:追加委托链。"""
        hop = DelegationHop(actor=to_actor, session_id=to_session_id, reason=reason)
        # 追加到 delegation_chain JSON
        ...
```

### 接入点

```python
# agent/middlewares/humanInTheLoop/approval.py — smart_approve 结果持久化

# 在 decide_approval() 返回 APPROVED_FOR_SESSION 后:
if decision == ReviewDecision.APPROVED_FOR_SESSION:
    ledger.grant(
        scope=ApprovalScope(policy=rule_name, action=action_type,
                           session_id=session_id, tool_name=tool_name),
        executor=session_id,
        auth_version=auth_state.version,
        ttl=guardian_config.get("token_ttl", 3600),
        max_uses=guardian_config.get("token_max_uses", 1))
```

```python
# agent/middlewares/humanInTheLoop/core.py — 工具调用前

def _before_tool_dispatch(self, tool_name, tool_args, session_id):
    # 1. 先 verify token(命中 → 跳过审查)
    scope = ApprovalScope(policy="*", action="tool_call",
                         session_id=session_id, tool_name=tool_name)
    if ledger.verify(scope, executor=session_id, auth_version=auth.version):
        return  # 有有效 token,跳过 Guardian 审查
    # 2. 未命中 → 走 Guardian decide_approval()
    ...
    # 3. 调用时 consume
    ledger.consume(scope, executor=session_id, auth_version=auth.version)
```

### config

```python
# config/features/agent_side/guardian.py 增加:
"approval_token_enabled": False,
"approval_token_ttl": 3600,           # 秒
"approval_token_max_uses": 1,         # 1=一次性
"approval_token_require_executor_match": True,
```

---

## 实现步骤

- [ ] Step 1: `approval_tokens.py` — TokenState + ConsumeResult + ApprovalScope + ApprovalToken + DelegationHop
- [ ] Step 2: `ApprovalTokenLedger` — SQLite schema + grant/verify/consume/revoke/invalidate_all/delegate
- [ ] Step 3: 接入 G1 `decide_approval()` — APPROVED_FOR_SESSION → grant
- [ ] Step 4: 接入 `core.py` — verify before dispatch → 跳过审查;consume on dispatch
- [ ] Step 5: 接入 `authorization.py` — on_user_input → invalidate_all
- [ ] Step 6: 委托链 — subagent spawn 时 delegate
- [ ] Step 7: config 字段

## 测试

- [ ] 5 态生命周期: Pending→Granted→Consumed;Expired;Revoked
- [ ] 作用域匹配: policy/action/session/tool 匹配;跨作用域 SCOPE_MISMATCH
- [ ] 一次性消费: max_uses=1 消费后 CONSUMED;max_uses=3 可消费 3 次
- [ ] executor 校验: 不同 executor → UNAUTHORIZED_DELEGATE
- [ ] auth 版本: 版本变更后 verify 返回 False
- [ ] 委托链: main→child delegate;child 消费时验证
- [ ] invalidate_all: 新用户输入 → 会话所有 token 失效
- [ ] revoke: 撤销 + 审计日志
- [ ] 并发消费: 两个并发 consume 只有一个成功(原子 UPDATE)
- [ ] FSM: scope × state × executor × auth_version × max_uses × expected
