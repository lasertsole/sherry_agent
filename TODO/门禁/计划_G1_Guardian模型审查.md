# G1 — Guardian 逐 action 模型审查

> 优先级: P0 | 依赖: G2(策略引擎)、G7(approval token)、G3(denial 熔断)

---

## Before(现状)

### 当前代码

**`agent/middlewares/humanInTheLoop/approval.py:443-470`** — `smart_approve()`:
```python
def smart_approve(self, command: str) -> SmartApprovalResult:
    llm = self.config.smart_approval_llm
    if llm is None:
        return SmartApprovalResult.ESCALATE
    try:
        response = llm.invoke(
            f"Assess the risk of this shell command on a scale of "
            f"safe/suspicious/dangerous. Reply with ONLY one word.\n\n"
            f"Command: {command}"
        )
        text = str(response).strip().lower()
        if "safe" in text:
            return SmartApprovalResult.APPROVE
        if "dangerous" in text:
            return SmartApprovalResult.DENY
        return SmartApprovalResult.ESCALATE
    except Exception:
        logger.exception("Smart approval LLM call failed, escalating")
        return SmartApprovalResult.ESCALATE
```

**`agent/middlewares/humanInTheLoop/types.py:126-132`** — `SmartApprovalResult`:
```python
class SmartApprovalResult(StrEnum):
    APPROVE = "approve"
    DENY = "deny"
    ESCALATE = "escalate"
```

**`agent/middlewares/humanInTheLoop/types.py:220-260`** — `HitlConfig` 关键字段:
```python
@dataclass
class HitlConfig:
    mode: ApprovalMode = ApprovalMode.SMART
    smart_approval_llm: Any | None = None
    yolo_mode: bool = False
    timeout: int = 60
    # ...（无 review context / retry / denial tracking / authorization version）
```

### 当前行为

1. 审查 LLM 只收到**命令字符串**,无上下文(无对话历史、无权限信息、无工具信任链、无历史审查记录)
2. 审查结果只有 3 态(APPROVE/DENY/ESCALATE),无"会话级批准"无"策略修正"
3. 审查失败直接 ESCALATE,**无重试**
4. 无 denial 计数,连续被拒不熔断
5. 无授权版本追踪,新用户输入后旧审批仍有效
6. 审查 prompt 是硬编码英文,无 token 预算控制

### 当前文件结构

```
agent/middlewares/humanInTheLoop/
  ├─ __init__.py
  ├─ approval.py          ← smart_approve() 在此(:443)
  ├─ approval_scope.py
  ├─ approval_store.py
  ├─ core.py              ← HITL 中间件主体
  ├─ detection.py
  ├─ gates.py
  ├─ interrupts.py
  ├─ strategies.py
  └─ types.py             ← SmartApprovalResult + HitlConfig
```

---

## After(目标态)

### 新增文件

```
agent/middlewares/humanInTheLoop/guardian/
  ├─ __init__.py
  ├─ context_builder.py    ← 审查上下文组装(多源证据)
  ├─ enforcement.py        ← 证据 token 预算截断
  ├─ authorization.py      ← 授权版本追踪
  ├─ decision.py           ← decide_approval() 分层决策
  ├─ retry.py              ← 审查模型重试 + 退避
  ├─ trusted_provenance.py ← 工具/技能 provenance 元数据
  └─ async_scorer.py       ← 异步预评分(可选)
```

### 修改文件

- `agent/middlewares/humanInTheLoop/types.py` — 扩展 `SmartApprovalResult` → `ReviewDecision`(7 态)
- `agent/middlewares/humanInTheLoop/approval.py` — `smart_approve()` 改调 `decide_approval()`
- `config/features/agent_side/guardian.py` — 新建 GuardianConfig TypedDict
- `config/features/__init__.py` — 注册 GUARDIAN 配置

---

## 详细设计

### 1. ReviewDecision(types.py 扩展)

```python
# agent/middlewares/humanInTheLoop/types.py — 替换 SmartApprovalResult

class ReviewDecision(StrEnum):
    """Guardian 审查结果(7 态)。"""
    APPROVED = "approved"                          # 单次批准,下次再问
    APPROVED_FOR_SESSION = "approved_for_session"  # 会话级批准(同命令不再问,直到授权版本变更)
    APPROVED_POLICY_AMENDMENT = "approved_policy_amendment"  # 批准并更新策略规则(G2 ExecPolicy.add_amendment)
    DENIED = "denied"                              # 拒绝
    TIMED_OUT = "timed_out"                        # 审查超时
    ABORT = "abort"                                # 取消(turn 中断,由 G3 熔断触发)
    ESCALATE = "escalate"                          # 升级到用户人工审批
```

