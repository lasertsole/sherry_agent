# 心跳硬 kill 对齐 Hermes 计划

> **日期**: 2026-12-22
> **问题**: Sherry 心跳是纯软 kill——设 `HEARTBEAT_KILLED=True` flag，在下一次 `wrap_model_call`/`wrap_tool_call` 入口才检查。如果 tool 真的 hang（网络死锁、subprocess 卡死），tool 永远不返回，flag 检查点永远不到，agent 进程一直挂着。
> **参考**: Hermes 4 层 watchdog + 软硬兼施（abandon worker / socket shutdown / kill_process_tree / os._exit）
> **目标**: 给 Sherry 心跳加硬 kill 能力，同时保留软 kill 用于正常场景。

## Hermes vs Sherry 现状对比

| 能力 | Hermes | Sherry | 差距 |
|---|---|---|---|
| 软 kill（flag） | ✅ per-thread interrupt bit | ✅ `HEARTBEAT_KILLED` flag | 对齐 |
| tool 执行中 touch activity | ✅ 独立 heartbeat 线程每 30s `touch_activity` | ❌ tool 执行期间 stale 持续累加 | **缺** |
| 协作式取消（tool poll 检查 flag） | ✅ tool poll 循环每 N 秒检查 interrupt bit | ❌ tool 不检查 flag | **缺** |
| abandon worker thread | ✅ 不 join，设 bit，cancel future | ❌ 无 | **缺** |
| socket shutdown | ✅ 从 stranger thread 强制 shutdown 卡死的 HTTP socket | ❌ 无 | **缺** |
| kill_process_tree | ✅ 进程树杀 | ✅ 有（`process_reap.py`）但心跳不用 | **未接入** |
| os._exit + supervisor 重启 | ✅ `os._exit(75)`，s6/systemd 重启 | ✅ 有 `os._exit`（`server/__main__.py:153`）但心跳不触发 | **未接入** |
| loop-liveness watchdog | ✅ 3 次 `call_soon` 探针失败 → os._exit | ❌ 无 | **缺** |
| sleep-aware 时钟 | ✅ `AwakeIdleMeter` 排除主机睡眠 | ❌ 无 | **缺** |

## 改动

### P0：tool 执行中 touch activity — 防止误杀正在跑的 tool

**问题**：tool 执行期间，`HEARTBEAT_TOOL` 和 `HEARTBEAT_ITER` 不变 → stale 持续累加 → 长合法 tool 被误杀。

**方案**：在 `wrap_tool_call` 里，tool 执行期间定期更新 `HEARTBEAT_LAST_ACTIVITY_TS`。心跳 tick 看到 TS 在近期（< 2×heartbeat_interval）就重置 stale。

```python
# heartbeat_staleness/core.py 新增 StateKey:
HEARTBEAT_LAST_ACTIVITY_TS = "heartbeat_last_activity_ts"

# wrap_tool_call 改为:
def wrap_tool_call(self, request, handler):
    terminal = self._wrap_tool_call_impl(request)
    if terminal is not None:
        return terminal
    # tool 执行期间，定期 touch activity（Hermes 的 _run_tool_activity_heartbeat 模式）
    session_id = self._sid(request.state)
    state_register_mem.set_state(session_id, StateKey.HEARTBEAT_LAST_ACTIVITY_TS, time.monotonic())
    result = handler(request)
    self._after_tool_call_impl(request)
    return result

# _check_progress 新增 activity TS 检查:
def _check_progress(self, session_id):
    if self._is_killed(session_id):
        return
    if state_register_mem.get_state(session_id, _STATE_KEY_SKIP, False):
        return

    # 新增: 如果 tool 在跑且最近有 activity TS，重置 stale
    last_activity = state_register_mem.get_state(session_id, StateKey.HEARTBEAT_LAST_ACTIVITY_TS, 0.0)
    current_tool = state_register_mem.get_state(session_id, _STATE_KEY_TOOL, None)
    if current_tool and last_activity:
        age = time.monotonic() - float(last_activity)
        if age < self.heartbeat_interval_minutes * 60 * 2:  # 2 周期内有 activity
            state_register_mem.set_state(session_id, _STATE_KEY_STALE, 0)
            return  # tool 还在跑，最近有活动，不算 stale

    # 现有 stale 检查逻辑...
```

