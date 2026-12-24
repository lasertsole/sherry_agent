# 心跳硬 kill 对齐 Hermes 计划（工具级 + 进程级）

> **日期**: 2026-12-22（2026-12-24 审视后细化）
> **问题**: Sherry 心跳是纯软 kill——设 flag，下次入口检查。tool 在 handler() 里 hang 时 flag 检查点永远不到。skip_heartbeat 解决了误杀（合法长 tool），但真 hang 的 tool（非 skip_heartbeat）仍然杀不掉。
> **参考**: Hermes 双层——工具级（tool 返回 error，agent 继续）+ 进程级（loop 冻结时 os._exit）
> **设计原则**: 工具级硬杀让 agent 有机会恢复（换方法/跳过/报错），不杀 agent。进程级只在 loop 本身死了时触发。

## 审视发现的问题及修正

### 问题 1：skip_heartbeat 检查不能直接读 metadata

计划写 `metadata.get("skip_heartbeat", False)`，但现有代码有 `_is_skip_heartbeat(metadata, tool_call)` 静态方法（`core.py:302-313`），它还检查 `skip_heartbeat_actions`（per-action skip）。必须复用这个方法。

### 问题 2：`_wrap_tool_call_impl` 已经处理了 skip_heartbeat

`_wrap_tool_call_impl`（line 286）对 skip_heartbeat tool 设置 `_STATE_KEY_SKIP=True` 并返回 `None`。`awrap_tool_call` 调 `_wrap_tool_call_impl` 后继续执行。需要在 `_wrap_tool_call_impl` 之后检查 `_STATE_KEY_SKIP` 来决定是否加超时。

### 问题 3：超时后必须清理状态 + 清除 KILLED flag

`asyncio.wait_for` 超时后如果不调 `_after_tool_call_impl`，`HEARTBEAT_TOOL` 和 `_STATE_KEY_SKIP` 残留。更关键：心跳可能已经设了 `KILLED=True`（与超时同时发生），如果不清除，下一个 tool 调用会在 `_wrap_tool_call_impl` 里 raise `HeartbeatTimeoutError` → agent 无法继续。必须清除 KILLED + 重置 stale。

### 问题 4：Robyn 管理 event loop，不能用 `asyncio.get_event_loop()`

`server/__main__.py` 用 Robyn 的 `app.start()` 阻塞运行。event loop 由 Robyn 管理。watchdog 启动必须在 Robyn startup handler 里（async 上下文，`asyncio.get_running_loop()` 可用）。

## 改动

### 1. 工具级：awrap_tool_call 超时保护 — `agent/middlewares/heartbeat_staleness/core.py`

替换现有 `awrap_tool_call`（line 335-346）：

```python
@override
async def awrap_tool_call(
    self,
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
) -> ToolMessage | Command[Any]:
    logger.bind(middleware=type(self).__name__).debug("awrap_tool_call hook fired")
    terminal = self._wrap_tool_call_impl(request)
    if terminal is not None:
        return terminal

    session_id = self._sid(request.state)
    tool_name = request.tool_call.get("name", "unknown")

    # skip_heartbeat 的 tool：不加超时，信任自身超时（wait_all 动态超时 / sessions_yield depth ladder）
    # _wrap_tool_call_impl 已经设了 _STATE_KEY_SKIP=True，检查它
    is_skip = state_register_mem.get_state(session_id, _STATE_KEY_SKIP, False)
    if is_skip:
        result = await handler(request)
        self._after_tool_call_impl(request)
        return result

    # 非 skip_heartbeat 的 tool：加超时保护
    # 超时 = stale_cycles_in_tool × heartbeat_interval（与心跳阈值一致）
    timeout = float(self.stale_cycles_in_tool * self.heartbeat_interval_minutes * 60)

    # asyncio.shield 防止 wait_for 的 cancel 传播到底层 task（abandon 模式）
    task = asyncio.ensure_future(handler(request))
    try:
        result = await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        self._after_tool_call_impl(request)
        return result
    except asyncio.TimeoutError:
        # tool hang 了 → 返回 error ToolMessage（agent 继续）
        # 清理状态：清除 HEARTBEAT_TOOL + SKIP + KILLED + STALE
        # 必须清除 KILLED：心跳可能已设 KILLED=True（与超时同时），
        # 不清除则下一个 tool 调用在 _wrap_tool_call_impl 里 raise → agent 无法继续
        logger.warning(
            "[HeartbeatStaleness] tool [{}] timed out after {}s — returning error, "
            "agent continues (task abandoned in background)",
            tool_name, timeout,
        )
        state_register_mem.set_state(session_id, _STATE_KEY_TOOL, None)
        state_register_mem.set_state(session_id, _STATE_KEY_SKIP, False)
        state_register_mem.set_state(session_id, _STATE_KEY_KILLED, False)
        state_register_mem.set_state(session_id, _STATE_KEY_STALE, 0)
        # 底层 task 不 cancel（shield 保护）→ 后台自死（abandon 模式，对齐 Hermes）
        return ToolMessage(
            content=(
                f"Tool timed out after {int(timeout)} seconds. The operation may still "
                f"be running in the background. Try a different approach or "
                f"simplify the command."
            ),
            tool_call_id=str(request.tool_call.get("id", "")),
            name=tool_name,
            status="error",
        )
```

