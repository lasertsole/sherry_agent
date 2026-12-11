# 计划：microcompact idle 独立入口——非压缩时也能触发

- 日期：2026-12-09
- 来源：microcompact 的 idle 触发代码已落地（`resolve_time_based_trigger` + config 60 分钟 + `_LAST_ASSISTANT_COMPLETED_KEY` 时间戳），但缺少独立入口——所有 T1/T2/T3 入口只检查 token 压力，不检查 idle。idle > 60 分钟但 token 没超阈值时，microcompact 根本不被调用，是死代码。
- 目标：在 T2（wrap_model_call，handler 调用前）加 idle 检查——token 没超阈值但 idle > 60 分钟时，独立调 microcompact 清旧 tool result，不进完整压缩管道（不调 LLM 摘要、不加 summary boundary），只清旧 tool result。这样前缀缓存只丢失被清的 tool result 部分，不影响 system prompt 和 recent messages 的缓存命中。

---

## 1. 当前调用链（idle 检查在错误位置）

```
T2 wrap_model_call
  │
  ├── _decide_overflow_route(messages, session_id)  ← 只检查 token 压力
  │     └── token 超阈值 → _adispatch_overflow_route → _execute_compact
  │           → _apply_compression_under_lock
  │             → _run_non_llm_strategies
  │               → maybe_local_microcompact        ← idle 检查在这里（但只有 token 超了才走到这）
  │
  └── token 没超 → return request（不进压缩管道）
                   │
                   └── idle > 60 分钟？→ 没人检查 → microcompact 不触发
```

## 2. 目标调用链（idle 检查在入口）

```
T2 wrap_model_call
  │
  ├── _decide_overflow_route(messages, session_id)  ← 检查 token 压力
  │     └── token 超阈值 → 完整压缩管道（不变）
  │
  ├── token 没超 + idle > 60 分钟 → 独立 microcompact（新增）
  │     │   只调 maybe_local_microcompact
  │     │   不进压缩管道（不调 LLM、不加 summary boundary）
  │     │   只清旧 tool result → 替换成 [Old tool result content cleared]
  │     │   修改 request.messages → 返回修改后的 request
  │     │
  │     └── 前缀缓存影响：
  │         system prompt 不变 ✅
  │         recent 5 组 tool result 不变 ✅
  │         只有更早的 tool result 被替换成 marker → 这部分缓存失效（可接受）
  │
  └── token 没超 + idle < 60 分钟 → return request（不变）
```

## 3. 改动

### 3.1 `agent/middlewares/summarization/core.py` — T2 入口加 idle 检查

**文件**：`agent/middlewares/summarization/core.py`，函数 `_abefore_call_dispatch`（L526）和 `_before_call_dispatch`（L506）

**before（async）**：
```python
async def _abefore_call_dispatch(
    self, request: ModelRequest[ContextT], session_id: str
) -> ModelRequest[ContextT]:
    """Async twin of :meth:`_before_call_dispatch`."""
    if state_register_mem.get_state(session_id, _COMPACT_REQUESTED_KEY, False):
        ...
    messages: list[AnyMessage] = request.state.get("messages", [])
    route = self._decide_overflow_route(messages, session_id)
    if route is not None and route != ROUTE_FITS:
        return await self._adispatch_overflow_route(request, route, session_id, trigger="T2")
    if self._check_trigger(messages):
        return await self._aexecute_compact(
            request, ROUTE_COMPACT_ONLY, session_id, trigger="T2"
        )
    return request
```

**after（async）**：
```python
async def _abefore_call_dispatch(
    self, request: ModelRequest[ContextT], session_id: str
) -> ModelRequest[ContextT]:
    """Async twin of :meth:`_before_call_dispatch`."""
    if state_register_mem.get_state(session_id, _COMPACT_REQUESTED_KEY, False):
        ...
    messages: list[AnyMessage] = request.state.get("messages", [])
    route = self._decide_overflow_route(messages, session_id)
    if route is not None and route != ROUTE_FITS:
        return await self._adispatch_overflow_route(request, route, session_id, trigger="T2")
    if self._check_trigger(messages):
        return await self._aexecute_compact(
            request, ROUTE_COMPACT_ONLY, session_id, trigger="T2"
        )
    # ── Idle microcompact: token pressure not high enough for full
    # compression, but the session has been idle past the threshold.
    # Run microcompact alone (no LLM summary, no boundary) to clear
    # old tool results. Prefix cache survives for system prompt and
    # recent messages; only old tool results become markers.
    request = await self._aidle_microcompact(request, session_id)
    return request
```

**同步版本 `_before_call_dispatch` 同样追加**：
```python
    request = self._idle_microcompact(request, session_id)
    return request
```

### 3.2 新增 `_idle_microcompact` / `_aidle_microcompact` 方法

在 `core.py` 或 `overflow.py` 里新增（两个文件共享 `Summarization` 类）：

