# 计划：对齐 ZCode microcompact 时间过期——会话级空闲触发

- 建档日期：2026-12-09
- 状态：**待执行**（替换 `计划_对齐ZCode_microcompact时间过期_20261209.md`）
- 前置：`计划_对齐ZCode_层2_microcompact按组保留_20261209.md`
- 目标：对齐 ZCode 的 microcompact 时间触发——会话空闲超过阈值时触发工具结果清除
- ZCode 机制：不是定时器、不是 per-tool-result 时间戳，是 per-LLM-call 的会话级空闲检查

---

## 0. ZCode 实际机制（已核实）

### 触发逻辑

```js
// ZCode: resolveMicrocompactTrigger
let idleMinutes = config.idleThresholdMinutes ?? 60;  // 默认 60 分钟
if (lastAssistantCompletedAtMs !== undefined
    && (nowMs ?? Date.now()) - lastAssistantCompletedAtMs > idleMinutes * 60000)
  return "TimeBased";
if (thresholdTokens !== undefined && estimatedTokenCount >= thresholdTokens)
  return "TokenPressure";
```

**不是 per-tool-result 年龄**——是**整个会话的上次 assistant 完成时间**。如果会话空闲超过 60 分钟（用户可能在做别的事，工具结果可能已过时），触发清除。

### 清除逻辑

触发后（无论 TimeBased 还是 TokenPressure），用**同一个清除函数**：
- 保持最近 `keepRecentToolResults = 5` 组工具结果
- 更老的 compactable 工具结果替换为 `[Old tool result content cleared]`
- 节省 token < `minTokenSavings = 256` 时放弃（no-op）
- 媒体内容不清除
- 已清除的不重复清除（幂等）

### 状态追踪

只追踪一个值：`lastAssistantCompletedAtMs`——assistant 回答完成时设为 `Date.now()`。无计数器、无最后清除时间、无 per-tool-result 时间戳。

---

## 1. Sherry 对齐方案

### 1.1 追踪 last_assistant_completed_at

不需要给 ToolMessage 注入时间戳。追踪一个 per-session 值：上次 assistant 回答完成的时间。

**存储位置**：中间件实例属性（per-session 中间件实例）或 state register。

```python
# agent/middlewares/summarization/microcompact.py 新增

import time

# ZCode 对齐：会话级空闲触发
_IDLE_THRESHOLD_SECONDS = SUMMARIZATION.get("microcompact_idle_threshold_minutes", 60) * 60


def resolve_time_based_trigger(
    *,
    last_assistant_completed_at: float | None,
    now: float | None = None,
) -> bool:
    """ZCode 对齐：会话空闲超过阈值时触发。

    无状态：传入时间戳和当前时间，返回是否触发。
    不维护任何计数器或累积状态。
    """
    if _IDLE_THRESHOLD_SECONDS <= 0:
        return False
    if last_assistant_completed_at is None:
        return False  # 从未完成过 assistant 回答（首次轮次）→ 不触发
    current = now if now is not None else time.time()
    return (current - last_assistant_completed_at) > _IDLE_THRESHOLD_SECONDS
```

### 1.2 修改 resolve_microcompact_trigger

现有 `resolve_microcompact_trigger` 只检查 token 压力。改为先检查时间，再检查 token：

```python
# 改前
def resolve_microcompact_trigger(messages, *, auto_compact_threshold):
    if sum(estimate_msg_tokens(m) for m in messages) >= threshold:
        return "token_pressure"
    return None

# 改后
def resolve_microcompact_trigger(
    messages,
    *,
    auto_compact_threshold: int,
    last_assistant_completed_at: float | None = None,
) -> str | None:
    """ZCode 对齐：先检查时间触发，再检查 token 压力。两者互斥。"""
    # 第一优先级：时间触发（会话空闲超过阈值）
    if resolve_time_based_trigger(last_assistant_completed_at=last_assistant_completed_at):
        return "time_based"
    # 第二优先级：token 压力触发（现有逻辑）
    if auto_compact_threshold <= 0:
        return None
    threshold = min(
        int(auto_compact_threshold * _THRESHOLD_RATIO),
        max(0, auto_compact_threshold - _BUFFER_TOKENS),
    )
    if sum(estimate_msg_tokens(m) for m in messages) >= threshold:
        return "token_pressure"
    return None
```

### 1.3 追踪 last_assistant_completed_at

在 summarization 中间件（或 after_model 钩子）中，assistant 回答完成时记录时间：

