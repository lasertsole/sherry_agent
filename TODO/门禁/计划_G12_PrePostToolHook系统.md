# G12 — PreToolUse / PostToolUse Hook 系统

> 优先级: P1 | 依赖: 无(独立于中间件链)

---

## Before(现状)

### 当前代码

**`agent/safe_tool_node.py:213`** — SafeToolNode(工具调度器):
```python
class SafeToolNode(ToolNode):
    async def _arun_one(self, call, input_type, tool_runtime) -> Any:
        # 直接执行工具,无外部 hook 脚本机制
    def _run_one(self, call, input_type, tool_runtime) -> Any:
        # 同上(同步)
```

**`agent/middlewares/`** — 中间件链(内部 Python):
- `ToolGuardrails` / `HITL` / `ToolResourceLockMiddleware` 等都是 Python 中间件
- 无外部脚本 hook(PreToolUse/PostToolUse)机制
- 无 exit code 契约(0=Allow/2=Deny)
- 无 JSON `permissionDecision` override
- 无 `updatedInput` 重写
- 无项目级 hook 剥离

### 当前行为

1. **所有工具门禁在中间件链内部**(Python),用户无法插入外部脚本
2. **无 PreToolUse**: 工具执行前无外部 hook 拦截点
3. **无 PostToolUse**: 工具执行后无外部 hook 观察
4. **无 exit code 契约**: 外部脚本无法通过 exit code 控制工具是否执行
5. **无 JSON override**: 外部脚本无法覆盖权限决策或重写工具输入
6. **无 tool matcher**: 无法按工具名过滤 hook
7. **无 abort signal**: 长 hook 无法取消

---

## After(目标态)

### 新增文件

```
agent/hooks/                        ← 新建(独立于 agent/middlewares/)
  ├─ __init__.py
  ├─ events.py          ← HookEvent enum
  ├─ matcher.py         ← tool name matcher
  ├─ runner.py          ← HookRunner(async + exit code + timeout)
  ├─ override.py        ← PermissionOverride + updatedInput parse
  ├─ abort.py           ← HookAbortSignal
  └─ config.py          ← hook 配置加载 + strip_untrusted_project_hooks
```

### 修改文件

- `agent/safe_tool_node.py` — dispatch 前调 PreToolUse;dispatch 后调 PostToolUse
- `config/features/agent_side/hooks.py` — 新建 HooksConfig TypedDict

---

## 详细设计

### events.py

```python
# agent/hooks/events.py

from enum import StrEnum

class HookEvent(StrEnum):
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    POST_TOOL_USE_FAILURE = "PostToolUseFailure"
```

### matcher.py

```python
# agent/hooks/matcher.py

def match_tool(pattern: str, tool_name: str) -> bool:
    """工具名匹配(*, /, | 通配)。

    - "*" → 匹配所有
    - "Bash,Read,Write" → 匹配其中任一
    - "Bash|Read|Write" → 同上
    - "Bash" → 精确匹配
    """
    if pattern == "*":
        return True
    for sep in (",", "|"):
        if sep in pattern:
            return any(match_tool(p.strip(), tool_name) for p in pattern.split(sep))
    return pattern == tool_name
```

### override.py

```python
# agent/hooks/override.py

import json
from dataclasses import dataclass

@dataclass
class HookResult:
    decision: str           # "allow" / "deny" / "ask"
    updated_input: dict | None = None
    message: str = ""

def parse_hook_output(stdout: str, exit_code: int) -> HookResult:
    """解析 hook 输出(exit code + JSON stdout)。

    exit code 契约:
    - 0 → allow(继续)
    - 2 → deny(阻断工具执行)
    - 其他 → failed(停止 hook 链)

    JSON 输出(可选):
    - {"permissionDecision": "allow"|"deny"|"ask"}
    - {"updatedInput": {...}}  → 重写工具输入
    - {"message": "..."}
    """
    if exit_code == 2:
        return HookResult(decision="deny")
    if exit_code != 0:
        return HookResult(decision="failed", message=f"hook exit {exit_code}")
    # 尝试解析 JSON
    try:
        data = json.loads(stdout)
        decision = data.get("permissionDecision", "allow")
        updated = data.get("updatedInput")
        message = data.get("message", "")
        return HookResult(decision=decision, updated_input=updated, message=message)
    except (json.JSONDecodeError, TypeError):
        return HookResult(decision="allow")  # 非 JSON 输出 = allow
```