> **同步版 `wrap_tool_call`（line 321-332）不改**：同步版在 async agent 里不调用。同步 tool 通常很快（read_file、search_files 等），不需要超时保护。如果被调用（测试场景），保持现有行为。

> **`asyncio.shield` 的 abandon 语义**：`wait_for` 超时时尝试 cancel shield wrapper → shield 阻止 cancel 传播到底层 task → task 在后台继续运行 → 最终自行完成或被进程退出清理。与 Hermes 的 "Never join a wedged worker" 一致。

> **清除 KILLED 的理由**：超时和心跳 KILLED 大约同时发生（都是 20 分钟）。如果不清除 KILLED，agent 收到 error ToolMessage 后尝试调下一个 tool → `_wrap_tool_call_impl` 检查 KILLED=True → raise `HeartbeatTimeoutError` → agent 死。清除后，agent 可以继续用其他工具。心跳 stale 计数器重置为 0（新 tool 开始时 stale 重新累计）。

### 2. 进程级：loop-liveness watchdog — `agent/middlewares/heartbeat_staleness/loop_watchdog.py`（新文件）

```python
"""Loop-liveness watchdog: daemon thread that probes the asyncio loop.

If the loop is frozen (deadlock, GIL starvation), every async mechanism
stops: heartbeat timer, tool wait_for, poll loops. This watchdog runs on
a separate OS thread and uses call_soon probes — if 3 consecutive probes
don't fire, the process hard-exits so the fleet supervisor restarts it.
"""

import asyncio
import os
import threading
import time

from loguru import logger

_LOOP_PROBE_INTERVAL_S = 30.0
_LOOP_PROBE_MAX_MISSES = 3


def start_loop_liveness_watchdog(loop: asyncio.AbstractEventLoop) -> None:
    """Start a daemon thread probing the asyncio loop's schedulability.

    Schedules call_soon probes via loop.call_soon_threadsafe; if
    _LOOP_PROBE_MAX_MISSES consecutive probes don't fire within
    _LOOP_PROBE_INTERVAL_S, the loop is frozen → os._exit(75).
    """
    probe_fired = threading.Event()

    def _probe():
        probe_fired.set()

    def _watcher():
        misses = 0
        while True:
            probe_fired.clear()
            try:
                loop.call_soon_threadsafe(_probe)
            except RuntimeError:
                # Loop closed — process shutting down, stop probing
                break
            if probe_fired.wait(timeout=_LOOP_PROBE_INTERVAL_S):
                misses = 0
            else:
                misses += 1
                logger.warning(
                    "loop-liveness: probe missed ({}/{})",
                    misses, _LOOP_PROBE_MAX_MISSES,
                )
                if misses >= _LOOP_PROBE_MAX_MISSES:
                    logger.error(
                        "loop-liveness: {} consecutive misses — hard exit",
                        misses,
                    )
                    os._exit(75)
            time.sleep(_LOOP_PROBE_INTERVAL_S)

    thread = threading.Thread(target=_watcher, daemon=True, name="loop-liveness-watchdog")
    thread.start()
```

### 3. 启动 watchdog — `server/__main__.py`

在 Robyn startup handler 里启动（async 上下文，`get_running_loop()` 可用）：