```python
# agent/middlewares/summarization/compression.py（或 core.py）

class SummarizationMiddleware(AgentMiddleware):
    def __init__(self):
        self._last_assistant_completed_at: float | None = None

    async def aafter_model(self, state, runtime=None):
        """assistant 回答完成后记录时间戳。"""
        messages = state.get("messages", []) if isinstance(state, dict) else []
        if messages:
            last = messages[-1]
            # AIMessage = assistant 回答完成
            from langchain_core.messages import AIMessage
            if isinstance(last, AIMessage):
                self._last_assistant_completed_at = time.time()

    async def abefore_model(self, state, runtime=None):
        """LLM 调用前检查 microcompact。"""
        messages = state.get("messages", []) if isinstance(state, dict) else []
        trigger = resolve_microcompact_trigger(
            messages,
            auto_compact_threshold=...,
            last_assistant_completed_at=self._last_assistant_completed_at,
        )
        if trigger is None:
            return None
        # 清除逻辑（现有 maybe_local_microcompact，两种触发共用）
        updated, saved = maybe_local_microcompact(messages, ...)
        if saved > 0:
            return {"messages": updated}
        return None
```

**关键**：`_last_assistant_completed_at` 是**中间件实例属性**——每个 session 有自己的中间件实例（LangGraph 为每个 session 创建独立的 agent 图）。不是全局变量，不跨 session 干扰。

### 1.4 清除逻辑不变

`maybe_local_microcompact()` 完全不改——TimeBased 和 TokenPressure 触发后用同一个清除函数：
- 保持最近 `_KEEP_RECENT` 组
- 清除更老的 compactable 工具结果
- 替换为 `CLEARED_MARKER = "[Old tool result content cleared]"`
- 节省 < `_MIN_SAVINGS` 时放弃
- 媒体不清除、已清除的不重复清除

**marker 文本也和 ZCode 完全一致**：`[Old tool result content cleared]`（Sherry 现有的 marker 已经是这个）。

### 1.5 不需要给 ToolMessage 注入时间戳

ZCode 不追踪 per-tool-result 时间戳，Sherry 对齐后也不需要。原计划中的 `_stamp_tool_message()` / `response_metadata["_created_at"]` / 覆盖 10 个 ToolMessage 创建路径——**全部不需要**。

---

## 2. 配置

```python
# config/features/agent_side/summarization.py 新增
microcompact_idle_threshold_minutes: int  # 默认 60（1 小时）
```

```python
# 默认值
"microcompact_idle_threshold_minutes": 60,
```

设为 0 时禁用时间触发（只走 token 压力）。

---

## 3. 幂等与无内存泄漏

### 3.1 幂等

清除逻辑（`maybe_local_microcompact`）已经是幂等的：
- `_is_cleared(content)` 检查 `[Old tool result content cleared]` 字符串
- 已清除的工具结果不会被再次清除
- 时间触发和 token 压力触发共用同一清除函数——无论哪个先触发，清除后另一个不会再处理已清除的

### 3.2 无状态

```python
def resolve_time_based_trigger(*, last_assistant_completed_at, now=None):
    # 纯函数：传入时间戳和当前时间，返回 bool
    # 不读/写任何全局变量
    # 不维护计数器
    current = now if now is not None else time.time()  # 局部变量
    return (current - last_assistant_completed_at) > _IDLE_THRESHOLD_SECONDS
```

`_last_assistant_completed_at` 是中间件实例属性——per-session，不是全局。每个 session 的中间件实例独立追踪自己的时间戳。

### 3.3 session 隔离

| 维度 | 是否跨 session | 说明 |
|---|---|---|
| `_last_assistant_completed_at` | ❌ 中间件实例属性 | 每个 session 独立的中间件实例 |
| `time.time()` | ✅ 全局时钟 | 只读，A 读 10:00 / B 读 10:01 互不干扰 |
| `_IDLE_THRESHOLD_SECONDS` | ✅ 全局配置 | 只读常量，所有 session 用同一阈值（和 ZCode 一致） |
| 消息列表 | ❌ 参数传入 | 每 session 独立 |
| 清除函数 | ❌ 纯函数 | 无副作用 |

---

## 4. 测试用例