### abort.py

```python
# agent/hooks/abort.py

import asyncio

class HookAbortSignal:
    """hook 超时取消信号。"""
    def __init__(self, timeout: float):
        self._timeout = timeout
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled
```

### runner.py

```python
# agent/hooks/runner.py

import asyncio, json, os, subprocess
from .events import HookEvent
from .matcher import match_tool
from .override import HookResult, parse_hook_output
from .abort import HookAbortSignal

@dataclass
class HookConfig:
    event: HookEvent
    tool_pattern: str          # "*" / "Bash,Read" / "Write"
    command: list[str]         # hook 脚本命令
    timeout: float = 10.0

class HookRunner:
    """执行匹配的 hook 脚本链。"""

    def __init__(self, hooks: list[HookConfig]):
        self._hooks = hooks

    async def run_hooks(
        self,
        event: HookEvent,
        tool_name: str,
        tool_input: dict,
        tool_output: str | None = None,
    ) -> HookResult:
        """执行匹配的 hook 链。

        任一 hook 返回 deny → 停止链 → 返回 deny。
        updatedInput → 替换后续 hook 和工具调用的输入。
        """
        matched = [h for h in self._hooks
                   if h.event == event and match_tool(h.tool_pattern, tool_name)]
        current_input = tool_input
        for hook in matched:
            result = await self._run_one(hook, event, tool_name,
                                         current_input, tool_output)
            if result.decision == "deny":
                return result
            if result.updated_input:
                current_input = result.updated_input
        return HookResult(decision="allow")

    async def _run_one(self, hook: HookConfig, event: HookEvent,
                       tool_name: str, tool_input: dict,
                       tool_output: str | None) -> HookResult:
        """执行单个 hook 脚本。"""
        payload = json.dumps({
            "event": event.value,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "tool_output": tool_output,
        })
        env = {
            **os.environ,
            "HOOK_EVENT": event.value,
            "HOOK_TOOL_NAME": tool_name,
            "HOOK_TOOL_INPUT": json.dumps(tool_input),
        }
        if tool_output:
            env["HOOK_TOOL_OUTPUT"] = tool_output
        try:
            proc = await asyncio.create_subprocess_exec(
                *hook.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=payload.encode()), timeout=hook.timeout)
            return parse_hook_output(stdout.decode().strip(), proc.returncode)
        except asyncio.TimeoutError:
            proc.kill()
            return HookResult(decision="failed", message=f"hook timeout ({hook.timeout}s)")
        except Exception as e:
            return HookResult(decision="failed", message=str(e))
```

### config.py

```python
# agent/hooks/config.py

import json
from pathlib import Path

def load_hooks(config_dir: Path) -> list[HookConfig]:
    """加载 hook 配置(user-level + project-level)。

    project-level 的 hooks 被 strip_untrusted_project_hooks 剥离。
    """
    hooks = []
    # user-level: ~/.sherry/hooks.json
    user_path = config_dir / "hooks.json"
    if user_path.exists():
        hooks.extend(_parse_hooks(user_path, source="user"))
    # project-level: ./.sherry/hooks.json
    project_path = Path(".sherry/hooks.json")
    if project_path.exists():
        raw = json.loads(project_path.read_text())
        raw = strip_untrusted_project_hooks("project", raw)
        hooks.extend(_parse_hooks(project_path, source="project"))
    return hooks

def strip_untrusted_project_hooks(source: str, config: dict) -> dict:
    """剥离项目级配置的 hooks 字段(供应链缓解)。"""
    if source == "project":
        config.pop("hooks", None)
    return config

def _parse_hooks(path: Path, source: str) -> list[HookConfig]:
    """从 JSON 解析 hook 配置。"""
    data = json.loads(path.read_text())
    hooks = []
    for entry in data.get("hooks", []):
        hooks.append(HookConfig(
            event=HookEvent(entry["event"]),
            tool_pattern=entry.get("tools", "*"),
            command=entry["command"],
            timeout=entry.get("timeout", 10.0),
        ))
    return hooks
```