> **效果**：tool 在跑期间（handler 执行中），`HEARTBEAT_LAST_ACTIVITY_TS` 在 wrap_tool_call 入口设置。心跳 tick 看到 tool 在跑 + TS 很近 → 重置 stale，不误杀。tool 返回后 `_after_tool_call_impl` 清 `HEARTBEAT_TOOL=None`，回到正常 idle 检查。

**局限**：TS 只在 wrap_tool_call 入口设一次，tool 内部长时间不返回时 TS 不更新。解决见 P1。

### P1：wait_all poll 循环协作式取消 — 长检查 flag 并提前返回

**问题**：即使 P0 的 activity TS 防止了误杀，wait_all 如果真的卡住（子 Agent 全 hang），心跳应该能中断它。

**方案**：wait_all 的 poll 循环里检查 `HEARTBEAT_KILLED` flag：

```python
# taskflow_wait_all.py 的等待循环里（每次 poll）:
if state_register_mem.get_state(session_id, StateKey.HEARTBEAT_KILLED, False):
    logger.warning("wait_all aborted: heartbeat killed")
    return _format_report(...)  # 返回 partial report，不继续等
```

> **效果**：心跳设 kill flag 后，wait_all 在下一个 poll（≤0.5s）检测到并提前返回。从"等 70 分钟才返回"变成"0.5 秒内返回"。然后下一次 `wrap_model_call` 检查 flag → raise → agent 停。

**适用范围**：所有有 poll 循环的长 tool（wait_all、sessions_yield）都加 flag 检查。terminal/python_repl 有自己的 `asyncio.wait_for` 超时，不需要。

### P2：真正 hang 时硬退出 — 对接已有 os._exit + supervisor

**问题**：如果 agent 进程真的 hang（asyncio loop 冻结、死锁），软 kill 和协作式取消都不起作用——poll 循环不跑、flag 检查不执行。

**方案**：加一个 loop-liveness watchdog（Hermes 的 `start_loop_liveness_watchdog` 模式）——独立线程探针，3 次失败 → `os._exit(75)`，让 supervisor 重启。

```python
# agent/middlewares/heartbeat_staleness/loop_watchdog.py（新文件）

import asyncio
import os
import threading
import time

_LOOP_PROBE_INTERVAL_S = 30.0
_LOOP_PROBE_MAX_MISSES = 3

def start_loop_liveness_watchdog(loop: asyncio.AbstractEventLoop) -> None:
    """Daemon thread that probes the asyncio loop's schedulability.

    Schedules call_soon probes; if 3 consecutive probes don't fire within
    the interval, the loop is frozen (deadlock/starvation) and the process
    hard-exits so the supervisor restarts it.
    """
    probe_fired = threading.Event()

    def _probe():
        probe_fired.set()

    def _watcher():
        misses = 0
        while True:
            probe_fired.clear()
            loop.call_soon_threadsafe(_probe)
            if probe_fired.wait(timeout=_LOOP_PROBE_INTERVAL_S):
                misses = 0
            else:
                misses += 1
                logger.warning("loop-liveness: probe missed ({}/{})", misses, _LOOP_PROBE_MAX_MISSES)
                if misses >= _LOOP_PROBE_MAX_MISSES:
                    logger.error("loop-liveness: {} consecutive misses — hard exit", misses)
                    os._exit(75)  # supervisor restarts
            time.sleep(_LOOP_PROBE_INTERVAL_S)

    thread = threading.Thread(target=_watcher, daemon=True, name="loop-liveness-watchdog")
    thread.start()
```

在 agent 启动时调用：
```python
# agent/core.py built_agent() 或 server 启动时:
from agent.middlewares.heartbeat_staleness.loop_watchdog import start_loop_liveness_watchdog
start_loop_liveness_watchdog(asyncio.get_event_loop())
```

> **效果**：asyncio loop 冻结时（死锁、CPU 占满、GIL 持有），3 次 30s 探针失败（~90s）→ `os._exit(75)` → fleet supervisor（`fleet/manager.py`）重启进程。这是最后防线——当所有软 kill 和协作式取消都失效时，进程级重启。

### P3：sleep-aware 时钟 — 排除主机睡眠

**问题**：主机睡眠/挂起时，`time.monotonic()` 不走（或跳跃），心跳可能误判 stale 或漏判。

**方案**：用 `AwakeIdleMeter` 模式（Hermes），只计实际运行时间：