**兼容**: `SmartApprovalResult.APPROVE` → `ReviewDecision.APPROVED`;`.DENY` → `.DENIED`;`.ESCALATE` → `.ESCALATE`。在 `__init__.py` 保留 `SmartApprovalResult = ReviewDecision` 别名。

### 2. GuardianConfig(config/features/agent_side/guardian.py)

```python
# config/features/agent_side/guardian.py — 新建

from typing import TypedDict

class GuardianConfig(TypedDict, total=False):
    """Guardian 审查引擎配置。"""
    enabled: bool                    # 默认 False(启用前 smart_approve 行为不变)
    reviewer_llm_model: str          # 审查模型名(独立于主 LLM,可用更便宜模型)
    max_review_tokens: int           # 审查上下文 token 预算(默认 4096)
    review_timeout: float            # 审查超时秒(默认 15.0 → TIMED_OUT)
    max_review_attempts: int         # 重试次数(默认 2)
    backoff_base_ms: int             # 退避基数(默认 200)
    require_guardian: bool           # 强制审查(即使 yolo_mode)
    async_scorer_enabled: bool       # 异步预评分(默认 False)
    async_scorer_model: str          # 预评分模型(可用最便宜模型)

GUARDIAN: GuardianConfig = {
    "enabled": False,
    "reviewer_llm_model": "",
    "max_review_tokens": 4096,
    "review_timeout": 15.0,
    "max_review_attempts": 2,
    "backoff_base_ms": 200,
    "require_guardian": False,
    "async_scorer_enabled": False,
    "async_scorer_model": "",
}
```

### 3. 审查上下文组装(context_builder.py)

```python
# agent/middlewares/humanInTheLoop/guardian/context_builder.py

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

@dataclass
class ReviewEvidence:
    """单条审查证据。"""
    source: str          # 来源标识("permission" / "transcript" / "trusted_tool" ...)
    content: str         # 证据文本
    priority: int        # 驱逐优先级(低先驱逐:0=最先驱逐,9=最后驱逐)
    required: bool       # True=不可驱逐(截断时保留)

@dataclass
class ReviewContext:
    """组装好的审查上下文。"""
    action: str                    # 被审查的命令/action
    action_type: str               # "exec" / "file_write" / "mcp_call" / "tool_call"
    tool_name: str | None          # 工具名(None=exec 命令)
    session_id: str
    evidence: list[ReviewEvidence] = field(default_factory=list)
    total_tokens: int = 0          # 估算 token 数(4*chars/3 粗估)

class ContextBuilder:
    """从多源组装审查上下文。"""

    def build(
        self,
        action: str,
        action_type: str,
        tool_name: str | None,
        session_id: str,
        *,
        auth_state: "AuthorizationState",
        policy: Any,  # G2 ExecPolicy
    ) -> ReviewContext:
        ctx = ReviewContext(action=action, action_type=action_type,
                           tool_name=tool_name, session_id=session_id)
        # 按优先级从高到低添加证据(required=True 的不会被截断)
        self._add_permission_context(ctx, policy)         # priority=8, required=True
        self._add_trusted_tool(ctx, tool_name)            # priority=7, required=False
        self._add_trusted_skills(ctx, session_id)         # priority=6, required=False
        self._add_previous_reviews(ctx, session_id)       # priority=5, required=False
        self._add_user_messages(ctx, session_id)          # priority=4, required=True
        self._add_retained_instructions(ctx, session_id)  # priority=3, required=False
        self._add_transcript(ctx, session_id)             # priority=2, required=False
        self._add_planned_action(ctx, action)             # priority=9, required=True
        ctx.total_tokens = sum(len(e.content) for e in ctx.evidence) * 4 // 3
        return ctx

    def _add_permission_context(self, ctx: ReviewContext, policy: Any) -> None:
        """当前权限模式 + denied paths/globs + sandbox 范围。"""
        # 从 G2 ExecPolicy 取 denied paths
        # 从 G9 PermissionMode 取当前模式
        content = f"Permission mode: {policy.active_mode}\n"
        if policy.denied_paths:
            content += f"Denied paths: {', '.join(policy.denied_paths)}\n"
        ctx.evidence.append(ReviewEvidence(
            source="permission", content=content, priority=8, required=True))

    def _add_trusted_tool(self, ctx: ReviewContext, tool_name: str | None) -> None:
        """工具 provenance:来源、版本、hash。"""
        if tool_name is None:
            return
        provenance = TrustedProvenance.get(tool_name)
        if provenance:
            content = f"Tool {tool_name}: source={provenance.source}, "
            content += f"version={provenance.version}, hash={provenance.hash[:16]}"
            ctx.evidence.append(ReviewEvidence(
                source="trusted_tool", content=content, priority=7, required=False))

    def _add_trusted_skills(self, ctx: ReviewContext, session_id: str) -> None:
        """当前会话激活的技能及其信任状态。"""
        # 从 runtime.state_register_mem 读 session 的激活技能
        # 从 skills/loader.py 取 skill 来源(builtin/plugin/user)
        ...

    def _add_previous_reviews(self, ctx: ReviewContext, session_id: str) -> None:
        """最近 8 次审查记录(决策 + 理由)。"""
        reviews = auth_state.get_recent_reviews(session_id, limit=8)
        if reviews:
            content = "Previous reviews:\n" + "\n".join(
                f"  - {r.action}: {r.decision} ({r.reason})" for r in reviews)
            ctx.evidence.append(ReviewEvidence(
                source="previous_reviews", content=content, priority=5, required=False))

    def _add_user_messages(self, ctx: ReviewContext, session_id: str) -> None:
        """当前 turn 用户输入(授权来源)。"""
        # 从 context_engine.store.core 取最新用户消息
        ...

    def _add_retained_instructions(self, ctx: ReviewContext, session_id: str) -> None:
        """system prompt 中的保留指令(安全约束等)。"""
        ...

    def _add_transcript(self, ctx: ReviewContext, session_id: str) -> None:
        """近期对话转录(工具调用 + 结果)。"""
        # 从 context_engine 取最近 N 条消息
        ...

    def _add_planned_action(self, ctx: ReviewContext, action: str) -> None:
        """被审查的 action 本身。"""
        ctx.evidence.append(ReviewEvidence(
            source="planned_action", content=f"Action under review: {action}",
            priority=9, required=True))
```

