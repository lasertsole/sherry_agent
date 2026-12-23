# G3 — Denial 熔断(连续拒绝中断)

> 优先级: P0 | 依赖: G1(ReviewDecision.Denied)、B29(先修 precheck 无锁竞态)

---

## Before(现状)

### 当前代码

**`agent/middlewares/tool_guardrails/core.py:99-129`** — `_TurnGuardrailState`:
```python
class _TurnGuardrailState:
    blocked_tools: set[str] = field(default_factory=set)
    halt_decision: GuardrailAction | None = None
    turn_tool_calls: int = 0
    # Per-tool consecutive identical results for NON-idempotent tools
    # Per-tool consecutive identical signatures
```

**`agent/middlewares/tool_guardrails/core.py:480-489`** — PATHOLOGY_DETECTORS:
```python
PATHOLOGY_DETECTORS: tuple[PathologyDetector, ...] = (
    ExactFailureDetector(),
    SameToolFailureDetector(),
    NoProgressDetector(),
    PingPongDetector(),
    ArgumentChurnDetector(),
    ResultRepetitionDetector(),
    SignatureRepetitionDetector(),
    RecoveryEscalationDetector(),
)
```

**`agent/middlewares/tool_guardrails/core.py:800-840`** — circuit breaker:
```python
# BLOCK 消息
f"🚫 Tool [{tool_name}] has been BLOCKED due to {pathology} ({count} occurrences)"
# HALT 消息
f"🔴 Agent halted: tool [{tool_name}] triggered circuit breaker due to {pathology}"
```

**`agent/middlewares/tool_guardrails/core.py:886`** — `_wrap_tool_call_impl` 持 `_state_lock`:
```python
with self._state_lock(session_id):
    # POST-check 修改 gs
```

**`agent/middlewares/tool_guardrails/core.py:1290,1316`** — precheck **无锁**:
```python
def wrap_tool_call(self, ...):
    self._wrap_tool_call_precheck(request)  # 无 with self._state_lock
```

### 当前行为

1. **circuit breaker 检测的是工具行为病理**(重复失败/无进展/ping-pong/参数翻搅/结果重复/签名重复/恢复升级),**不是 denial 计数**
2. **无 denial 计数**:Guardian(如果实现)返回 DENIED 时,不计入任何计数器
3. **无连续拒绝熔断**:连续 N 次被拒不触发 turn 中断
4. **无滑窗拒绝率**:无"50 次审查中 10 次拒绝"的窗口检测
5. **无分级阈值**:无标准(3 连拒)vs strict(1 连拒)的阈值配置
6. **B29 竞态**:precheck 路径 `_wrap_tool_call_precheck` 修改 `gs.turn_tool_calls`/`gs.halt_decision`/`gs.blocked_tool_repeats` 时**不持 `_state_lock`** —— 并行工具调用时真实线程竞态

### 当前文件结构

```
agent/middlewares/tool_guardrails/
  └─ core.py    ← 1329 行,_TurnGuardrailState + 9 检测器 + 编排器全在此
```

---

## After(目标态)

### 新增文件

```
agent/middlewares/humanInTheLoop/guardian/
  └─ circuit_breaker.py    ← DenialCircuitBreaker(per-session denial 计数 + 熔断)
```

### 修改文件

- `agent/middlewares/tool_guardrails/core.py` — 修 B29(precheck 加锁)+ 加 DenialCircuitBreakerDetector
- `config/features/agent_side/guardian.py` — 加 denial 熔断配置字段

---

## 详细设计

### 1. DenialCircuitBreaker(circuit_breaker.py)