```python
# heartbeat_staleness/core.py 新增:
import time

_last_awake_ts = time.monotonic()

def _awake_seconds() -> float:
    """Seconds since last call, excluding host-sleep gaps."""
    global _last_awake_ts
    now = time.monotonic()
    elapsed = now - _last_awake_ts
    _last_awake_ts = now
    # If elapsed > 10x expected interval, host was likely sleeping
    max_expected = 10.0  # 10x the 1s resolution
    return min(elapsed, max_expected)  # clamp to avoid huge jumps
```

> P3 优先级最低——主机睡眠在服务器环境（eval/生产）不常见。桌面端（Tauri）可能遇到。

## 优先级

| 优先级 | 改动 | 效果 |
|---|---|---|
| **P0** | tool 执行中 touch activity（`HEARTBEAT_LAST_ACTIVITY_TS`） | 防止误杀正在跑的合法 tool |
| **P1** | wait_all/sessions_yield poll 循环检查 kill flag | 心跳 kill 后 0.5s 内返回（不等满超时） |
| **P2** | loop-liveness watchdog + `os._exit(75)` | loop 冻结时进程重启（最后防线） |
| **P3** | sleep-aware 时钟 | 桌面端主机睡眠不误判 |

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `runtime/session/state_keys.py` | +`HEARTBEAT_LAST_ACTIVITY_TS` | ~1行 |
| `agent/middlewares/heartbeat_staleness/core.py` | wrap_tool_call touch TS + _check_progress 读 TS + wait_all flag 检查 | ~20行改 |
| `agent/tools/taskflow/tools/taskflow_wait_all.py` | poll 循环加 `HEARTBEAT_KILLED` 检查 | ~3行增 |
| `agent/tools/subagent/tools/runtime_tools.py` | sessions_yield poll 循环加 `HEARTBEAT_KILLED` 检查 | ~3行增 |
| `agent/middlewares/heartbeat_staleness/loop_watchdog.py`（新） | loop-liveness watchdog | ~35行 |
| `agent/core.py` 或 `server/__main__.py` | 启动时 `start_loop_liveness_watchdog(loop)` | ~2行 |

**总计**: ~64行

## 验证

```bash
# touch activity 防误杀
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "activity"

# wait_all 协作式取消
uv run pytest tests/agent/tools/taskflow/ -q -k "wait_all and killed"

# sessions_yield 协作式取消
uv run pytest tests/agent/tools/subagent/ -q -k "yield and killed"

# loop-liveness watchdog
uv run pytest tests/agent/middlewares/heartbeat_staleness/ -q -k "loop"

# 全量回归
uv run pytest tests/agent/middlewares/heartbeat_staleness tests/agent/tools/taskflow tests/agent/tools/subagent -q -k "not llm_e2e"
```

## 风险

- **P0 activity TS 只在 tool 入口设一次**：tool 内部长时间不返回时 TS 不更新。但 P1 的协作式取消覆盖了 wait_all/sessions_yield（有 poll 循环的 tool）。terminal/python_repl 有自己的 `asyncio.wait_for` 超时。只有无 poll 循环且无自身超时的 tool 才不被覆盖——但这类 tool 不存在（所有 tool 要么快、要么有超时、要么有 poll）。
- **P2 os._exit(75) 不可逆**：进程直接退出，未完成的 turn 丢失。但 checkpoint 持久化在 SQLite（WAL 模式），重启后可恢复。fleet supervisor（`fleet/manager.py`）会重启进程。
- **P2 loop-liveness 误判**：如果 loop 只是在做大量 CPU 计算（GC、大 JSON 解析），`call_soon` 探针可能延迟。3 次 30s = 90s 的容忍期应该够——正常 CPU 密集不会阻塞 loop 90s。如果不够，调大 `_LOOP_PROBE_INTERVAL_S` 或 `_LOOP_PROBE_MAX_MISSES`。
- **P1 flag 检查位置**：wait_all 的 poll 循环在每个 `asyncio.sleep(wait_seconds)` 后检查。如果 poll interval 是 0.5s，flag 检查延迟 ≤0.5s。可接受。
- **与 skip_heartbeat 的关系**：P0 的 activity TS 在 `skip_heartbeat=True` 时不设（因为 wrap_tool_call 的 `_wrap_tool_call_impl` 在 skip_heartbeat 时 return None，跳过 TS 设置）。但 skip_heartbeat 的 tool（wait_all/yield）有 P1 的 flag 检查。两者互补：skip_heartbeat 跳过 stale 检查（防误杀），P1 的 flag 检查允许真 kill 时提前返回。