### 4. token 预算截断(enforcement.py)

```python
# agent/middlewares/humanInTheLoop/guardian/enforcement.py

from .context_builder import ReviewContext, ReviewEvidence

def fit_budget(ctx: ReviewContext, max_tokens: int) -> ReviewContext:
    """截断证据以适应 token 预算。

    策略:
    1. required=True 的证据不可截断
    2. required=False 的按 priority 升序驱逐(低优先级先驱逐)
    3. 仍有剩余的按 priority 升序截断内容(保留前半部分 + 截断标记)
    """
    required = [e for e in ctx.evidence if e.required]
    optional = sorted([e for e in ctx.evidence if not e.required], key=lambda e: e.priority)

    required_tokens = sum(len(e.content) * 4 // 3 for e in required)
    remaining = max_tokens - required_tokens

    kept_optional: list[ReviewEvidence] = []
    for ev in optional:
        ev_tokens = len(ev.content) * 4 // 3
        if remaining >= ev_tokens:
            kept_optional.append(ev)
            remaining -= ev_tokens
        elif remaining > 100:
            # 截断内容保留前半部分
            chars = remaining * 3 // 4
            truncated = ReviewEvidence(
                source=ev.source, content=ev.content[:chars] + "\n[...truncated...]",
                priority=ev.priority, required=False)
            kept_optional.append(truncated)
            remaining = 0
            break
        else:
            break

    ctx.evidence = required + kept_optional
    ctx.total_tokens = sum(len(e.content) for e in ctx.evidence) * 4 // 3
    return ctx
```

### 5. 授权版本追踪(authorization.py)