```python
# agent/middlewares/humanInTheLoop/guardian/circuit_breaker.py

from __future__ import annotations
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum

class CircuitBreakerState(StrEnum):
    OK = "ok"
    TRIGGERED_CONSECUTIVE = "triggered_consecutive"   # 连续拒绝触发
    TRIGGERED_WINDOW = "triggered_window"              # 滑窗拒绝率触发

@dataclass
class DenialCircuitBreaker:
    """Per-session denial 计数 + 熔断。

    标准阈值: 3 连续拒绝 或 50 中 10 拒绝 → 触发
    strict 阈值: 1 连续拒绝 或 1-in-50 → 触发
    """
    consecutive_denials: int = 0
    recent_reviews: deque[bool] = field(default_factory=lambda: deque(maxlen=50))
    # True = denied, False = approved/other

    # 阈值(从 config 读取,这里给默认值)
    max_consecutive: int = 3       # 标准;strict=1
    max_in_window: int = 10        # 标准;strict=1
    window_size: int = 50
    triggered: bool = False       # 熔断后锁定直到 reset

    def on_review(self, decision: str) -> CircuitBreakerState:
        """每次 Guardian 审查返回后调用。

        Args:
            decision: ReviewDecision 值("approved"/"denied"/"approved_for_session"/...)
        Returns:
            CircuitBreakerState.OK = 正常;TRIGGERED_* = 熔断
        """
        if self.triggered:
            return CircuitBreakerState.TRIGGERED_CONSECUTIVE  # 已熔断,保持

        is_denial = decision == "denied"
        self.recent_reviews.append(is_denial)

        if is_denial:
            self.consecutive_denials += 1
        else:
            self.consecutive_denials = 0

        # 检查连续阈值
        if self.consecutive_denials >= self.max_consecutive:
            self.triggered = True
            return CircuitBreakerState.TRIGGERED_CONSECUTIVE

        # 检查滑窗阈值
        denied_in_window = sum(self.recent_reviews)
        if denied_in_window >= self.max_in_window:
            self.triggered = True
            return CircuitBreakerState.TRIGGERED_WINDOW

        return CircuitBreakerState.OK

    def reset(self) -> None:
        """新 turn 开始时重置。"""
        self.consecutive_denials = 0
        self.recent_reviews.clear()
        self.triggered = False

# Per-session 实例
_breakers: dict[str, DenialCircuitBreaker] = {}

def get_breaker(session_id: str) -> DenialCircuitBreaker:
    if session_id not in _breakers:
        config = _load_config()
        _breakers[session_id] = DenialCircuitBreaker(
            max_consecutive=config.get("denial_breaker_max_consecutive", 3),
            max_in_window=config.get("denial_breaker_max_in_window", 10),
        )
    return _breakers[session_id]

def clear_breaker(session_id: str) -> None:
    _breakers.pop(session_id, None)

def _load_config() -> dict:
    from config.features.agent_side.guardian import GUARDIAN
    return GUARDIAN
```

### 2. config/features/agent_side/guardian.py 增加字段

```python
# 在 GuardianConfig TypedDict 中增加:
class GuardianConfig(TypedDict, total=False):
    # ... 既有字段 ...
    denial_breaker_max_consecutive: int   # 默认 3;strict 模式=1
    denial_breaker_max_in_window: int     # 默认 10;strict 模式=1
    denial_breaker_window_size: int       # 默认 50
    denial_breaker_strict_mode: bool      # 默认 False;True 时阈值=1/1

GUARDIAN: GuardianConfig = {
    # ... 既有默认值 ...
    "denial_breaker_max_consecutive": 3,
    "denial_breaker_max_in_window": 10,
    "denial_breaker_window_size": 50,
    "denial_breaker_strict_mode": False,
}
```

### 3. B29 修复(precheck 加锁)

```python
# agent/middlewares/tool_guardrails/core.py — 修改 wrap_tool_call / awrap_tool_call

def wrap_tool_call(self, request, ...):
    # 修复 B29: precheck 也持锁
    session_id = self._get_session_id_from_request(request)
    with self._state_lock(session_id):
        self._wrap_tool_call_precheck(request)  # 现在持锁
    # POST-check 原有逻辑(已持锁)
    ...

async def awrap_tool_call(self, request, ...):
    session_id = self._get_session_id_from_request(request)
    with self._state_lock(session_id):
        await self._wrap_tool_call_precheck(request)  # 现在持锁
    ...
```