```python
def _idle_microcompact(
    self,
    request: ModelRequest[ContextT],
    session_id: str,
) -> ModelRequest[ContextT]:
    """Run microcompact alone when the session is idle past the threshold.

    Does NOT enter the full compression pipeline (no LLM summary, no
    boundary, no file restore). Only clears old compactable tool results
    via ``maybe_local_microcompact``. Prefix cache impact is limited to
    the cleared tool results — system prompt and recent messages stay
    byte-identical.
    """
    from .microcompact import resolve_time_based_trigger, maybe_local_microcompact

    last_completed = state_register_mem.get_state(
        session_id, _LAST_ASSISTANT_COMPLETED_KEY, None
    )
    if not resolve_time_based_trigger(last_assistant_completed_at=last_completed):
        return request  # not idle enough

    messages: list[AnyMessage] = list(request.messages)
    threshold = self._calculate_preserve_budget(session_id) * 2
    updated, saved = maybe_local_microcompact(
        messages,
        auto_compact_threshold=threshold,
        last_assistant_completed_at=last_completed,
    )
    if saved <= 0:
        return request  # nothing to clear or below min savings

    logger.info(
        "Idle microcompact: cleared ~{} tokens (session idle > {}min), session={}",
        saved,
        SUMMARIZATION["microcompact_idle_threshold_minutes"],
        session_id,
    )
    return request.override(messages=updated)

async def _aidle_microcompact(
    self,
    request: ModelRequest[ContextT],
    session_id: str,
) -> ModelRequest[ContextT]:
    """Async twin — microcompact is pure sync work, no I/O."""
    return self._idle_microcompact(request, session_id)
```

### 3.3 不改的

| 项 | 理由 |
|---|---|
| T1（before_agent） | 不加 idle 检查——T1 是 turn 开始，idle 还没发生（刚收到用户消息） |
| T3（post_response） | 不加 idle 检查——T3 是 LLM 刚返回，idle 还没发生 |
| `resolve_time_based_trigger` | 已实现，不改 |
| `maybe_local_microcompact` | 已实现，不改 |
| config `microcompact_idle_threshold_minutes` | 已是 60，不改 |
| `_LAST_ASSISTANT_COMPLETED_KEY` | 已实现（overflow.py L809 打时间戳），不改 |

**只在 T2 加**——因为 T2 是"准备调 LLM 前"的最后一刻，是 idle 检查最合理的位置：上一轮 LLM 完成后过了一小时，这一轮调 LLM 前清旧 tool result。

### 3.4 前缀缓存影响分析

| 消息段 | idle microcompact 后 | 缓存命中？ |
|---|---|---|
| system prompt | 不变 | ✅ 命中 |
| compact boundary / summary（如有） | 不变 | ✅ 命中 |
| 最近 5 组 tool result | 不变 | ✅ 命中 |
| 更早的 tool result | `content` → `[Old tool result content cleared]` | ❌ 失效（这部分变了） |
| 最近 user message | 不变 | ✅ 命中 |

**只有旧 tool result 的缓存失效**——system prompt + recent messages 的缓存仍然命中。这是可接受的最小影响。

对比完整压缩（LLM 摘要）：
- 完整压缩：加 summary boundary + LLM summary + 删旧消息 → **整个前缀都变了** → 缓存完全失效
- idle microcompact：只改旧 tool result 的 content → **只有旧部分失效** → 缓存大部分命中

## 4. 防重入

T2 的 idle microcompact 和 T2 的完整压缩互斥——完整压缩（token 超阈值）的检查在前，idle 检查在后：

```python
route = self._decide_overflow_route(messages, session_id)
if route is not None and route != ROUTE_FITS:
    return await self._adispatch_overflow_route(...)  # ← token 超了，走完整压缩，return 了
if self._check_trigger(messages):
    return await self._aexecute_compact(...)           # ← 另一个压缩触发，return 了
# 到这里说明 token 没超 → 才检查 idle
request = await self._aidle_microcompact(request, session_id)  # ← idle 在最后
return request
```

token 超阈值时走完整压缩（含 microcompact），不会再到 idle 检查。token 没超但 idle 超时 → 只跑 microcompact。两者不会同时触发。

## 5. 测试

1. `test_idle_microcompact_triggers` — idle > 60 分钟 + token 没超 → microcompact 运行，旧 tool result 被清
2. `test_idle_microcompact_skipped_when_token_pressure_high` — token 超阈值 → 走完整压缩，idle 检查不触发
3. `test_idle_microcompact_skipped_when_not_idle` — idle < 60 分钟 → 不触发
4. `test_idle_microcompact_skipped_on_first_turn` — `last_assistant_completed_at = None` → 不触发
5. `test_idle_microcompact_no_llm_call` — 确认不调 LLM（只清 tool result）
6. `test_idle_microcompact_prefix_cache_preserved` — system prompt + recent messages 字节不变
7. `test_idle_microcompact_disabled` — `microcompact_idle_threshold_minutes = 0` → 不触发

## 6. 验证

```bash
# 配置确认
python -c "
from config.features import SUMMARIZATION
print('idle threshold:', SUMMARIZATION['microcompact_idle_threshold_minutes'], 'min')
"

# 代码确认
grep -n "_idle_microcompact\|_aidle_microcompact" agent/middlewares/summarization/core.py
# 应有定义 + 调用

# 残留检查：resolve_time_based_trigger 应在 core.py 里被调（不只是 microcompact.py）
grep -n "resolve_time_based_trigger" agent/middlewares/summarization/core.py
# 应有结果
```

## 7. 改动文件

| 文件 | 动作 |
|---|---|
| `agent/middlewares/summarization/core.py` | `_before_call_dispatch` + `_abefore_call_dispatch` 末尾加 idle microcompact 调用；新增 `_idle_microcompact` / `_aidle_microcompact` 方法 |