```python
# agent/middlewares/humanInTheLoop/guardian/authorization.py

from __future__ import annotations
from dataclasses import dataclass, field
from collections import deque
import time

@dataclass
class ReviewRecord:
    """单次审查记录。"""
    action: str
    decision: str
    reason: str
    timestamp: float
    turn_id: int

@dataclass
class AuthorizationState:
    """Per-session 授权版本追踪。

    新用户输入 → 版本+1 → 旧 APPROVED_FOR_SESSION 失效。
    """
    session_id: str
    version: int = 0
    last_user_turn: int = -1
    _reviews: deque[ReviewRecord] = field(default_factory=lambda: deque(maxlen=8))

    def on_user_input(self, turn_id: int) -> None:
        """HITL 中间件在 before_model 检测到新用户输入时调用。"""
        if turn_id != self.last_user_turn:
            self.version += 1
            self.last_user_turn = turn_id

    def record_review(self, action: str, decision: str, reason: str, turn_id: int) -> None:
        self._reviews.append(ReviewRecord(action, decision, reason, time.time(), turn_id))

    def get_recent_reviews(self, session_id: str, limit: int = 8) -> list[ReviewRecord]:
        return list(self._reviews)[-limit:]

    def is_cache_valid(self, granted_version: int) -> bool:
        """检查 APPROVED_FOR_SESSION 缓存是否仍有效。"""
        return granted_version == self.version

# Per-session 状态注册(与现有 module-global dict 模式一致)
_auth_states: dict[str, AuthorizationState] = {}

def get_auth_state(session_id: str) -> AuthorizationState:
    if session_id not in _auth_states:
        _auth_states[session_id] = AuthorizationState(session_id=session_id)
    return _auth_states[session_id]

def clear_auth_state(session_id: str) -> None:
    """Session 结束时清理。"""
    _auth_states.pop(session_id, None)
```

### 6. 分层决策(decision.py)

```python
# agent/middlewares/humanInTheLoop/guardian/decision.py

from __future__ import annotations
from typing import Any
from .context_builder import ContextBuilder, ReviewContext
from .enforcement import fit_budget
from .authorization import AuthorizationState, get_auth_state
from .retry import call_reviewer_with_retry
from ..types import ReviewDecision, HitlConfig

def decide_approval(
    action: str,
    action_type: str,
    tool_name: str | None,
    session_id: str,
    *,
    config: HitlConfig,
    policy: Any,            # G2 ExecPolicy
    guardian_config: Any,   # GuardianConfig
    turn_id: int,
) -> ReviewDecision:
    """Guardian 分层决策。

    路径:
    1. yolo_mode + 非 require_guardian → APPROVED(短路)
    2. ExecPolicy.has_full_access → APPROVED(策略短路)
    3. ApprovalToken(G7)verify 命中 → APPROVED(token 缓存)
    4. 需要 Guardian 审查 → 组装上下文 + 截断 + 调审查模型(带重试)
    5. 审查结果 → 记录 + 创建/消费 token
    """
    auth_state = get_auth_state(session_id)

    # 1. yolo 短路
    if config.yolo_mode and not guardian_config.get("require_guardian", False):
        return ReviewDecision.APPROVED

    # 2. 策略短路(G2 ExecPolicy)
    if hasattr(policy, "has_full_access") and policy.has_full_access(action):
        return ReviewDecision.APPROVED

    # 3. Token 缓存(G7 ApprovalTokenLedger)
    # — G7 实现后接入,当前跳过
    # from ...approval_tokens import verify_token
    # if verify_token(scope, executor=session_id):
    #     return ReviewDecision.APPROVED

    # 4. 需要审查
    if not guardian_config.get("enabled", False):
        # Guardian 未启用 → 回退到现有 smart_approve 行为
        return ReviewDecision.ESCALATE

    builder = ContextBuilder()
    ctx = builder.build(action, action_type, tool_name, session_id,
                       auth_state=auth_state, policy=policy)
    ctx = fit_budget(ctx, guardian_config.get("max_review_tokens", 4096))

    decision = call_reviewer_with_retry(
        ctx, guardian_config, turn_id=turn_id, session_id=session_id)

    # 5. 记录审查 + 授权
    auth_state.record_review(action, decision, "guardian_review", turn_id)
    if decision == ReviewDecision.APPROVED_FOR_SESSION:
        auth_state.version  # token 创建时用当前版本
    return decision
```

### 7. 重试预算(retry.py)

