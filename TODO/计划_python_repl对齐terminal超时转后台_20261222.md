# python_repl 对齐 terminal：超时可传 + 超时转后台 + 后台登记 + 压缩重注入

> **日期**: 2026-12-22
> **问题**: python_repl 超时直接 kill 进程树，输出丢失。terminal 超时转后台（`_adopt_timed_out_background`），输出保留，bg_registry 登记，压缩后 system-reminder 重注入。python_repl 需对齐。
> **现状差异**：
>
> | 维度 | terminal | python_repl |
> |---|---|---|
> | 超时可传 | `timeout` 参数，clamp 到 `terminal_max_timeout_seconds=600` | ❌ 硬编码 `PYTHON_REPL_TIMEOUT=120`，无 per-call 参数 |
> | 超时行为 | 转后台（`_adopt_timed_out_background`）或 kill | ❌ 直接 `kill_process_tree` |
> | bg_registry | ✅ 登记 + watcher | ❌ 不登记 |
> | 压缩后重注入 | ✅ `reminder_catalog/sources.py:374` 读 bg_registry | ❌ 无 |

## 改动

### 1. per-call timeout 参数 — `agent/tools/python_repl.py`

`_run`/`_arun` 加 `timeout` 参数，clamp 到 `terminal_max_timeout_seconds`：

```python
# python_repl.py 新增 import:
from config.features import TOOLS_TIMEOUTS

_PYTHON_REPL_MAX_TIMEOUT = TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]  # 600
_PYTHON_REPL_DEFAULT_TIMEOUT = TOOLS_TIMEOUTS["python_repl_timeout_seconds"]  # 120

# PythonReplTool._run 签名改为:
def _run(
    self,
    query: str,
    run_manager: AsyncCallbackManagerForToolRun | None = None,
    sandbox: bool = True,
    session_id: SessionId = "",
    timeout: int | None = None,  # 新增: per-call 超时
) -> str:
    effective_timeout = _clamp_timeout(timeout)
    # ... 传给 _run_with_timeout ...

def _clamp_timeout(timeout: int | None) -> int:
    """Clamp per-call timeout to [default, max]. None/negative = default."""
    if timeout is None or timeout <= 0:
        return _PYTHON_REPL_DEFAULT_TIMEOUT
    return max(_PYTHON_REPL_DEFAULT_TIMEOUT, min(int(timeout), _PYTHON_REPL_MAX_TIMEOUT))
```

> **下限 = 默认值（120s）**：模型不能传 `timeout=1` 把超时设得比默认还短。范围 `[120, 600]`，与 terminal 对齐（terminal 的 `_resolve_timeout` 也需同步加下限）。

`_arun` 同理加 `timeout` 参数。

### 2. 超时转后台（不 kill）— `agent/tools/python_repl.py`

`_run_with_timeout` 的 `subprocess.TimeoutExpired` 分支改为 adopt-or-kill：

```python
# python_repl.py _run_with_timeout, 替换 line 292-300:

except subprocess.TimeoutExpired:
    # Adopt-or-kill: 与 terminal 对齐。长时间数据处理脚本转后台；
    # bare sleep 类直接 kill。
    if proc and _should_auto_background_python(command):
        adopted = _adopt_python_bg(
            proc, stdout_path, command, session_id, timeout
        )
        if adopted is not None:
            stdout_path = None  # bg task 接管输出文件
            stderr_path = None
            return adopted, ran_sandboxed
    # fallback: kill
    if proc:
        kill_process_tree(proc, grace=1.0)
    logger.warning("python_repl timed out after {}s", timeout)
    partial = stdout_path.read_bytes().decode("utf-8", errors="replace") if stdout_path else ""
    msg = f"Python REPL execution timed out after {timeout} seconds."
    if partial:
        msg += f"\n\nPartial output ({len(partial)} chars):\n\n{partial}"
    return msg, ran_sandboxed
```

### 3. _should_auto_background_python — `agent/tools/python_repl.py`

与 terminal 的 `_should_auto_background` 对齐，排除 bare sleep：

```python
def _should_auto_background_python(command: str) -> bool:
    """Whether a timed-out Python script is adopted into background instead of killed.

    Aligns with terminal's _should_auto_background: a bare sleep is not worth
    preserving; everything else (data processing, training, long computation)
    keeps running and output stays readable through terminal_bg.
    """
    code = command.strip().lower()
    if not code:
        return False
    # bare sleep patterns
    if re.match(r'^(import\s+time\s*;?\s*)?time\.sleep\s*\(', code):
        return False
    if code.startswith("sleep "):
        return False
    return True
```