```python
# server/__main__.py, 在 _start_effects_worker 附近加:

async def _start_loop_watchdog() -> None:
    """Start the loop-liveness watchdog on Robyn's event loop."""
    from agent.middlewares.heartbeat_staleness.loop_watchdog import start_loop_liveness_watchdog
    try:
        start_loop_liveness_watchdog(asyncio.get_running_loop())
    except Exception:
        logger.exception("loop-liveness watchdog failed to start; continuing without it")

app.startup_handler(_start_loop_watchdog)
```

> **启动位置在 Robyn startup handler**：`app.start()` 阻塞运行，event loop 由 Robyn 管理。`asyncio.get_running_loop()` 只在 async 上下文里可用。`_start_loop_watchdog` 是 async 函数，注册为 Robyn startup handler，在 loop 启动后执行。

## 时序分析

```
T=0: tool 开始执行（非 skip_heartbeat）
     _wrap_tool_call_impl 设 HEARTBEAT_TOOL=tool_name
     awrap_tool_call 启动 asyncio.shield(handler) + wait_for(timeout=20min)

T=1~19min: 心跳 tick → stale 累加（tool 不变，iter 不变）
     wait_for 未超时 → 继续

T=20min: 两种可能：
  a) 心跳 tick 先到 → stale=20 → KILLED=True
     → wait_for 超时 → 清除 KILLED + STALE + TOOL → 返回 error ToolMessage
     → agent 继续 ✓

  b) wait_for 先超时 → 返回 error ToolMessage → 清除 KILLED(未设) + STALE + TOOL
     → 心跳 tick 后续到 → stale=0（已清除）→ 不设 KILLED
     → agent 继续 ✓

两种情况 agent 都能继续。✓
```

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/middlewares/heartbeat_staleness/core.py` | 替换 `awrap_tool_call`（line 335-346）→ 加 skip 检查 + shield + wait_for + 超时清理 | ~30行改 |
| `agent/middlewares/heartbeat_staleness/loop_watchdog.py`（新） | loop-liveness watchdog | ~40行 |
| `server/__main__.py` | `_start_loop_watchdog` startup handler | ~6行 |

**总计**: ~76行

## 验证

```bash
# 工具级：非 skip_heartbeat tool 超时返回 error ToolMessage
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "tool_timeout_error"

# 工具级：skip_heartbeat tool 不加超时
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "skip_no_timeout"

# 工具级：超时后 KILLED 被清除（agent 可继续）
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "timeout_clears_killed"

# 工具级：abandon（底层 task 不 cancel）
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "abandon_not_cancel"

# 进程级：loop watchdog 启动
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "loop_watchdog"

# 全量回归
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "not llm_e2e"
```

## 风险

- **`asyncio.shield` + `wait_for` 的 Python 3.13 行为**：`shield` 防止 cancel 传播。但 shield 创建的 wrapper future 在 cancel 后会 warning "Future exception was never retrieved"——底层 task 完成时的异常没人接。缓解：给 task 加 done callback 记录异常（不处理，只 log）。
- **abandon 资源泄漏**：底层 task 持有资源（文件句柄、网络连接）。最终由进程退出或 GC 清理。Hermes 也是这个模式。可接受。
- **清除 KILLED 的副作用**：如果心跳确实检测到 agent 整体卡住（不只是这一个 tool），清除 KILLED 让 agent 继续，可能继续卡在下一个 tool。但下一个 tool 也有 wait_for 超时 → 也会返回 error → agent 最终会放弃或换方法。不是无限循环。
- **与 tool 自身超时的交互**：terminal(120s) / python_repl(120s) 自身的 asyncio.wait_for 先触发。本计划的 20 分钟 wait_for 不会重复触发（tool 自身超时先返回，handler 正常完成）。安全。
- **os._exit(75) 不可逆**：checkpoint 在 SQLite WAL，重启后恢复。fleet supervisor 重启进程。
- **loop 误判**：3×30s=90s 容忍。正常 CPU 密集不阻塞 90s。可调参。
- **子进程**：watchdog 在 `server/__main__.py` 主进程启动。子进程（fork_agent）不启动 watchdog——子进程的 loop 冻结由父进程的 step_timeout（asyncio.wait_for）管控。