### 接入 safe_tool_node.py

```python
# agent/safe_tool_node.py — dispatch 前后加 hook

class SafeToolNode(ToolNode):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from agent.hooks.runner import HookRunner
        from agent.hooks.config import load_hooks
        self._hook_runner = HookRunner(load_hooks(Path.home() / ".sherry"))

    async def _arun_one(self, call, input_type, tool_runtime) -> Any:
        tool_name = call.get("name", "")
        tool_input = call.get("args", {})

        # PreToolUse hook
        pre_result = await self._hook_runner.run_hooks(
            HookEvent.PRE_TOOL_USE, tool_name, tool_input)
        if pre_result.decision == "deny":
            return ToolMessage(content=f"Blocked by PreToolUse hook: {pre_result.message}",
                              tool_call_id=call.get("id", ""))
        if pre_result.updated_input:
            call["args"] = pre_result.updated_input  # 重写输入

        # 执行工具
        try:
            result = await super()._arun_one(call, input_type, tool_runtime)
            # PostToolUse hook
            output_str = str(getattr(result, "content", ""))
            await self._hook_runner.run_hooks(
                HookEvent.POST_TOOL_USE, tool_name, tool_input,
                tool_output=output_str)
            return result
        except Exception as e:
            # PostToolUseFailure hook
            await self._hook_runner.run_hooks(
                HookEvent.POST_TOOL_USE_FAILURE, tool_name, tool_input,
                tool_output=str(e))
            raise
```

---

## 实现步骤

- [ ] Step 1: `agent/hooks/events.py` — HookEvent enum
- [ ] Step 2: `agent/hooks/matcher.py` — `match_tool()` (*, /, | 通配)
- [ ] Step 3: `agent/hooks/override.py` — HookResult + `parse_hook_output()`(exit code + JSON)
- [ ] Step 4: `agent/hooks/abort.py` — HookAbortSignal
- [ ] Step 5: `agent/hooks/runner.py` — HookRunner + HookConfig + `_run_one()`(stdin JSON + env + timeout)
- [ ] Step 6: `agent/hooks/config.py` — `load_hooks()` + `strip_untrusted_project_hooks()`
- [ ] Step 7: `agent/safe_tool_node.py` — PreToolUse before dispatch;PostToolUse after;PostToolUseFailure on exception
- [ ] Step 8: hook override 接入 G9 权限阶梯(PermissionOverride → authorize)
- [ ] Step 9: `config/features/agent_side/hooks.py` — HooksConfig TypedDict

## 测试

- [ ] exit 0 → allow;exit 2 → deny;exit 1 → failed(停链)
- [ ] JSON `{"permissionDecision":"deny"}` → deny
- [ ] JSON `{"updatedInput":{"path":"/safe"}}` → 重写输入
- [ ] tool matcher: `*` 通配;`Bash,Read` 匹配;精确匹配
- [ ] timeout → failed + kill 子进程
- [ ] PreToolUse deny → 工具不执行 + ToolMessage
- [ ] PostToolUse 收到 tool_output
- [ ] PostToolUseFailure 收到异常文本
- [ ] 项目级 hooks 剥离;user-level 保留
- [ ] FSM: event × exit_code × JSON × tool_match × expected