### 4. _adopt_python_bg — `agent/tools/python_repl.py`

复用 terminal 的 `bg_registry`，适配 `subprocess.Popen`（terminal 用 `asyncio.subprocess.Process`）：

```python
from agent.tools.terminal.bg_registry import BackgroundTask, background_registry, open_background_output

def _adopt_python_bg(
    proc: subprocess.Popen[str],
    stdout_path: Path,
    command: str,
    session_id: str,
    timeout: int,
) -> str | None:
    """Turn a timed-out Python subprocess into a background task (no kill).

    Aligns with terminal's _adopt_timed_out_background. Registers in the SAME
    bg_registry so terminal_bg(action='list') sees it and reminder_catalog
    re-injects it after compression.
    """
    import time as _time
    import uuid as _uuid

    task_id = f"pybg-{_uuid.uuid4().hex[:12]}"
    retained = open_background_output(session_id, task_id)
    if retained is None:
        return None

    task = BackgroundTask(
        task_id=task_id,
        session_id=session_id,
        pid=proc.pid,
        command=f"python_repl: {command[:200]}",
        output_path=stdout_path,
        started_at=_time.monotonic(),
        pgid=proc.pid,  # _process_group_kwargs() made it the leader
        retained_path=retained,
    )
    task.live = True
    background_registry.register(task)

    # Watcher: Popen is sync, bg_registry.start_watcher expects asyncio.Process.
    # Use a sync watcher via asyncio.to_thread.
    _start_popen_watcher(task_id, proc, session_id)

    logger.info(
        "python_repl: timed-out script adopted as background task {} (pid {})",
        task_id, proc.pid,
    )
    partial = stdout_path.read_bytes().decode("utf-8", errors="replace")
    message = (
        f"Python REPL timed out after {timeout} seconds and was automatically moved to "
        f"the background (task: {task_id}). The process is still running and its "
        f"output is being collected. Use terminal_bg(action='read', task_id='{task_id}') "
        f"to check output, or terminal_bg(action='kill', task_id='{task_id}') to stop it.\n\n"
        f"Partial output ({len(partial)} chars):\n\n{partial[:2000]}"
    )
    return message
```

### 5. Popen watcher — `agent/tools/python_repl.py`

`bg_registry.start_watcher()` 期望 `asyncio.subprocess.Process`（`await proc.wait()`），但 python_repl 用 `subprocess.Popen`（sync `proc.wait()`）。加一个 sync watcher：

```python
def _start_popen_watcher(task_id: str, proc: subprocess.Popen[str], session_id: str) -> None:
    """Watch a Popen process to exit, then update bg_registry (sync watcher).

    bg_registry.start_watcher expects asyncio.Process; Popen is sync.
    Use asyncio.to_thread to await proc.wait() without blocking the event loop.
    """
    import asyncio

    async def _watch_popen():
        try:
            exit_code = await asyncio.to_thread(proc.wait)
        except Exception as exc:
            logger.warning("python_repl bg task {}: wait failed: {}", task_id, exc)
            exit_code = -1

        # Update bg_registry status (same as bg_registry._watch does for asyncio proc)
        task = background_registry._tasks.get(task_id)
        if task is None:
            return
        background_registry._retain_adopted_output(task)
        if task.status == "killed":
            task.exit_code = exit_code
            task.live = False
        else:
            background_registry.update(
                task_id,
                status="completed" if exit_code == 0 else "failed",
                exit_code=exit_code,
            )
        background_registry.push_completed(task)

    try:
        loop = asyncio.get_event_loop()
        loop.create_task(_watch_popen())
    except RuntimeError:
        # No event loop (sync context) — use a thread
        import threading
        threading.Thread(target=lambda: proc.wait(), daemon=True).start()
```

### 6. 压缩后重注入 — 自动生效

`reminder_catalog/sources.py:374` 已经从 `background_registry.list_session(session_id)` 读取所有后台任务（包括 terminal 和 python_repl 的）。python_repl 的 bg task 登记到同一个 `bg_registry` 后，**压缩后 system-reminder 自动重注入**——不需要额外改动。

### 7. 配置 — `config/features/agent_side/tools_timeouts.py`