```python
# agent/middlewares/humanInTheLoop/guardian/retry.py

from __future__ import annotations
import asyncio
import random
import time
from .context_builder import ReviewContext
from ..types import ReviewDecision

MAX_REVIEW_ATTEMPTS = 2
BASE_BACKOFF_MS = 200

# 不重试的错误类型(熔断/预算耗尽/策略违规)
NO_RETRY_ERRORS = frozenset({
    "TooManyDenials",
    "ContextWindowExceeded",
    "SessionBudgetExceeded",
    "PolicyViolation",
    "ParseError",          # 审查模型返回无法解析
})

async def call_reviewer_with_retry(
    ctx: ReviewContext,
    guardian_config: dict,
    *,
    turn_id: int,
    session_id: str,
) -> ReviewDecision:
    """调审查模型,带重试 + 退避。

    不重试: TooManyDenials(G3 熔断)/ ContextWindowExceeded / ParseError
    重试: 超时 / rate limit / 5xx / 网络错误
    """
    from models.LLMs.auxiliary_llm import build_auxiliary_llm

    reviewer_model = guardian_config.get("reviewer_llm_model", "")
    timeout = guardian_config.get("review_timeout", 15.0)
    max_attempts = guardian_config.get("max_review_attempts", MAX_REVIEW_ATTEMPTS)
    backoff_base = guardian_config.get("backoff_base_ms", BASE_BACKOFF_MS)

    llm = build_auxiliary_llm(reviewer_model) if reviewer_model else None
    if llm is None:
        return ReviewDecision.ESCALATE

    prompt = _build_review_prompt(ctx)

    for attempt in range(max_attempts):
        try:
            response = await asyncio.wait_for(
                _invoke_reviewer(llm, prompt), timeout=timeout)
            decision = _parse_review_response(response)
            return decision
        except asyncio.TimeoutError:
            if attempt + 1 < max_attempts:
                delay = (backoff_base * (2 ** attempt)) / 1000 + random.uniform(0, 0.05)
                await asyncio.sleep(delay)
            else:
                return ReviewDecision.TIMED_OUT
        except ReviewerParseError:
            # ParseError 不重试
            return ReviewDecision.ESCALATE
        except Exception as e:
            error_kind = _classify_error(e)
            if error_kind in NO_RETRY_ERRORS:
                return ReviewDecision.DENIED
            if attempt + 1 < max_attempts:
                delay = (backoff_base * (2 ** attempt)) / 1000 + random.uniform(0, 0.05)
                await asyncio.sleep(delay)
            else:
                return ReviewDecision.ESCALATE
    return ReviewDecision.ESCALATE

def _build_review_prompt(ctx: ReviewContext) -> str:
    """组装审查 prompt(证据 + action + 决策指令)。"""
    lines = ["You are a security reviewer. Decide if the action is safe."]
    lines.append("Context evidence:")
    for ev in ctx.evidence:
        lines.append(f"[{ev.source}] {ev.content}")
    lines.append(f"\nAction under review: {ctx.action} (type: {ctx.action_type})")
    lines.append("\nReply with JSON: {\"decision\": \"approved\"|\"denied\"|\"approved_for_session\", \"reason\": \"...\"}")
    return "\n".join(lines)

async def _invoke_reviewer(llm: Any, prompt: str) -> str:
    """调审查 LLM(异步)。"""
    # 使用 llm.ainvoke 或 llm.invoke(asyncio.to_thread)
    response = llm.invoke(prompt)
    return str(response)

def _parse_review_response(response: str) -> ReviewDecision:
    """解析审查模型响应(JSON)。"""
    import json
    try:
        result = json.loads(response)
        decision = result.get("decision", "").lower()
        mapping = {
            "approved": ReviewDecision.APPROVED,
            "denied": ReviewDecision.DENIED,
            "approved_for_session": ReviewDecision.APPROVED_FOR_SESSION,
        }
        if decision in mapping:
            return mapping[decision]
        raise ReviewerParseError(f"Unknown decision: {decision}")
    except (json.JSONDecodeError, KeyError):
        raise ReviewerParseError(f"Cannot parse: {response[:100]}")

class ReviewerParseError(Exception): ...

def _classify_error(e: Exception) -> str:
    """分类异常决定是否重试。"""
    if "rate" in str(e).lower():
        return "RateLimit"
    if "timeout" in str(e).lower():
        return "Timeout"
    return "Unknown"
```

### 8. 工具/技能 provenance(trusted_provenance.py)

```python
# agent/middlewares/humanInTheLoop/guardian/trusted_provenance.py

from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True)
class ToolProvenance:
    """工具来源信任元数据。"""
    tool_name: str
    source: str           # "builtin" / "mcp:<server>" / "wasm:<module>" / "plugin:<id>"
    version: str          # 版本号(builtin=sherry版本; mcp=server版本)
    hash: str             # 内容 hash(前 32 字符)
    trusted: bool         # 是否来自可信源(builtin=True; mcp/wasm 取决于签名验证 G6)

# 工具 provenance 注册表(build_main_tools 时填充)
_provenance: dict[str, ToolProvenance] = {}

def register(tool_name: str, source: str, version: str, content_hash: str, trusted: bool) -> None:
    _provenance[tool_name] = ToolProvenance(tool_name, source, version, content_hash[:32], trusted)

def get(tool_name: str) -> ToolProvenance | None:
    return _provenance.get(tool_name)
```