### 4. DenialCircuitBreakerDetector(加入 PATHOLOGY_DETECTORS)

```python
# agent/middlewares/tool_guardrails/core.py — 新增第 10 个检测器

class DenialCircuitBreakerDetector:
    """检测 Guardian denial 熔断状态 → HALT。"""

    def detect(
        self,
        ctx: "PathologyContext",
        action: "GuardrailAction",
    ) -> "GuardrailAction":
        from agent.middlewares.humanInTheLoop.guardian.circuit_breaker import get_breaker
        breaker = get_breaker(ctx.session_id)
        if breaker.triggered:
            return GuardrailAction.HALT
        return action

# 加入 PATHOLOGY_DETECTORS:
PATHOLOGY_DETECTORS: tuple[PathologyDetector, ...] = (
    ExactFailureDetector(),
    SameToolFailureDetector(),
    NoProgressDetector(),
    PingPongDetector(),
    ArgumentChurnDetector(),
    ResultRepetitionDetector(),
    SignatureRepetitionDetector(),
    RecoveryEscalatorDetector(),
    DenialCircuitBreakerDetector(),   # 新增第 10 个
)
```

### 5. 接入 G1 Guardian

```python
# agent/middlewares/humanInTheLoop/guardian/retry.py — call_reviewer_with_retry 返回后

async def call_reviewer_with_retry(ctx, config, ...) -> ReviewDecision:
    # ... 既有审查逻辑 ...
    decision = await _invoke_and_parse(llm, prompt, config)

    # 新增:审查结果记录到熔断器
    from .circuit_breaker import get_breaker
    breaker = get_breaker(ctx.session_id)
    state = breaker.on_review(decision)
    if state != CircuitBreakerState.OK:
        # 熔断 → 返回 ABORT
        return ReviewDecision.ABORT

    return decision
```

```python
# agent/middlewares/humanInTheLoop/guardian/retry.py — NO_RETRY_ERRORS 加 TooManyDenials

NO_RETRY_ERRORS = frozenset({
    "TooManyDenials",           # 熔断触发,不重试
    "ContextWindowExceeded",
    "SessionBudgetExceeded",
    "PolicyViolation",
    "ParseError",
})
```

### 6. HALT 消息(对齐现有风格)

```python
# agent/middlewares/tool_guardrails/core.py — DenialCircuitBreakerDetector 触发 HALT 时的消息

@staticmethod
def _denial_halt_message(session_id: str) -> str:
    from ...humanInTheLoop.guardian.circuit_breaker import get_breaker
    breaker = get_breaker(session_id)
    return (
        f"🔴 Agent halted: Guardian denied {breaker.consecutive_denials} consecutive "
        f"actions (circuit breaker). The model must change its approach or "
        f"explain the blocker to the user."
    )
```

### 7. per-turn 重置

```python
# agent/middlewares/tool_guardrails/core.py — _before_agent_impl

def _before_agent_impl(self, state: AgentState) -> None:
    session_id = state.get("session_id", "")
    # ... 既有状态初始化 ...
    # 新增:重置 denial 熔断器
    from agent.middlewares.humanInTheLoop.guardian.circuit_breaker import get_breaker
    get_breaker(session_id).reset()
```

### 8. session 清理

```python
# agent/middlewares/humanInTheLoop/core.py — after_agent

def aafter_agent(self, state):
    session_id = state.get("session_id", "")
    # ... 既有清理 ...
    from .guardian.circuit_breaker import clear_breaker
    clear_breaker(session_id)
```

---

## 实现步骤