```python
# 新增（复用 terminal 的 max_timeout）:
# python_repl 的 per-call timeout clamp 到 terminal_max_timeout_seconds (600)
# 不新增配置 key——直接复用 terminal_max_timeout_seconds
```

> 不新增配置 key——python_repl 的硬上限直接用 `terminal_max_timeout_seconds`（600s），与 terminal 对齐。

## 对齐前后对比

| 维度 | 改前 | 改后 |
|---|---|---|
| per-call timeout | ❌ 硬编码 120s | ✅ `timeout` 参数，clamp 到 600s |
| 超时行为 | kill 进程树，输出丢 | adopt-or-kill（转后台或 kill） |
| bg_registry | ❌ 不登记 | ✅ 登记（task_id=`pybg-xxx`） |
| terminal_bg 可读 | ❌ | ✅ `terminal_bg(action='read', task_id='pybg-xxx')` |
| terminal_bg 可 kill | ❌ | ✅ `terminal_bg(action='kill', task_id='pybg-xxx')` |
| 压缩后重注入 | ❌ | ✅ 自动（reminder_catalog 读 bg_registry） |
| skip_heartbeat | ❌ 不需要（120s < 20min） | ❌ 不需要（max 600s < 20min） |

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/tools/python_repl.py` | +`timeout` 参数 + `_clamp_timeout`（[120,600]） + `_should_auto_background_python` + `_adopt_python_bg` + `_start_popen_watcher` + `_run_with_timeout` 超时分支改 adopt-or-kill | ~80行增改 |
| `agent/tools/terminal/_internal/spawn.py` | `_resolve_timeout` 加下限 `max(TERMINAL_TIMEOUT, ...)` | ~1行改 |
| `agent/tools/terminal/bg_registry.py` | 无改动（复用现有 register/retain/update/push_completed） | 0 |
| `agent/middlewares/reminder_catalog/sources.py` | 无改动（已读 bg_registry） | 0 |
| `config/features/agent_side/tools_timeouts.py` | 无改动（复用 terminal_max_timeout_seconds） | 0 |
| 测试 | timeout clamp + adopt + watcher + bg_registry 集成 | ~60行 |

**总计**: ~80行实现 + ~60行测试 ≈ 140行

## 验证

```bash
# timeout clamp
uv run pytest tests/agent/tools/test_python_repl.py -q -k "timeout"

# auto-background on timeout
uv run pytest tests/agent/tools/test_python_repl.py -q -k "background or adopt"

# bg_registry 集成
uv run pytest tests/agent/tools/terminal/test_bg_registry.py -q -k "python or pybg"

# reminder 重注入（压缩后 bg task 出现在 reminder）
uv run pytest tests/agent/middlewares/reminder_catalog/ -q -k "background"

# 全量回归
uv run pytest tests/agent/tools/test_python_repl.py tests/agent/tools/terminal/ -q -k "not llm_e2e"
```

## 风险

- **Popen vs asyncio.Process**: bg_registry 的 watcher 期望 `asyncio.subprocess.Process`，python_repl 用 `subprocess.Popen`。`_start_popen_watcher` 用 `asyncio.to_thread(proc.wait)` 桥接——在事件循环里不阻塞。如果无事件循环（sync 上下文），退化为 daemon thread。
- **输出文件竞争**: python_repl 用 `stdout_path`（tmp 文件）写输出。转后台后 bg_registry 的 watcher 在进程退出时 `_retain_adopted_output` 把 tmp 移到 `evicted/` 目录。与 terminal 的机制一致——tmp 文件由 bg task 接管，不再被 `_run_with_timeout` 的 finally 清理（`stdout_path = None` 跳过清理）。
- **bare sleep 排除**: `time.sleep(9999)` 不转后台（`_should_auto_background_python` 排除），直接 kill。与 terminal 的 `_should_auto_background` 排除 `sleep` 对齐。
- **sandbox 兼容**: python_repl 可能在 bwrap sandbox 里跑。转后台后进程仍在 sandbox 里继续运行。bg_registry 的 watcher 只 watch PID，不关心 sandbox——安全。
- **Windows 兼容**: `_process_group_kwargs()` 在 Windows 用 `CREATE_NEW_PROCESS_GROUP`。bg_registry 的 `kill_process_tree` 已支持 Windows。`proc.wait()` 在 Windows 上也正常。安全。