```python
# tests/agent/middlewares/summarization/test_microcompact_time_trigger.py

import time
from langchain_core.messages import ToolMessage, AIMessage, HumanMessage

class TestTimeBasedTrigger:
    """确保时间触发不是死代码 + 幂等 + 无内存泄漏。"""

    def test_idle_over_threshold_triggers(self):
        """会话空闲超过阈值 → 触发 time_based。"""
        last = time.time() - 3700  # 61 分钟前
        assert resolve_time_based_trigger(last_assistant_completed_at=last) is True

    def test_idle_under_threshold_no_trigger(self):
        """会话空闲未超过阈值 → 不触发。"""
        last = time.time() - 1800  # 30 分钟前
        assert resolve_time_based_trigger(last_assistant_completed_at=last) is False

    def test_no_completion_no_trigger(self):
        """从未完成 assistant 回答 → 不触发（首次轮次）。"""
        assert resolve_time_based_trigger(last_assistant_completed_at=None) is False

    def test_disabled_when_threshold_zero(self):
        """threshold=0 → 禁用。"""
        last = time.time() - 999999
        with patch("...microcompact._IDLE_THRESHOLD_SECONDS", 0):
            assert resolve_time_based_trigger(last_assistant_completed_at=last) is False

    def test_time_based_priority_over_token_pressure(self):
        """时间触发优先于 token 压力（ZCode 对齐：互斥，先检查时间）。"""
        last = time.time() - 3700  # 时间触发
        messages = [_big_tool_message()] * 100  # 同时 token 压力也很高
        trigger = resolve_microcompact_trigger(
            messages, auto_compact_threshold=1000,
            last_assistant_completed_at=last,
        )
        assert trigger == "time_based"  # 不是 "token_pressure"

    def test_token_pressure_when_not_idle(self):
        """未空闲但 token 压力高 → 触发 token_pressure（现有行为不变）。"""
        last = time.time() - 60  # 1 分钟前（不空闲）
        messages = [_big_tool_message()] * 100
        trigger = resolve_microcompact_trigger(
            messages, auto_compact_threshold=1000,
            last_assistant_completed_at=last,
        )
        assert trigger == "token_pressure"

    def test_clearing_is_idempotent(self):
        """时间触发清除后，再次触发不叠加。"""
        old_ts = time.time() - 7200
        msg = ToolMessage(
            content="file content", name="read_file", tool_call_id="tc_1",
        )
        tools = {"read_file": _make_compactable_tool()}

        # 第一次清除
        result1, saved1 = maybe_local_microcompact([msg], auto_compact_threshold=1, tools_by_name=tools)
        assert saved1 > 0
        assert "[Old tool result content cleared]" in result1[0].content

        # 第二次对已清除的结果再跑——不叠加
        result2, saved2 = maybe_local_microcompact(result1, auto_compact_threshold=1, tools_by_name=tools)
        assert saved2 == 0, "repeated call saved tokens — not idempotent!"

    def test_no_global_state_accumulation(self):
        """多次调用不积累全局状态。"""
        import agent.middlewares.summarization.microcompact as mod
        before = set(vars(mod))
        for _ in range(100):
            resolve_time_based_trigger(last_assistant_completed_at=time.time() - 7200)
        after = set(vars(mod))
        assert after == before, f"module accumulated state: {after - before}"

    def test_last_assistant_completed_is_per_instance(self):
        """中间件实例属性不跨 session 干扰。"""
        mw1 = SummarizationMiddleware()
        mw2 = SummarizationMiddleware()
        mw1._last_assistant_completed_at = 1000.0
        # mw2 不受 mw1 影响
        assert mw2._last_assistant_completed_at is None
```

---

## 5. 文件改动

| 文件 | 改动 |
|---|---|
| `agent/middlewares/summarization/microcompact.py` | 新增 `resolve_time_based_trigger()` + `_IDLE_THRESHOLD_SECONDS`；修改 `resolve_microcompact_trigger()` 增加时间触发（优先于 token 压力） |
| `agent/middlewares/summarization/compression.py`（或 core.py） | 中间件实例新增 `_last_assistant_completed_at` 属性；`after_model` 记录 assistant 完成时间；`before_model` 传入时间戳给 trigger |
| `config/features/agent_side/summarization.py` | 新增 `microcompact_idle_threshold_minutes` 字段（默认 60） |
| `tests/agent/middlewares/summarization/test_microcompact_time_trigger.py` | **新建**：时间触发 + 幂等 + 无内存泄漏 + session 隔离测试 |

### 不改

| 文件 | 理由 |
|---|---|
| `agent/safe_tool_node.py` | 不需要注入时间戳（ZCode 不追踪 per-tool-result 时间） |
| `agent/middlewares/humanInTheLoop/core.py` | 同上 |
| 其他 ToolMessage 创建路径 | 同上——全部不需要改 |
| `maybe_local_microcompact()` | 清除逻辑不变——两种触发共用 |

**改动极小**：1 个新函数 + 1 个函数签名扩展 + 1 个中间件属性 + 1 个配置字段。

---

## 6. 验证

```bash
# 1. 单元测试
uv run --no-sync pytest tests/agent/middlewares/summarization/test_microcompact_time_trigger.py -q -v

# 2. 类型检查
uv run --no-sync basedpyright agent/middlewares/summarization/microcompact.py

# 3. 手动验证
# a. 会话空闲 > 60 分钟后发新消息 → microcompact 触发（reason=time_based）
# b. 会话空闲 < 60 分钟 → 不触发时间（只可能触发 token 压力）
# c. 触发后工具结果替换为 "[Old tool result content cleared]"（和 ZCode 一致）
# d. 再次触发 → 不叠加（幂等）
# e. session A 的空闲不影响 session B（实例属性隔离）
```