### 9. 改造 smart_approve(approval.py)

```python
# agent/middlewares/humanInTheLoop/approval.py:443 — 改造后

def smart_approve(self, command: str) -> ReviewDecision:
    """Guardian 审查(兼容旧 API)。

    GuardianConfig.enabled=False 时回退到原有行为(直接 ESCALATE)。
    enabled=True 时走 decide_approval() 分层决策。
    """
    from agent.middlewares.humanInTheLoop.guardian.decision import decide_approval
    from config.features.agent_side.guardian import GUARDIAN as guardian_config

    if not guardian_config.get("enabled", False):
        # 未启用 → 原 smart_approve 行为
        llm = self.config.smart_approval_llm
        if llm is None:
            return ReviewDecision.ESCALATE
        # ... 原有逻辑保留 ...

    return decide_approval(
        action=command,
        action_type="exec",
        tool_name=None,
        session_id=self._session_id,
        config=self.config,
        policy=self._exec_policy,     # G2 ExecPolicy 实例
        guardian_config=guardian_config,
        turn_id=self._turn_id,
    )
```

---

## 实现步骤

### Step 1: 创建 guardian/ 子包骨架
- [ ] `mkdir agent/middlewares/humanInTheLoop/guardian/`
- [ ] `__init__.py` 导出公共 API(`decide_approval` / `ReviewContext` / `AuthorizationState`)
- [ ] 创建空 `context_builder.py` / `enforcement.py` / `authorization.py` / `decision.py` / `retry.py` / `trusted_provenance.py`

### Step 2: 扩展 ReviewDecision
- [ ] `types.py:126` — `SmartApprovalResult` → `ReviewDecision`(7 值)
- [ ] `__init__.py` — 加 `SmartApprovalResult = ReviewDecision` 兼容别名
- [ ] 跑既有 HITL 测试确认兼容(3 值 → 7 值不改行为)

### Step 3: 实现 trusted_provenance.py
- [ ] `ToolProvenance` dataclass + `register()` / `get()` + `_provenance` dict
- [ ] `agent/tools/__init__.py::build_main_tools()` 末尾调 `register()` 填充每个工具 provenance
- [ ] builtin 工具 `trusted=True`;mcp/wasm 工具 `trusted` 取决于 G6 签名验证(未实现前 `trusted=False`)

### Step 4: 实现 authorization.py
- [ ] `AuthorizationState` + `ReviewRecord` + per-session `_auth_states` dict
- [ ] `on_user_input()` / `record_review()` / `get_recent_reviews()` / `is_cache_valid()` / `clear_auth_state()`
- [ ] 接入 HITL 中间件 `core.py` 的 `before_model`:检测新用户输入 → `auth_state.on_user_input(turn_id)`

### Step 5: 实现 context_builder.py
- [ ] `ReviewEvidence` + `ReviewContext` dataclass
- [ ] `ContextBuilder.build()` + 8 个 `_add_*` 方法
- [ ] `_add_permission_context`: 从 G2 ExecPolicy 取 denied paths + 当前权限模式
- [ ] `_add_trusted_tool`: 从 `trusted_provenance.get()` 取 provenance
- [ ] `_add_trusted_skills`: 从 `runtime.state_register_mem` 读激活技能
- [ ] `_add_previous_reviews`: 从 `auth_state.get_recent_reviews()` 取
- [ ] `_add_user_messages`: 从 `context_engine.store.core` 取最新用户消息
- [ ] `_add_retained_instructions`: 从 `workspace/prompt_builder` 取 system prompt 安全段
- [ ] `_add_transcript`: 从 `context_engine.store.core` 取最近 N 条消息
- [ ] `_add_planned_action`: action 本身

### Step 6: 实现 enforcement.py
- [ ] `fit_budget(ctx, max_tokens)` — required 不可截断 + optional 按 priority 驱逐 + 截断标记