### Step 0: 修 B29(precheck 加锁)—— 前置必须
- [ ] `tool_guardrails/core.py:1290` `wrap_tool_call()` — precheck 加 `with self._state_lock(session_id)`
- [ ] `tool_guardrails/core.py:1316` `awrap_tool_call()` — 同上
- [ ] 跑既有 tool_guardrails 测试确认不死锁

### Step 1: 实现 circuit_breaker.py
- [ ] `CircuitBreakerState` enum(OK / TRIGGERED_CONSECUTIVE / TRIGGERED_WINDOW)
- [ ] `DenialCircuitBreaker` dataclass(consecutive_denials / recent_reviews deque / triggered)
- [ ] `on_review(decision)` — 计数 + 连续阈值 + 滑窗阈值 + 触发锁定
- [ ] `reset()` — per-turn 重置
- [ ] `_breakers` per-session dict + `get_breaker()` / `clear_breaker()`
- [ ] strict 模式(max_consecutive=1, max_in_window=1)

### Step 2: config 增加字段
- [ ] `config/features/agent_side/guardian.py` — 加 4 个 denial_breaker_* 字段
- [ ] `get_breaker()` 从 config 读阈值 + strict_mode 覆盖

### Step 3: 实现 DenialCircuitBreakerDetector
- [ ] `tool_guardrails/core.py` — 新增 `DenialCircuitBreakerDetector` 类
- [ ] 加入 `PATHOLOGY_DETECTORS` tuple(第 10 个)
- [ ] HALT 消息(`_denial_halt_message()`)

### Step 4: 接入 G1 Guardian
- [ ] `guardian/retry.py` — `call_reviewer_with_retry()` 返回前调 `breaker.on_review(decision)`
- [ ] 熔断触发 → 返回 `ReviewDecision.ABORT`
- [ ] `NO_RETRY_ERRORS` 加 `"TooManyDenials"`

### Step 5: per-turn 重置 + session 清理
- [ ] `tool_guardrails/core.py` `_before_agent_impl` — 调 `get_breaker(session_id).reset()`
- [ ] `humanInTheLoop/core.py` `aafter_agent` — 调 `clear_breaker(session_id)`

---

## 测试

### test_circuit_breaker.py
- [ ] 3 次连续 DENIED → TRIGGERED_CONSECUTIVE + triggered=True
- [ ] 2 次 DENIED + 1 次 APPROVED + 1 次 DENIED → consecutive 重置后重新计
- [ ] 10 次 DENIED 在 50 窗口 → TRIGGERED_WINDOW
- [ ] 9 次 DENIED 在 50 窗口 → OK(未到阈值)
- [ ] strict 模式:1 次 DENIED → TRIGGERED_CONSECUTIVE
- [ ] triggered=True 后 on_review 仍返回 TRIGGERED(锁定)
- [ ] reset() → consecutive=0 + recent_reviews 清空 + triggered=False
- [ ] APPROVED_FOR_SESSION 不计为 denial
- [ ] APPROVED 不计为 denial(重置 consecutive)

### test_b29_fix.py
- [ ] 并行 `wrap_tool_call` × 2 修改 `gs.turn_tool_calls` → 无竞态(计数正确)
- [ ] precheck 持锁不死锁(同 session 顺序执行)

### test_denial_detector.py
- [ ] breaker.triggered=True → DenialCircuitBreakerDetector 返回 HALT
- [ ] breaker.triggered=False → 返回原 action(不阻断)

### test_guardian_circuit_breaker_integration.py
- [ ] mock reviewer 返回 DENIED × 3 → call_reviewer_with_retry 返回 ABORT
- [ ] mock reviewer 返回 DENIED × 2 + APPROVED × 1 → 不熔断
- [ ] ABORT 后 turn 中断(`_halted_terminal` 返回 AIMessage)

### FSM 矩阵(`-m fsm`)
- [ ] consecutive × window_denied × strict_mode × expected_state × expected_action