### Step 7: 实现 retry.py
- [ ] `call_reviewer_with_retry()` — 重试 + 退避 + NO_RETRY_ERRORS
- [ ] `_build_review_prompt()` — JSON 输出格式
- [ ] `_parse_review_response()` — JSON 解析 + ReviewerParseError
- [ ] `_classify_error()` — 错误分类
- [ ] 接入 `models/LLMs/auxiliary_llm.py::build_auxiliary_llm()` 获取审查模型

### Step 8: 实现 decision.py
- [ ] `decide_approval()` — 5 层决策路径(yolo 短路 → 策略短路 → token 缓存 → Guardian 审查 → 记录)
- [ ] 接入 G2 ExecPolicy(`policy.has_full_access()`)
- [ ] 接入 G7 ApprovalToken(verify → APPROVED;G7 实现后接入,当前注释)

### Step 9: 改造 smart_approve()
- [ ] `approval.py:443` — `smart_approve()` 改调 `decide_approval()`(GuardianConfig.enabled=False 时保留原行为)
- [ ] 返回类型 `SmartApprovalResult` → `ReviewDecision`

### Step 10: config 注册
- [ ] `config/features/agent_side/guardian.py` — GuardianConfig TypedDict + GUARDIAN 常量
- [ ] `config/features/__init__.py` — 导入注册

### Step 11: Session 清理
- [ ] `agent/middlewares/humanInTheLoop/core.py` 的 `after_agent`:调 `clear_auth_state(session_id)` 清理

---

## 测试

### 单元测试(tests/agent/middlewares/humanInTheLoop/guardian/)

**test_review_decision.py**:
- [ ] 7 个值的序列化(`ReviewDecision.APPROVED` == `"approved"`)
- [ ] 兼容别名 `SmartApprovalResult.APPROVE == ReviewDecision.APPROVED`

**test_context_builder.py**:
- [ ] `build()` 返回 ReviewContext 含 8+ 条 evidence
- [ ] permission context 含 denied paths
- [ ] trusted_tool 在 tool_name=None 时不添加
- [ ] planned_action priority=9 required=True

**test_enforcement.py**:
- [ ] required=True 不被驱逐
- [ ] optional 按 priority 升序驱逐(低先驱逐)
- [ ] 截断后总 token ≤ max_tokens
- [ ] 截断内容有 `[...truncated...]` 标记

**test_authorization.py**:
- [ ] `on_user_input(turn=1)` → version=1
- [ ] 同 turn 再调 → version 不变
- [ ] `on_user_input(turn=2)` → version=2
- [ ] `is_cache_valid(granted_version=1)` 在 version=2 时返回 False
- [ ] `record_review()` 后 `get_recent_reviews()` 返回记录
- [ ] deque maxlen=8(第 9 条挤掉第 1 条)

**test_retry.py**:
- [ ] 成功 → 返回 decision(不重试)
- [ ] 超时 × 2 → TIMED_OUT
- [ ] ReviewerParseError → ESCALATE(不重试)
- [ ] RateLimit → 重试(退避 200ms → 400ms)
- [ ] NO_RETRY_ERRORS(DENIED) → 不重试
- [ ] `_build_review_prompt()` 含 evidence + JSON 指令
- [ ] `_parse_review_response("approved")` → APPROVED
- [ ] `_parse_review_response("garbage")` → ReviewerParseError

**test_trusted_provenance.py**:
- [ ] `register()` + `get()` 往返
- [ ] hash 截断到 32 字符
- [ ] 未注册工具 → None

### 集成测试

**test_guardian_decision_integration.py**:
- [ ] yolo_mode=True + require_guardian=False → APPROVED(短路)
- [ ] policy.has_full_access=True → APPROVED(策略短路)
- [ ] GuardianConfig.enabled=False → ESCALATE(回退)
- [ ] GuardianConfig.enabled=True + mock reviewer → APPROVED → 工具执行
- [ ] mock reviewer → DENIED → 工具跳过 + 系统消息
- [ ] mock reviewer → APPROVED_FOR_SESSION → 第二次同 action 跳过审查(授权版本不变)
- [ ] APPROVED_FOR_SESSION 后新用户输入 → 版本+1 → 第三次同 action 重新审查

### FSM 矩阵(test_guardian_decision_fsm.py, `-m fsm`)

状态: yolo_mode × require_guardian × policy_full_access × guardian_enabled × reviewer_result
预期: APPROVED / DENIED / ESCALATE / TIMED_OUT / APPROVED_FOR_SESSION
